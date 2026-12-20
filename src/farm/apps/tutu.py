"""Tutu.ru flight search adapter behind the generic QuoteSource seam.

All Tutu-specific Russian labels, calendar/date-picker quirks, screen
navigation and OCR card parsing live here. The generic AppSession owns only
HID/HDMI actions, guards, snapshots and receipts.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from farm.apps.session import AppSession, ScreenSnapshot
from farm.travel.filters import filter_offers
from farm.travel.model import (
    Airport,
    BaggageRule,
    Cabin,
    Coverage,
    LegOffer,
    LegQuery,
    Money,
    QuoteBatch,
)
from farm.vision.frames import FrameView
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
_AIRPORT_LABELS: dict[str, Airport] = {
    "внуково": Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    "шереметьево": Airport("SVO", "MOW", "Europe/Moscow", "RU"),
    "домодедово": Airport("DME", "MOW", "Europe/Moscow", "RU"),
    "анталья": Airport("AYT", "AYT", "Europe/Istanbul", "TR"),
    "стамбул": Airport("IST", "IST", "Europe/Istanbul", "TR"),
    "сабиха": Airport("SAW", "IST", "Europe/Istanbul", "TR"),
}
_CARRIER_ALIASES: dict[str, str] = {
    "победа": "Pobeda",
    "pobeda": "Pobeda",
    "southwind": "Southwind Airlines",
    "аэрофлот": "Aeroflot",
    "aeroflot": "Aeroflot",
    "s7": "S7 Airlines",
    "pegasus": "Pegasus Airlines",
    "ajet": "AJet",
    "turkish airlines": "Turkish Airlines",
}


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
}


def _normalize_text(value: str) -> str:
    return value.strip().casefold()


def _airport_from_label(text: str, fallback: Airport) -> Airport:
    lowered = _normalize_text(text)
    for label, airport in _AIRPORT_LABELS.items():
        if label in lowered:
            return airport
    return fallback


def _carrier_from_text(text: str) -> str | None:
    lowered = _normalize_text(text)
    for alias, canonical in _CARRIER_ALIASES.items():
        if alias in lowered:
            return canonical
    return None


def _detection_center_y(det: Detection) -> float:
    box = det.box
    return float(box[1]) + float(box[3]) / 2.0


def _relative_center(
    det: Detection, area: tuple[int, int, int, int] | None, view: FrameView
) -> tuple[float, float]:
    box = det.box
    x0, y0, x1, y1 = area or (0, 0, view.width - 1, view.height - 1)
    width = max(1, x1 - x0 + 1)
    height = max(1, y1 - y0 + 1)
    cx = float(box[0]) + float(box[2]) / 2.0
    cy = float(box[1]) + float(box[3]) / 2.0
    return (cx - x0) / width, (cy - y0) / height


def parse_tutu_offers(
    snapshot: ScreenSnapshot,
    *,
    query: LegQuery,
    origin_airport: Airport,
    destination_airport: Airport,
    retrieved_at: datetime,
    source: str = "tutu",
) -> tuple[LegOffer, ...]:
    """Extract visible flight cards from Tutu result-screen OCR detections."""
    view = snapshot.view
    detections = snapshot.detections
    departures = sorted(
        (
            det
            for det in detections
            if det.text
            and re.fullmatch(r"\d{2}:\d{2}", det.text.strip())
            and _relative_center(det, view.area, view)[0] < 0.35
            and _relative_center(det, view.area, view)[1] > 0.2
        ),
        key=_detection_center_y,
    )
    # A result list may show duplicate times in headers; keep first per y band.
    unique_departures: list[Detection] = []
    for det in departures:
        cy = _detection_center_y(det)
        if not unique_departures or abs(cy - _detection_center_y(unique_departures[-1])) > 8:
            unique_departures.append(det)

    offers: list[LegOffer] = []
    for index, dep_det in enumerate(unique_departures[:4]):
        dep_cy = _detection_center_y(dep_det)
        next_cy = (
            _detection_center_y(unique_departures[index + 1])
            if index + 1 < len(unique_departures)
            else 1e9
        )
        arr_dets = [
            det
            for det in detections
            if det.text
            and re.fullmatch(r"\d{2}:\d{2}", det.text.strip())
            and _relative_center(det, view.area, view)[0] > 0.6
            and abs(_detection_center_y(det) - dep_cy) <= 24
        ]
        if not arr_dets:
            continue
        arr_det = min(arr_dets, key=lambda det: abs(_detection_center_y(det) - dep_cy))
        price_dets: list[tuple[float, int, Detection]] = []
        for det in detections:
            if not det.text:
                continue
            text = det.text.strip()
            m = re.fullmatch(r"([\d\s]+)[P₽]", text)
            if not m:
                continue
            rel_x, rel_y = _relative_center(det, view.area, view)
            cy = _detection_center_y(det)
            if rel_x < 0.6 and cy > dep_cy + 20 and cy < min(next_cy - 4, 1e8):
                amount = int(re.sub(r"\s+", "", m.group(1)))
                if amount >= 500:
                    price_dets.append((cy, amount, det))
        if not price_dets:
            continue
        price_dets.sort(key=lambda item: item[0])
        _, amount_rub, price_det = price_dets[0]
        amount_minor = amount_rub * 100
        dep_text = (dep_det.text or "").strip()
        arr_text = (arr_det.text or "").strip()
        dep_hour, dep_minute = map(int, dep_text.split(":"))
        arr_hour, arr_minute = map(int, arr_text.split(":"))

        card_dets = [
            det
            for det in detections
            if det.text
            and dep_cy - 80 <= _detection_center_y(det) < min(next_cy, dep_cy + 250)
        ]
        card_texts = [det.text or "" for det in card_dets]
        carrier = "Unknown"
        for det in sorted(card_dets, key=_detection_center_y):
            canonical = _carrier_from_text(det.text or "")
            if canonical is not None:
                carrier = canonical
                break
        if carrier == "Unknown":
            for det in sorted(card_dets, key=_detection_center_y):
                text = (det.text or "").strip()
                if (
                    text
                    and not re.search(r"[\d₂₽P]", text)
                    and _relative_center(det, view.area, view)[0] < 0.6
                ):
                    carrier = text
                    break
        direct_text = " ".join(card_texts).casefold()
        stops = 0
        if "пересад" in direct_text:
            m_stop = re.search(r"(\d+)\s*пересад", direct_text)
            stops = int(m_stop.group(1)) if m_stop else 1
        if "прямой" in direct_text or "прямая" in direct_text:
            stops = 0

        duration_text = next(
            (
                det.text or ""
                for det in card_dets
                if re.search(r"\d+\s*ч\s*\d+\s*м", det.text or "")
            ),
            "",
        )
        m_duration = re.search(r"(\d+)\s*ч\s*(\d+)\s*м", duration_text)
        duration_minutes = (
            int(m_duration.group(1)) * 60 + int(m_duration.group(2))
            if m_duration
            else None
        )

        origin_label = next(
            (
                det.text or ""
                for det in card_dets
                if _relative_center(det, view.area, view)[0] < 0.4
                and _relative_center(det, view.area, view)[1] > 0.35
                and any(
                    name in (det.text or "")
                    for name in ("Внуково", "Шереметьево", "Домодедово")
                )
            ),
            "",
        )
        destination_label = next(
            (
                det.text or ""
                for det in card_dets
                if _relative_center(det, view.area, view)[0] > 0.6
                and any(name in (det.text or "") for name in ("Анталья", "Стамбул"))
            ),
            "",
        )
        origin = _airport_from_label(origin_label, origin_airport)
        destination = _airport_from_label(destination_label, destination_airport)
        dep_day = query.dates.start
        depart_local = datetime(
            dep_day.year,
            dep_day.month,
            dep_day.day,
            dep_hour,
            dep_minute,
            tzinfo=origin.zone,
        )
        if duration_minutes is not None:
            arrive_local = (
                depart_local + timedelta(minutes=duration_minutes)
            ).astimezone(destination.zone)
        else:
            arrive_local = datetime(
                dep_day.year,
                dep_day.month,
                dep_day.day,
                arr_hour,
                arr_minute,
                tzinfo=destination.zone,
            )
            if arrive_local.astimezone(timezone.utc) <= depart_local.astimezone(timezone.utc):
                arrive_local += timedelta(days=1)
        checked_included = "без багажа" not in direct_text and "с багажом" in direct_text
        offers.append(
            LegOffer(
                source=source,
                origin=origin,
                destination=destination,
                depart_local=depart_local,
                arrive_local=arrive_local,
                carrier=carrier,
                price=Money(amount_minor, "RUB"),
                stops=stops,
                baggage=BaggageRule(checked_included=checked_included),
                fare_key="tutu_visible",
                retrieved_at=retrieved_at,
                confidence=min(
                    float(getattr(dep_det, "score", 1.0)),
                    float(getattr(arr_det, "score", 1.0)),
                    float(getattr(price_det, "score", 1.0)),
                ),
                evidence_ref=f"tutu-frame:{view.captured_ns}",
                passengers=query.passengers,
                cabin=query.cabin,
            )
        )
    return tuple(offers)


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
        snapshot = self._session.snapshot()
        if snapshot.matching_text("Найти авиабилеты", mode="contains") is None:
            raise TutuAutomationError(
                "Tutu search form is not visible; open Tutu on the search tab first"
            )
        return snapshot

    def _pick_place(self, field_label: str, place: TutuPlace) -> None:
        self._session.tap_text(field_label, exact=True, timeout_s=_WAIT_S)
        self._session.wait_for("Введите или выберите город", timeout_s=_WAIT_S)
        self._session.type_text(place.search_text)
        # Wait for the typed query (and its suggestions) to render before
        # tapping the city row; a tap during the transition is silently lost.
        self._session.wait_for(place.search_text, timeout_s=_WAIT_S)
        self._session.tap_text(place.display_text, exact=True, timeout_s=_WAIT_S)
        self._session.wait_for("Найти авиабилеты", timeout_s=_WAIT_S)

    def _select_date(self, day: date) -> None:
        self._session.tap_text("Когда", exact=True, timeout_s=_WAIT_S)
        snapshot = self._session.wait_for("Даты поездки", timeout_s=_WAIT_S)
        month_title = f"{RUSSIAN_MONTHS[day.month]} {day.year}"
        headers = []
        for det in snapshot.detections:
            text = (det.text or "").strip().casefold()
            if any(name in text for name in _MONTH_NAMES_LOWER) and re.search(r"\b20\d{2}\b", text):
                headers.append((_detection_center_y(det), text, det))
        headers.sort(key=lambda item: item[0])
        target_header = next(
            (item for item in headers if month_title.casefold() in item[1]), None
        )
        if target_header is None:
            raise TutuAutomationError(f"month {month_title!r} is not visible in date picker")
        header_y = target_header[0]
        next_y = next((item[0] for item in headers if item[0] > header_y), 1e9)
        day_det: Detection | None = None
        for det in snapshot.detections:
            if (det.text or "").strip() != str(day.day):
                continue
            cy = _detection_center_y(det)
            if header_y < cy < next_y:
                day_det = det
                break
        if day_det is None:
            raise TutuAutomationError(
                f"day {day.day} is not visible in {month_title!r}"
            )
        self._session.tap_detection(day_det, snapshot)
        self._session.wait_for("Выбрать", timeout_s=_WAIT_S)
        self._session.tap_text("Выбрать", exact=True, timeout_s=_WAIT_S)
        self._session.wait_for("Найти авиабилеты", timeout_s=_WAIT_S)

    def quotes(self, query: LegQuery) -> QuoteBatch:
        days = query.dates.all_dates()
        if len(days) != 1:
            raise TutuUnsupportedQuery(
                "TutuQuoteSource MVP supports single-day DateRange queries"
            )
        if query.passengers != 1 or query.cabin != Cabin.ECONOMY:
            raise TutuUnsupportedQuery(
                "TutuQuoteSource MVP only supports 1 passenger in economy"
            )
        day = days[0]
        origin_place = self._place(query.origin)
        destination_place = self._place(query.destination)
        self._ensure_search_form()
        self._pick_place("Откуда", origin_place)
        self._pick_place("Куда", destination_place)
        self._select_date(day)
        self._session.tap_text("Найти авиабилеты", exact=True, timeout_s=_WAIT_S)
        snapshot = self._session.wait_for("Фильтры", timeout_s=_WAIT_S)
        retrieved_at = self._now()
        offers = parse_tutu_offers(
            snapshot,
            query=query,
            origin_airport=origin_place.fallback_airport,
            destination_airport=destination_place.fallback_airport,
            retrieved_at=retrieved_at,
            source=self.name,
        )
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
