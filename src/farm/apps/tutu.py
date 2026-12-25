"""Tutu.ru flight search adapter behind the generic QuoteSource seam.

All Tutu-specific Russian labels, calendar/date-picker quirks, screen
navigation and OCR card parsing live here. The generic AppSession owns only
HID/HDMI actions, guards, snapshots and receipts.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone

from farm.apps.geometry import detection_center_y, relative_center
from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.apps.tutu_results import parse_tutu_offers
from farm.travel.filters import filter_offers
from farm.travel.model import Airport, Cabin, Coverage, LegOffer, LegQuery, QuoteBatch
from farm.vision.ocr_fields import extract_day_month
from farm.vision.recognition import Detection

# Never interact with fare/payment screens. Callers pass these as the
# AppSession guard list; a match fails closed before any input is injected.
TUTU_FORBIDDEN_SCREENS: tuple[str, ...] = ("Выберите тариф", "Оформить билеты")
_WAIT_S = 20.0

RUSSIAN_MONTHS: dict[int, str] = {
    1: "Январь",
    2: "Февраль",
    3: "Март",
    4: "Апрель",
    5: "Май",
    6: "Июнь",
    7: "Июль",
    8: "Август",
    9: "Сентябрь",
    10: "Октябрь",
    11: "Ноябрь",
    12: "Декабрь",
}
_MONTH_NAMES_LOWER = tuple(name.casefold() for name in RUSSIAN_MONTHS.values())
_MONTH_BY_NAME = {name.casefold(): number for number, name in RUSSIAN_MONTHS.items()}
class TutuError(RuntimeError):
    """Base error for the Tutu adapter."""


class TutuUnsupportedQuery(TutuError):
    """The MVP Tutu adapter cannot express this query."""


class TutuAutomationError(TutuError):
    """Tutu UI did not reach the expected state."""


@dataclass(frozen=True)
class TutuPlace:
    search_text: str
    display_text: str
    fallback_airport: Airport


TUTU_PLACES: dict[str, TutuPlace] = {
    "MOW": TutuPlace("Moscow", "Москва", Airport("VKO", "MOW", "Europe/Moscow", "RU")),
    "VKO": TutuPlace("Moscow", "Москва", Airport("VKO", "MOW", "Europe/Moscow", "RU")),
    "SVO": TutuPlace("Moscow", "Москва", Airport("SVO", "MOW", "Europe/Moscow", "RU")),
    "DME": TutuPlace("Moscow", "Москва", Airport("DME", "MOW", "Europe/Moscow", "RU")),
    "AYT": TutuPlace("Antalya", "Анталья", Airport("AYT", "AYT", "Europe/Istanbul", "TR")),
    "IST": TutuPlace("Istanbul", "Стамбул", Airport("IST", "IST", "Europe/Istanbul", "TR")),
    "SAW": TutuPlace("Istanbul", "Стамбул", Airport("SAW", "IST", "Europe/Istanbul", "TR")),
    "GDN": TutuPlace("Gdansk", "Гданьск", Airport("GDN", "GDN", "Europe/Warsaw", "PL")),
    "HEL": TutuPlace("Helsinki", "Хельсинки", Airport("HEL", "HEL", "Europe/Helsinki", "FI")),
    "RIX": TutuPlace("Riga", "Рига", Airport("RIX", "RIX", "Europe/Riga", "LV")),
    "PAR": TutuPlace("Paris", "Париж", Airport("CDG", "PAR", "Europe/Paris", "FR")),
    "BER": TutuPlace("Berlin", "Берлин", Airport("BER", "BER", "Europe/Berlin", "DE")),
    "EVN": TutuPlace("Yerevan", "Ереван", Airport("EVN", "EVN", "Asia/Yerevan", "AM")),
    "LED": TutuPlace(
        "Saint Petersburg",
        "Санкт-Петербург",
        Airport("LED", "LED", "Europe/Moscow", "RU"),
    ),
}

TUTU_ALLOWED_RU_CITIES = frozenset({"MOW", "LED"})
TUTU_ALLOWED_PARTNER_COUNTRIES = frozenset({"AM", "TR"})


def validate_tutu_scope(origin: TutuPlace, destination: TutuPlace) -> None:
    """Enforce the owner-approved Tutu role: MOW/LED <-> Armenia/Turkey."""
    origin_airport = origin.fallback_airport
    destination_airport = destination.fallback_airport
    origin_ru = (
        origin_airport.country == "RU"
        and origin_airport.city in TUTU_ALLOWED_RU_CITIES
    )
    destination_ru = (
        destination_airport.country == "RU"
        and destination_airport.city in TUTU_ALLOWED_RU_CITIES
    )
    origin_partner = origin_airport.country in TUTU_ALLOWED_PARTNER_COUNTRIES
    destination_partner = (
        destination_airport.country in TUTU_ALLOWED_PARTNER_COUNTRIES
    )
    if (origin_ru and destination_partner) or (
        destination_ru and origin_partner
    ):
        return
    raise TutuUnsupportedQuery(
        "Tutu scope is limited to direct routes between MOW/LED and "
        "Armenia/Turkey; this directed market is out of scope"
    )


def validate_tutu_scope_codes(
    origin_code: str,
    destination_code: str,
    *,
    places: Mapping[str, TutuPlace] | None = None,
) -> tuple[TutuPlace, TutuPlace]:
    table = {key.upper(): value for key, value in (places or TUTU_PLACES).items()}
    try:
        origin = table[origin_code.strip().upper()]
        destination = table[destination_code.strip().upper()]
    except KeyError as exc:
        raise TutuUnsupportedQuery(
            f"Tutu place is not configured: {exc.args[0]!r}"
        ) from exc
    validate_tutu_scope(origin, destination)
    return origin, destination

_SEARCH_LABELS = ("Найти авиабилеты", "Найти билеты")
_FORM_WAIT_S = 5.0


def _search_label(snapshot: ScreenSnapshot) -> str | None:
    for label in _SEARCH_LABELS:
        if snapshot.matching_text(label, mode="contains") is not None:
            return label
    return None


def _is_search_form_snapshot(snapshot: ScreenSnapshot) -> bool:
    if _search_label(snapshot) is None:
        return False
    origin = snapshot.matching_text("Откуда", mode="contains")
    if origin is None:
        return False
    _, rel_y = relative_center(origin, snapshot.view.area, snapshot.view)
    # On cold start Android briefly shows a scaled app preview containing the
    # same labels at wrong coordinates; only accept the laid-out form fields.
    return 0.2 <= rel_y <= 0.7


def _results_snapshot_matches(
    snapshot: ScreenSnapshot,
    *,
    day: date,
    origin_place: TutuPlace,
    destination_place: TutuPlace,
    extra_date_texts: Iterable[str] = (),
) -> bool:
    top_texts: list[str] = []
    for det in snapshot.detections:
        if not det.text:
            continue
        _, rel_y = relative_center(det, snapshot.view.area, snapshot.view)
        if rel_y < 0.2:
            top_texts.append(det.text)
    joined = " ".join(top_texts).casefold()
    expected_token = (day.day, day.month)
    header_tokens = extract_day_month(top_texts)
    strip_tokens = extract_day_month(extra_date_texts)
    date_ok = expected_token in header_tokens
    if not date_ok and expected_token in strip_tokens:
        # OCR can drop a trailing zero in the small header date (10 -> 1).
        # Accept only when the selected date is also present in the date strip.
        related_days: set[int] = set()
        if day.day % 10 == 0:
            related_days.add(day.day // 10)
        if day.day * 10 <= 31:
            related_days.add(day.day * 10)
        if any(
            header_day in related_days and header_month == day.month
            for header_day, header_month in header_tokens
        ):
            date_ok = True
    if header_tokens and not date_ok:
        return False
    known_cities = {
        place.display_text.casefold() for place in TUTU_PLACES.values()
    }
    present = {city for city in known_cities if city in joined}
    expected = {
        origin_place.display_text.casefold(),
        destination_place.display_text.casefold(),
    }
    return not present or present.issubset(expected)


class TutuQuoteSource:
    """MVP Tutu adapter: single-day one-way quotes from visible result cards."""

    name = "tutu"

    def __init__(
        self,
        session: AppSession,
        *,
        places: Mapping[str, TutuPlace] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session = session
        self._places = {key.upper(): value for key, value in (places or TUTU_PLACES).items()}
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise TutuAutomationError("clock must return timezone-aware datetime")
        return value

    def _place(self, code: str) -> TutuPlace:
        place = self._places.get(code.strip().upper())
        if place is None:
            raise TutuUnsupportedQuery(f"Tutu place is not configured: {code!r}")
        return place

    def _ensure_search_form(self) -> ScreenSnapshot:
        last_exc: ScreenTimeoutError | None = None
        for _ in range(4):
            try:
                snapshot = self._session.wait_for(
                    "Откуда", timeout_s=_FORM_WAIT_S, settle_first=True
                )
            except ScreenTimeoutError as exc:
                last_exc = exc
                continue
            if _is_search_form_snapshot(snapshot):
                return snapshot
            # The anchor was present but at a launch-preview/transition layout;
            # wait for the app window to finish drawing, then OCR again.
            try:
                self._session.wait_settled(timeout_s=1.5, poll_s=0.15, stable_reads=3)
            except ScreenTimeoutError:
                pass
        raise TutuAutomationError(
            "Tutu search form is not visible; open Tutu on the search tab first"
        ) from last_exc

    def _pick_place(
        self,
        field_label: str,
        place: TutuPlace,
        *,
        snapshot: ScreenSnapshot,
    ) -> ScreenSnapshot:
        self._session.tap_text(
            field_label, exact=True, timeout_s=_WAIT_S, snapshot=snapshot
        )
        picker_snapshot = self._session.wait_for(
            "Введите или выберите город", timeout_s=_WAIT_S, settle_first=True
        )
        self._session.type_text(
            place.search_text, guard_snapshot=picker_snapshot
        )
        # Wait for the typed query (and its suggestions) to render before
        # tapping the city row; a tap during the transition is silently lost.
        typed_snapshot = self._session.wait_for(
            place.search_text, timeout_s=_WAIT_S, settle_first=True
        )
        self._session.tap_text(
            place.display_text,
            exact=True,
            timeout_s=_WAIT_S,
            snapshot=typed_snapshot,
        )
        return self._session.wait_for(
            "Найти", timeout_s=_WAIT_S, settle_first=True
        )

    def _scroll_date_picker(
        self, direction: str, *, guard_snapshot: ScreenSnapshot
    ) -> None:
        width = self._session.display_w
        height = self._session.display_h
        x = float(width // 2)
        if direction == "up":
            start_y = height * 1500 / 2220
            end_y = height * 1000 / 2220
        else:
            start_y = height * 1000 / 2220
            end_y = height * 1500 / 2220
        self._session.swipe_display(
            x,
            float(start_y),
            x,
            float(end_y),
            duration_ms=600,
            settle_s=0.0,
            guard_snapshot=guard_snapshot,
        )
        try:
            self._session.wait_settled(timeout_s=4.0, poll_s=0.15, stable_reads=3)
        except ScreenTimeoutError:
            pass

    def _select_date(
        self, day: date, *, snapshot: ScreenSnapshot
    ) -> ScreenSnapshot:
        self._session.tap_text(
            "Когда", exact=True, timeout_s=_WAIT_S, snapshot=snapshot
        )
        snapshot = self._session.wait_for(
            "Даты поездки", timeout_s=_WAIT_S, settle_first=True
        )
        month_title = f"{RUSSIAN_MONTHS[day.month]} {day.year}"
        target_key = (day.year, day.month)
        day_det: Detection | None = None
        for _ in range(24):
            headers: list[tuple[float, str, Detection]] = []
            for det in snapshot.detections:
                text = (det.text or "").strip().casefold()
                if any(name in text for name in _MONTH_NAMES_LOWER) and re.search(
                    r"\b20\d{2}\b", text
                ):
                    headers.append((detection_center_y(det), text, det))
            headers.sort(key=lambda item: item[0])
            target_header = next(
                (item for item in headers if month_title.casefold() in item[1]),
                None,
            )
            if target_header is not None:
                header_y = target_header[0]
                next_y = next(
                    (item[0] for item in headers if item[0] > header_y),
                    1e9,
                )
                for det in snapshot.detections:
                    if (det.text or "").strip() != str(day.day):
                        continue
                    cy = detection_center_y(det)
                    if header_y < cy < next_y:
                        day_det = det
                        break
                if day_det is not None:
                    break
                # Header visible but its grid rows may still be below the
                # fold; nudge upward and read the grid again.
                self._scroll_date_picker("up", guard_snapshot=snapshot)
                snapshot = self._session.wait_for(
                    "Даты поездки", timeout_s=_WAIT_S, settle_first=True
                )
                continue
            visible: list[tuple[int, int]] = []
            for _, text, _det in headers:
                year_match = re.search(r"\b(20\d{2})\b", text)
                month = next(
                    (
                        number
                        for name, number in _MONTH_BY_NAME.items()
                        if name in text
                    ),
                    None,
                )
                if year_match is not None and month is not None:
                    visible.append((int(year_match.group(1)), month))
            if visible and target_key > max(visible):
                direction = "up"
            elif visible and target_key < min(visible):
                direction = "down"
            else:
                direction = "up"
            self._scroll_date_picker(direction, guard_snapshot=snapshot)
            snapshot = self._session.wait_for(
                "Даты поездки", timeout_s=_WAIT_S, settle_first=True
            )
        else:
            raise TutuAutomationError(
                f"day {day.day} is not visible in {month_title!r}"
            )
        self._session.tap_detection(day_det, snapshot)
        select_snapshot = self._session.wait_for(
            "Выбрать", timeout_s=_WAIT_S, settle_first=True
        )
        self._session.tap_text(
            "Выбрать",
            exact=True,
            timeout_s=_WAIT_S,
            snapshot=select_snapshot,
        )
        return self._session.wait_for(
            "Найти", timeout_s=_WAIT_S, settle_first=True
        )

    @staticmethod
    def _form_has_route(
        snapshot: ScreenSnapshot,
        origin: TutuPlace,
        destination: TutuPlace,
    ) -> bool:
        return (
            snapshot.matching_text(origin.display_text, mode="contains") is not None
            and snapshot.matching_text(destination.display_text, mode="contains")
            is not None
        )

    def return_to_search_form(
        self, *, snapshot: ScreenSnapshot | None = None
    ) -> ScreenSnapshot:
        """Return from results/picker to the Tutu search form."""
        if snapshot is None:
            snapshot = self._session.snapshot()
        if _is_search_form_snapshot(snapshot):
            return snapshot
        arrow = None
        for det in snapshot.detections:
            text = (det.text or "").strip()
            if text not in ("<", "‹", "←", "L", "l"):
                continue
            rel_x, rel_y = relative_center(det, snapshot.view.area, snapshot.view)
            if rel_x < 0.25 and rel_y < 0.15:
                arrow = det
                break
        if arrow is not None:
            self._session.tap_detection(arrow, snapshot, settle_s=0.8)
        else:
            self._session.tap_display(
                self._session.display_w * 0.075,
                self._session.display_h * 0.075,
                settle_s=0.8,
                guard_snapshot=snapshot,
            )
        try:
            form = self._session.wait_for(
                "Откуда", timeout_s=_WAIT_S, settle_first=True
            )
        except ScreenTimeoutError as exc:
            raise TutuAutomationError("could not return to Tutu search form") from exc
        if not _is_search_form_snapshot(form):
            raise TutuAutomationError("Tutu screen did not return to the search form")
        return form

    def _validated_query(
        self, query: LegQuery
    ) -> tuple[date, TutuPlace, TutuPlace]:
        days = query.dates.all_dates()
        if len(days) != 1:
            raise TutuUnsupportedQuery(
                "TutuQuoteSource MVP supports single-day DateRange queries"
            )
        if query.passengers != 1 or query.cabin != Cabin.ECONOMY:
            raise TutuUnsupportedQuery(
                "TutuQuoteSource MVP only supports 1 passenger in economy"
            )
        origin_place = self._place(query.origin)
        destination_place = self._place(query.destination)
        validate_tutu_scope(origin_place, destination_place)
        return days[0], origin_place, destination_place

    def _results_date_strip_texts(self) -> tuple[str, ...]:
        """Re-OCR the selected-date strip; header OCR can drop a digit."""
        try:
            detections = self._session.read_display_region(
                (0.20, 0.16, 0.90, 0.30)
            )
        except Exception:  # noqa: BLE001 - optional confirmation signal
            return ()
        return tuple(det.text for det in detections if det.text)

    def _search_day(
        self,
        query: LegQuery,
        day: date,
        origin_place: TutuPlace,
        destination_place: TutuPlace,
        *,
        form_snapshot: ScreenSnapshot,
    ) -> QuoteBatch:
        form_snapshot = self._select_date(day, snapshot=form_snapshot)
        label = _search_label(form_snapshot)
        if label is None:
            raise TutuAutomationError("Tutu search button is not visible")
        self._session.tap_text(
            label, exact=True, timeout_s=_WAIT_S, snapshot=form_snapshot
        )
        snapshot = self._session.wait_for(
            "Фильтры", timeout_s=_WAIT_S, settle_first=True
        )
        offers: tuple[LegOffer, ...] = ()
        retrieved_at = self._now()
        for attempt in range(4):
            matches = _results_snapshot_matches(
                snapshot,
                day=day,
                origin_place=origin_place,
                destination_place=destination_place,
            )
            if not matches:
                matches = _results_snapshot_matches(
                    snapshot,
                    day=day,
                    origin_place=origin_place,
                    destination_place=destination_place,
                    extra_date_texts=self._results_date_strip_texts(),
                )
            if matches:
                retrieved_at = self._now()
                offers = parse_tutu_offers(
                    snapshot,
                    query=query,
                    origin_airport=origin_place.fallback_airport,
                    destination_airport=destination_place.fallback_airport,
                    retrieved_at=retrieved_at,
                    source=self.name,
                )
                if offers:
                    break
            if attempt == 3:
                break
            try:
                self._session.wait_settled(
                    timeout_s=2.0, poll_s=0.15, stable_reads=3
                )
            except ScreenTimeoutError:
                pass
            time.sleep(1.0)
            snapshot = self._session.snapshot()
        if not offers:
            raise TutuAutomationError("no flight cards parsed from Tutu results")
        exact_offers = filter_offers(offers, query)
        return QuoteBatch(
            source=self.name,
            query=query,
            offers=exact_offers,
            coverage=Coverage(
                requested_dates=(day,),
                searched_dates=(day,),
                notes=(
                    "TutuQuoteSource MVP: single day per call; visible result cards only; "
                    "exact constraints applied locally to parsed cards",
                ),
                filters_approximate=True,
            ),
            retrieved_at=retrieved_at,
        )

    def quotes(self, query: LegQuery) -> QuoteBatch:
        day, origin_place, destination_place = self._validated_query(query)
        form_snapshot = self._ensure_search_form()
        after_origin = self._pick_place(
            "Откуда", origin_place, snapshot=form_snapshot
        )
        after_destination = self._pick_place(
            "Куда", destination_place, snapshot=after_origin
        )
        return self._search_day(
            query,
            day,
            origin_place,
            destination_place,
            form_snapshot=after_destination,
        )

    def quotes_from_form(self, query: LegQuery) -> QuoteBatch:
        """Quote one date from an open form, reusing the route when it matches."""
        day, origin_place, destination_place = self._validated_query(query)
        form_snapshot = self._ensure_search_form()
        if not self._form_has_route(form_snapshot, origin_place, destination_place):
            after_origin = self._pick_place(
                "Откуда", origin_place, snapshot=form_snapshot
            )
            form_snapshot = self._pick_place(
                "Куда", destination_place, snapshot=after_origin
            )
        return self._search_day(
            query,
            day,
            origin_place,
            destination_place,
            form_snapshot=form_snapshot,
        )
