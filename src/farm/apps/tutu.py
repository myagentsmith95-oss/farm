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

from farm.apps.calendar_viewport import center_calendar_viewport
from farm.apps.geometry import relative_center
from farm.apps.motion import swipe_with_progress
from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.apps.tutu_calendar_view import (
    RUSSIAN_MONTHS,
    TutuCalendarSnapshot,
)
from farm.apps.tutu_results import (
    merge_tutu_offers,
    parse_tutu_offers,
    tutu_offer_key,
)
from farm.travel.filters import filter_offers
from farm.travel.model import Airport, Cabin, Coverage, LegOffer, LegQuery, QuoteBatch
from farm.vision.ocr_fields import extract_day_month
from farm.vision.pixels import (
    bgr_chroma,
    box_pixel_bounds,
    crop_bounds,
    median_bgr,
)
from farm.vision.recognition import Detection

# Never interact with fare/payment screens. Callers pass these as the
# AppSession guard list; a match fails closed before any input is injected.
TUTU_FORBIDDEN_SCREENS: tuple[str, ...] = ("Выберите тариф", "Оформить билеты")
_WAIT_S = 20.0
_MAX_RESULT_PAGES = 12
_DIRECT_FILTER_LABELS = frozenset({"прямой", "прямые", "только прямые"})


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
    "ESB": TutuPlace("Ankara", "Анкара", Airport("ESB", "ESB", "Europe/Istanbul", "TR")),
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

    def _nudge_calendar_month(
        self, snapshot: ScreenSnapshot, day: date
    ) -> None:
        calendar = TutuCalendarSnapshot(snapshot)
        visible = list(calendar.visible_months)
        target_key = (day.year, day.month)
        if not visible:
            direction = "up"
        else:
            target_index = target_key[0] * 12 + target_key[1]
            nearest = min(
                visible,
                key=lambda key: abs(key[0] * 12 + key[1] - target_index),
            )
            direction = "up" if target_key > nearest else "down"
        self._scroll_date_picker(direction, guard_snapshot=snapshot)

    def _form_shows_date(self, snapshot: ScreenSnapshot, day: date) -> bool:
        pattern = re.compile(
            rf"(?<!\d)0?{day.day}\s*[./-]\s*0?{day.month}"
            rf"(?:\s*[./-]\s*\d{{2,4}})?(?!\d)"
        )

        def matches(texts: tuple[str, ...]) -> bool:
            if (day.day, day.month) in extract_day_month(texts):
                return True
            return any(pattern.search(text) for text in texts)

        reader = getattr(self._session, "read_display_region", None)
        if callable(reader):
            try:
                detections = reader((0.03, 0.44, 0.60, 0.65))
            except Exception:  # noqa: BLE001 - fallback to full snapshot OCR
                detections = ()
            roi_texts = tuple(
                det.text for det in detections if det.text
            )
            if roi_texts:
                if matches(roi_texts):
                    return True
                if extract_day_month(roi_texts) or any(
                    pattern.search(text) for text in roi_texts
                ):
                    return False
        return matches(snapshot.texts)

    def _select_date(
        self, day: date, *, snapshot: ScreenSnapshot
    ) -> ScreenSnapshot:
        month_title = f"{RUSSIAN_MONTHS[day.month]} {day.year}"
        form_snapshot = snapshot
        last_form: ScreenSnapshot | None = None
        for _ in range(3):
            self._session.tap_text(
                "Когда",
                exact=True,
                timeout_s=_WAIT_S,
                snapshot=form_snapshot,
            )
            snapshot = self._session.wait_for(
                "Даты поездки", timeout_s=_WAIT_S, settle_first=True
            )
            calendar = TutuCalendarSnapshot(snapshot)
            day_det: Detection | None = calendar.locate_day(day)
            if day_det is not None:
                content = calendar.month_viewport_content(day)
                if content is None or not (
                    content.viewport.safe_top
                    < day_det.center[1]
                    < content.viewport.safe_bottom
                ):
                    day_det = None
            if day_det is None:
                result = center_calendar_viewport(
                    self._session,
                    lambda snap: TutuCalendarSnapshot(
                        snap
                    ).month_viewport_content(day),
                    nudge_missing=lambda snap: self._nudge_calendar_month(
                        snap, day
                    ),
                    tolerance_px=28.0,
                    margin_px=10.0,
                    max_attempts=14,
                )
                snapshot = result.snapshot
                day_det = TutuCalendarSnapshot(snapshot).locate_day(day)
            if day_det is None:
                raise TutuAutomationError(
                    f"day {day.day} is not visible in {month_title!r}"
                )
            self._session.tap_detection(day_det, snapshot, settle_s=0.5)
            try:
                self._session.wait_settled(
                    timeout_s=1.5, poll_s=0.15, stable_reads=2
                )
            except ScreenTimeoutError:
                pass
            select_snapshot = self._session.wait_for(
                "Выбрать", timeout_s=_WAIT_S, settle_first=True
            )
            self._session.tap_text(
                "Выбрать",
                exact=True,
                timeout_s=_WAIT_S,
                snapshot=select_snapshot,
                settle_s=0.4,
            )
            last_form = self._session.wait_for(
                "Найти", timeout_s=_WAIT_S, settle_first=True
            )
            if self._form_shows_date(last_form, day):
                return last_form
            form_snapshot = last_form
        seen = sorted(extract_day_month(last_form.texts)) if last_form else []
        raise TutuAutomationError(
            f"Tutu form date did not become {day.isoformat()}; "
            f"visible date tokens={seen}"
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

    def _settle_results(self) -> None:
        settle = getattr(self._session, "wait_settled", None)
        if callable(settle):
            try:
                settle(timeout_s=2.0, poll_s=0.15, stable_reads=2)
            except ScreenTimeoutError:
                pass

    @staticmethod
    def _top_direct_chip(snapshot: ScreenSnapshot) -> Detection | None:
        height = snapshot.view.height
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and det.text.strip().casefold() in _DIRECT_FILTER_LABELS
            and float(det.box[1]) < 0.22 * height
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda det: float(det.box[1]))

    @staticmethod
    def _direct_filter_active(snapshot: ScreenSnapshot) -> bool:
        chip = TutuQuoteSource._top_direct_chip(snapshot)
        if chip is None:
            return False
        view = snapshot.view
        bgr = snapshot.frame.bgr
        if bgr.ndim == 3 and bgr.shape[:2] == (view.height, view.width):
            bounds = box_pixel_bounds(
                chip.box,
                image_width=view.width,
                image_height=view.height,
                pad_x=4.0,
                pad_y=2.0,
            )
            if bounds is not None:
                med = median_bgr(crop_bounds(bgr, bounds))
                chroma = bgr_chroma(med)
                # Active Tutu chip uses a magenta background; inactive is white.
                if chroma >= 60.0 and float(med[1]) < 180.0:
                    return True
                if float(med.min()) >= 200.0 and chroma < 30.0:
                    return False
        area = view.area or (0, 0, view.width - 1, view.height - 1)
        crop_w = max(1.0, float(area[2] - area[0] + 1))
        chip_cx, chip_cy = chip.center
        for det in snapshot.detections:
            if not det.text or det.text.strip().casefold() not in (
                "x",
                "×",
                "✕",
            ):
                continue
            cx, cy = det.center
            if (
                abs(cy - chip_cy) <= 0.03 * view.height
                and 0.0 < cx - chip_cx <= 0.18 * crop_w
            ):
                return True
        return False

    def _ensure_direct_filter(
        self, snapshot: ScreenSnapshot
    ) -> tuple[ScreenSnapshot, bool]:
        if self._direct_filter_active(snapshot):
            return snapshot, True
        chip = self._top_direct_chip(snapshot)
        if chip is None:
            # Some markets/dates have no direct chip at all (no direct
            # results). Caller still filters the visible page locally.
            return snapshot, False
        self._session.tap_detection(chip, snapshot, settle_s=1.0)
        self._settle_results()
        snapshot = self._session.snapshot()
        if not self._direct_filter_active(snapshot):
            self._settle_results()
            time.sleep(0.6)
            snapshot = self._session.snapshot()
        if not self._direct_filter_active(snapshot):
            raise TutuAutomationError("Tutu direct filter did not activate")
        return snapshot, True

    def _results_match_day(
        self,
        snapshot: ScreenSnapshot,
        *,
        day: date,
        origin_place: TutuPlace,
        destination_place: TutuPlace,
    ) -> bool:
        if _results_snapshot_matches(
            snapshot,
            day=day,
            origin_place=origin_place,
            destination_place=destination_place,
        ):
            return True
        return _results_snapshot_matches(
            snapshot,
            day=day,
            origin_place=origin_place,
            destination_place=destination_place,
            extra_date_texts=self._results_date_strip_texts(),
        )

    def _wait_for_matching_results(
        self,
        snapshot: ScreenSnapshot,
        *,
        query: LegQuery,
        day: date,
        origin_place: TutuPlace,
        destination_place: TutuPlace,
    ) -> tuple[ScreenSnapshot, tuple[LegOffer, ...], bool, datetime]:
        offers: tuple[LegOffer, ...] = ()
        matched = False
        retrieved_at = self._now()
        for attempt in range(4):
            matched = self._results_match_day(
                snapshot,
                day=day,
                origin_place=origin_place,
                destination_place=destination_place,
            )
            if matched:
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
                    return snapshot, offers, True, retrieved_at
            if attempt == 3:
                break
            self._settle_results()
            time.sleep(1.0)
            snapshot = self._session.snapshot()
        matched = self._results_match_day(
            snapshot,
            day=day,
            origin_place=origin_place,
            destination_place=destination_place,
        )
        return snapshot, (), matched, retrieved_at

    def _collect_result_pages(
        self,
        snapshot: ScreenSnapshot,
        initial_offers: tuple[LegOffer, ...],
        *,
        query: LegQuery,
        day: date,
        origin_place: TutuPlace,
        destination_place: TutuPlace,
    ) -> tuple[tuple[LegOffer, ...], int, bool]:
        merged = list(initial_offers)
        seen = {tutu_offer_key(offer) for offer in merged}
        pages = 1
        no_new_pages = 0
        truncated = False
        width = float(self._session.display_w)
        height = float(self._session.display_h)
        x = width * 0.12
        # Move less than one card height so consecutive snapshots overlap and
        # no card can be skipped between pages.
        primary = (x, height * 0.68, x, height * 0.47)
        alternate = (
            width * 0.20,
            height * 0.62,
            width * 0.20,
            height * 0.41,
        )
        while pages < _MAX_RESULT_PAGES:
            progress = swipe_with_progress(
                self._session,
                (primary, alternate),
                duration_ms=500,
                settle_s=0.5,
                movement_threshold=0.6,
                guard_snapshot=snapshot,
            )
            if not progress.moved:
                break
            snapshot = self._session.snapshot()
            if not self._results_match_day(
                snapshot,
                day=day,
                origin_place=origin_place,
                destination_place=destination_place,
            ):
                break
            page_offers = parse_tutu_offers(
                snapshot,
                query=query,
                origin_airport=origin_place.fallback_airport,
                destination_airport=destination_place.fallback_airport,
                retrieved_at=self._now(),
                source=self.name,
            )
            pages += 1
            new_count = 0
            for offer in page_offers:
                key = tutu_offer_key(offer)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(offer)
                new_count += 1
            if new_count == 0:
                no_new_pages += 1
                if no_new_pages >= 2:
                    break
            else:
                no_new_pages = 0
            if pages >= _MAX_RESULT_PAGES:
                truncated = True
                break
        return merge_tutu_offers(merged), pages, truncated

    def _search_day(
        self,
        query: LegQuery,
        day: date,
        origin_place: TutuPlace,
        destination_place: TutuPlace,
        *,
        form_snapshot: ScreenSnapshot,
    ) -> QuoteBatch:
        offers: tuple[LegOffer, ...] = ()
        snapshot: ScreenSnapshot | None = None
        retrieved_at = self._now()
        direct_filter = "not_requested"
        for reselect in range(2):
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
            direct_filter = "not_requested"
            if query.direct_only:
                snapshot, filter_available = self._ensure_direct_filter(
                    snapshot
                )
                direct_filter = "active" if filter_available else "unavailable"
            snapshot, offers, matched, retrieved_at = (
                self._wait_for_matching_results(
                    snapshot,
                    query=query,
                    day=day,
                    origin_place=origin_place,
                    destination_place=destination_place,
                )
            )
            if isinstance(snapshot, ScreenSnapshot) and matched and offers:
                break
            if isinstance(snapshot, ScreenSnapshot) and matched and not offers:
                raise TutuAutomationError(
                    "no flight cards parsed from Tutu results"
                )
            if reselect == 0:
                try:
                    form_snapshot = self.return_to_search_form()
                except Exception:  # noqa: BLE001 - let the outer failure report
                    break
        if not offers or snapshot is None:
            raise TutuAutomationError("no flight cards parsed from Tutu results")
        if direct_filter == "unavailable":
            # No direct-filter chip means there are no direct results on this
            # screen; keep only locally verified direct cards from page 1.
            all_offers = tuple(offers)
            pages = 1
            truncated = False
        else:
            all_offers, pages, truncated = self._collect_result_pages(
                snapshot,
                offers,
                query=query,
                day=day,
                origin_place=origin_place,
                destination_place=destination_place,
            )
        exact_offers = filter_offers(all_offers, query)
        return QuoteBatch(
            source=self.name,
            query=query,
            offers=exact_offers,
            coverage=Coverage(
                requested_dates=(day,),
                searched_dates=(day,),
                notes=(
                    "TutuQuoteSource MVP: single day per call; visible result cards "
                    "after bounded scrolling; exact constraints applied locally to "
                    "parsed cards",
                    f"direct_filter={direct_filter}; "
                    f"pages_scanned={pages}; truncated={truncated}",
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
