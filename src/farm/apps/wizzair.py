"""Wizz Air mobile app flight search adapter behind generic QuoteSource seam.

Wizz-specific English labels, searchable route picker, availability calendar,
results-card OCR parsing and safe guest navigation live here. AppSession stays
app-agnostic. The live-first survey of Wizz Air found that its route picker is
a searchable city list, its calendar shows availability (not prices), and its
result cards use ``HH:MM-HH:MM`` plus ``from N EUR`` prices.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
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
from farm.vision.recognition import Detection, TextTarget

WIZZ_FORBIDDEN_SCREENS: tuple[str, ...] = (
    "Passenger details",
    "Passenger information",
    "Payment",
    "Pay now",
    "Booking summary",
    "Continue to payment",
)
_WAIT_S = 20.0
_EN_MONTHS: dict[str, int] = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_MONTH_ABBR: dict[int, str] = {
    1: "Jan",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "May",
    6: "Jun",
    7: "Jul",
    8: "Aug",
    9: "Sep",
    10: "Oct",
    11: "Nov",
    12: "Dec",
}
_MONTH_HEADER_RE = re.compile(r"^([A-Za-z]+)\s+(20\d{2})$")
_DATE_FIELD_RE = re.compile(r"\b\d{1,2}\s+[A-Za-z]{3}\s+20\d{2}\b", re.IGNORECASE)
_TIME_RANGE_RE = re.compile(r"(\d{1,2}:\d{2})\s*[-\u2013\u2014]\s*(\d{1,2}:\d{2})")
_PRICE_FROM_RE = re.compile(r"from\s+([\d.,\s]+?)\s*EUR", re.IGNORECASE)
_DURATION_RE = re.compile(r"(\d+):(\d{2})\s*travel\s*time", re.IGNORECASE)

_AIRPORTS: dict[str, Airport] = {
    "TLL": Airport("TLL", "TLL", "Europe/Tallinn", "EE"),
    "WAW": Airport("WAW", "WAW", "Europe/Warsaw", "PL"),
    "BUD": Airport("BUD", "BUD", "Europe/Budapest", "HU"),
    "VNO": Airport("VNO", "VNO", "Europe/Vilnius", "LT"),
    "TIA": Airport("TIA", "TIA", "Europe/Tirane", "AL"),
    "BOJ": Airport("BOJ", "BOJ", "Europe/Sofia", "BG"),
    "FCO": Airport("FCO", "ROM", "Europe/Rome", "IT"),
    "VCE": Airport("VCE", "VCE", "Europe/Rome", "IT"),
    "GDN": Airport("GDN", "GDN", "Europe/Warsaw", "PL"),
    "KRK": Airport("KRK", "KRK", "Europe/Warsaw", "PL"),
    "LTN": Airport("LTN", "LON", "Europe/London", "GB"),
}


class WizzAirError(RuntimeError):
    """Base error for the Wizz Air adapter."""


class WizzAirUnsupportedQuery(WizzAirError):
    """The MVP Wizz Air adapter cannot express this query."""


class WizzAirAutomationError(WizzAirError):
    """Wizz Air UI did not reach the expected state."""


@dataclass(frozen=True)
class WizzAirPlace:
    search_text: str
    display_text: str
    fallback_airport: Airport


WIZZ_PLACES: dict[str, WizzAirPlace] = {
    "TLL": WizzAirPlace("Tallinn", "Tallinn", _AIRPORTS["TLL"]),
    "WAW": WizzAirPlace("Warsaw", "Warsaw Chopin", _AIRPORTS["WAW"]),
    "BUD": WizzAirPlace("Budapest", "Budapest", _AIRPORTS["BUD"]),
    "VNO": WizzAirPlace("Vilnius", "Vilnius", _AIRPORTS["VNO"]),
    "TIA": WizzAirPlace("Tirana", "Tirana", _AIRPORTS["TIA"]),
    "BOJ": WizzAirPlace("Bourgas", "Bourgas", _AIRPORTS["BOJ"]),
    "FCO": WizzAirPlace("Rome", "Rome Fiumicino", _AIRPORTS["FCO"]),
    "ROM": WizzAirPlace("Rome", "Rome (All Airports)", _AIRPORTS["FCO"]),
    "VCE": WizzAirPlace("Venice", "Venice", _AIRPORTS["VCE"]),
    "GDN": WizzAirPlace("Gdansk", "Gdansk", _AIRPORTS["GDN"]),
    "KRK": WizzAirPlace("Krakow", "Krakow", _AIRPORTS["KRK"]),
    "LTN": WizzAirPlace("London", "London Luton", _AIRPORTS["LTN"]),
    "LON": WizzAirPlace("London", "London (All Airports)", _AIRPORTS["LTN"]),
}


def _normalize_text(value: str) -> str:
    return value.strip().casefold()


def _detection_center_y(det: Detection) -> float:
    box = det.box
    return float(box[1]) + float(box[3]) / 2.0


def _relative_center(
    det: Detection, area: tuple[int, int, int, int] | None, view: FrameView
) -> tuple[float, float]:
    x0, y0, x1, y1 = area or (0, 0, view.width - 1, view.height - 1)
    width = max(1, x1 - x0 + 1)
    height = max(1, y1 - y0 + 1)
    cx, cy = det.center
    return (cx - x0) / width, (cy - y0) / height


def _month_key(text: str) -> tuple[int, int] | None:
    match = _MONTH_HEADER_RE.fullmatch(text.strip())
    if match is None:
        return None
    month = _EN_MONTHS.get(match.group(1).casefold())
    if month is None:
        return None
    return (int(match.group(2)), month)


def _parse_amount_minor(raw: str) -> int | None:
    cleaned = re.sub(r"\s+", "", raw)
    if not cleaned or not any(ch.isdigit() for ch in cleaned):
        return None
    try:
        if "," in cleaned and "." in cleaned:
            decimal_sep = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
            thousand_sep = "." if decimal_sep == "," else ","
            value = Decimal(
                cleaned.replace(thousand_sep, "").replace(decimal_sep, ".")
            )
        else:
            sep = "," if "," in cleaned else ("." if "." in cleaned else "")
            if not sep:
                value = Decimal(cleaned)
            else:
                parts = cleaned.split(sep)
                if len(parts) > 2:
                    if len(parts[-1]) in (1, 2):
                        value = Decimal("".join(parts[:-1]) + "." + parts[-1])
                    else:
                        value = Decimal("".join(parts))
                elif len(parts[-1]) == 3:
                    value = Decimal("".join(parts))
                else:
                    value = Decimal(parts[0] + "." + parts[1])
    except Exception:  # noqa: BLE001 - malformed OCR price is a clean miss
        return None
    minor = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if minor <= 0:
        return None
    return minor


def parse_wizzair_offers(
    snapshot: ScreenSnapshot,
    *,
    query: LegQuery,
    origin_airport: Airport,
    destination_airport: Airport,
    retrieved_at: datetime,
    source: str = "wizzair",
) -> tuple[LegOffer, ...]:
    """Extract visible Wizz Air flight cards from result-screen OCR."""
    view = snapshot.view
    detections = [det for det in snapshot.detections if det.text]

    time_dets: list[Detection] = []
    for det in sorted(detections, key=_detection_center_y):
        if _TIME_RANGE_RE.search(det.text or "") is None:
            continue
        cy = _detection_center_y(det)
        if time_dets and abs(cy - _detection_center_y(time_dets[-1])) <= 8:
            continue
        time_dets.append(det)

    offers: list[LegOffer] = []
    for index, time_det in enumerate(time_dets[:5]):
        match = _TIME_RANGE_RE.search(time_det.text or "")
        if match is None:
            continue
        dep_text, arr_text = match.group(1), match.group(2)
        dep_cy = _detection_center_y(time_det)
        next_cy = (
            _detection_center_y(time_dets[index + 1])
            if index + 1 < len(time_dets)
            else float("inf")
        )
        card_dets = [
            det
            for det in detections
            if dep_cy - 50
            <= _detection_center_y(det)
            < min(next_cy - 25, dep_cy + 220)
        ]
        price_candidates: list[tuple[int, float, Detection]] = []
        for det in card_dets:
            price_match = _PRICE_FROM_RE.search(det.text or "")
            if price_match is None:
                continue
            amount_minor = _parse_amount_minor(price_match.group(1))
            if amount_minor is None:
                continue
            cy = _detection_center_y(det)
            if cy <= dep_cy:
                continue
            price_candidates.append((amount_minor, cy, det))
        if not price_candidates:
            continue
        # Cards can show a struck-through "from" price and the active promo
        # price button; the active price is the lower one and the last row.
        amount_minor, _, price_det = min(
            price_candidates, key=lambda item: (item[0], -item[1])
        )

        duration_minutes: int | None = None
        for det in card_dets:
            duration_match = _DURATION_RE.search(det.text or "")
            if duration_match is not None:
                duration_minutes = (
                    int(duration_match.group(1)) * 60
                    + int(duration_match.group(2))
                )
                break

        dep_hour, dep_minute = map(int, dep_text.split(":"))
        arr_hour, arr_minute = map(int, arr_text.split(":"))
        dep_day = query.dates.start
        depart_local = datetime(
            dep_day.year,
            dep_day.month,
            dep_day.day,
            dep_hour,
            dep_minute,
            tzinfo=origin_airport.zone,
        )
        if duration_minutes is not None:
            arrive_local = (
                depart_local + timedelta(minutes=duration_minutes)
            ).astimezone(destination_airport.zone)
        else:
            arrive_local = datetime(
                dep_day.year,
                dep_day.month,
                dep_day.day,
                arr_hour,
                arr_minute,
                tzinfo=destination_airport.zone,
            )
            if arrive_local.astimezone(timezone.utc) <= depart_local.astimezone(
                timezone.utc
            ):
                arrive_local += timedelta(days=1)

        card_text = " ".join(_normalize_text(det.text or "") for det in card_dets)
        stop_match = re.search(r"(\d+)\s*stop", card_text)
        if stop_match is not None:
            stops = int(stop_match.group(1))
        elif "self-transfer" in card_text or "connection" in card_text:
            stops = 1
        else:
            stops = 0

        origin = origin_airport
        destination = destination_airport
        # Card headers do not always repeat airport codes; default to query
        # airports, but use visible IATA labels when present.
        code_dets = [
            det
            for det in card_dets
            if det.text and re.fullmatch(r"[A-Z]{3}", det.text.strip())
        ]
        for det in code_dets:
            rel_x, _ = _relative_center(det, view.area, view)
            code = (det.text or "").strip().upper()
            if rel_x < 0.45 and code != origin.code and code in _AIRPORTS:
                origin = _AIRPORTS[code]
            elif rel_x > 0.55 and code != destination.code and code in _AIRPORTS:
                destination = _AIRPORTS[code]

        offers.append(
            LegOffer(
                source=source,
                origin=origin,
                destination=destination,
                depart_local=depart_local,
                arrive_local=arrive_local,
                carrier="Wizz Air",
                price=Money(amount_minor, "EUR"),
                stops=stops,
                baggage=BaggageRule(checked_included=False),
                fare_key="wizzair_visible",
                retrieved_at=retrieved_at,
                confidence=min(float(time_det.score), float(price_det.score)),
                evidence_ref=f"wizzair-frame:{view.captured_ns}",
                passengers=query.passengers,
                cabin=query.cabin,
            )
        )
    return tuple(offers)


class WizzAirQuoteSource:
    """MVP Wizz Air adapter: guest one-way single-day quotes from visible cards."""

    name = "wizzair"

    def __init__(
        self,
        session: AppSession,
        *,
        places: Mapping[str, WizzAirPlace] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session = session
        self._places = {
            key.upper(): value for key, value in (places or WIZZ_PLACES).items()
        }
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise WizzAirAutomationError("clock must return timezone-aware datetime")
        return value

    def _place(self, code: str) -> WizzAirPlace:
        place = self._places.get(code.strip().upper())
        if place is None:
            raise WizzAirUnsupportedQuery(
                f"Wizz Air place is not configured: {code!r}"
            )
        return place

    def _ensure_search_form(self) -> ScreenSnapshot:
        snapshot = self._session.snapshot()
        if "Search flights" in " ".join(snapshot.texts):
            return snapshot
        try:
            return self._session.wait_for(
                TextTarget("Search flights", mode="contains"), timeout_s=8.0
            )
        except ScreenTimeoutError as exc:
            raise WizzAirAutomationError(
                "Wizz Air search form is not visible; open Wizz Air on the Flights tab first"
            ) from exc

    def _departure_field_detection(self, snapshot: ScreenSnapshot) -> Detection | None:
        height = snapshot.view.height
        header_y: float | None = None
        for det in snapshot.detections:
            if det.text and "departure" in det.text.casefold():
                header_y = _detection_center_y(det)
                break
        candidates: list[Detection] = []
        for det in snapshot.detections:
            text = (det.text or "").strip()
            if not text:
                continue
            is_date = _DATE_FIELD_RE.search(text) is not None
            if not is_date and text.casefold() != "select date":
                continue
            cy = _detection_center_y(det)
            if header_y is not None and not (header_y < cy < header_y + 120):
                continue
            if cy > 0.70 * height:
                continue
            candidates.append(det)
        if not candidates:
            return None
        return min(candidates, key=lambda det: float(det.box[0]))

    def _pick_place(self, field_label: str, place: WizzAirPlace) -> None:
        self._session.tap_text(field_label, exact=True, timeout_s=_WAIT_S)
        picker_search = TextTarget("Search", mode="exact")
        self._session.wait_for(picker_search, timeout_s=_WAIT_S)
        snapshot = self._session.snapshot()
        clears = [
            det
            for det in snapshot.detections
            if det.text
            and det.text.strip().casefold() in ("x", "×", "✕")
            and det.center[0] > 1000
            and det.center[1] < 0.28 * snapshot.view.height
        ]
        if clears:
            self._session.tap_detection(min(clears, key=lambda d: d.box[1]), snapshot)
            self._session.wait_for(picker_search, timeout_s=_WAIT_S)
        self._session.tap_text(
            "Search",
            exact=True,
            timeout_s=_WAIT_S,
            region=(0.0, 0.05, 1.0, 0.25),
            settle_s=1.0,
        )
        self._session.type_text(place.search_text, settle_s=0.5)
        self._session.tap_text(
            place.display_text,
            exact=True,
            timeout_s=_WAIT_S,
            region=(0.0, 0.15, 0.78, 0.65),
        )
        self._session.wait_for("Search flights", timeout_s=_WAIT_S)

    def _scroll_calendar(self, direction: str) -> None:
        width = self._session.display_w
        height = self._session.display_h
        x = float(width // 2)
        # Controlled one-month step: a slow 500 px drag moves the calendar
        # predictably, unlike fast large flings that overshoot by months.
        if direction == "up":
            start_y = height * 1700 / 2220
            end_y = height * 1200 / 2220
        else:
            start_y = height * 1200 / 2220
            end_y = height * 1700 / 2220
        self._session.swipe_display(
            x,
            float(start_y),
            x,
            float(end_y),
            duration_ms=400,
            settle_s=2.2,
        )

    @staticmethod
    def _calendar_day_detection(
        snapshot: ScreenSnapshot,
        *,
        day: date,
        header_y: float,
        next_y: float,
    ) -> Detection | None:
        height = snapshot.view.height
        # If the next month header is off-screen, keep the search within one
        # month grid below the target header so a same-numbered day in the
        # following month is never picked.
        limit_y = min(next_y, header_y + 0.40 * height, 0.86 * height)
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and det.text.strip() == str(day.day)
            and header_y < _detection_center_y(det) < limit_y
        ]
        if not candidates:
            return None
        return min(candidates, key=_detection_center_y)

    def _pick_calendar_day(self, day: date) -> None:
        target_key = (day.year, day.month)
        for _ in range(20):
            snapshot = self._session.snapshot()
            detections = [det for det in snapshot.detections if det.text]
            headers: list[tuple[int, int, float]] = []
            for det in detections:
                key = _month_key(det.text or "")
                if key is not None:
                    headers.append((key[0], key[1], _detection_center_y(det)))
            headers.sort(key=lambda item: item[2])
            target_header = next(
                (item for item in headers if (item[0], item[1]) == target_key),
                None,
            )
            if target_header is not None:
                header_y = target_header[2]
                next_y = next(
                    (item[2] for item in headers if item[2] > header_y),
                    float("inf"),
                )
                day_det = self._calendar_day_detection(
                    snapshot, day=day, header_y=header_y, next_y=next_y
                )
                if day_det is not None:
                    self._session.tap_detection(day_det, snapshot, settle_s=1.0)
                    return
                # The month is on-screen; re-read a fresh frame (animation or
                # a single OCR miss can hide the day) before scrolling away.
                for _ in range(2):
                    retry = self._session.snapshot()
                    day_det = self._calendar_day_detection(
                        retry, day=day, header_y=header_y, next_y=next_y
                    )
                    if day_det is not None:
                        self._session.tap_detection(day_det, retry, settle_s=1.0)
                        return
                self._scroll_calendar("up")
            elif not headers:
                continue
            else:
                visible_keys = [(item[0], item[1]) for item in headers]
                if target_key > max(visible_keys):
                    self._scroll_calendar("up")
                elif target_key < min(visible_keys):
                    self._scroll_calendar("down")
                else:
                    # Calendar animation may hide a month header in one OCR
                    # frame; do a small nudge rather than jumping months.
                    self._scroll_calendar("up")
        raise WizzAirAutomationError(
            f"date {day.isoformat()} is not visible in the Wizz Air date picker"
        )

    def _select_date(self, day: date) -> None:
        snapshot = self._ensure_search_form()
        dep_det = self._departure_field_detection(snapshot)
        if dep_det is None:
            raise WizzAirAutomationError("departure date field is not visible")
        self._session.tap_detection(dep_det, snapshot, settle_s=1.5)
        self._session.wait_for("OUTBOUND", timeout_s=_WAIT_S)
        self._pick_calendar_day(day)
        date_anchor = TextTarget(
            rf"\b0?{day.day}\s+{_MONTH_ABBR[day.month]}\s+{day.year}\b",
            mode="regex",
        )
        try:
            self._session.wait_for(date_anchor, timeout_s=8.0)
        except ScreenTimeoutError as exc:
            raise WizzAirAutomationError(
                f"date {day.isoformat()} was not selectable in Wizz Air calendar"
            ) from exc

        snapshot = self._session.snapshot()
        height = snapshot.view.height
        bottom_one_way = [
            det
            for det in snapshot.detections
            if det.text
            and det.text.strip().casefold() == "one-way"
            and _detection_center_y(det) > 0.75 * height
        ]
        if bottom_one_way:
            self._session.tap_detection(
                min(bottom_one_way, key=_detection_center_y), snapshot, settle_s=1.0
            )
            try:
                self._session.wait_for("Search flights", timeout_s=5.0)
                return
            except ScreenTimeoutError:
                pass
        self._session.tap_text("OK", exact=True, timeout_s=_WAIT_S)
        self._session.wait_for("Search flights", timeout_s=_WAIT_S)

    def quotes(self, query: LegQuery) -> QuoteBatch:
        days = query.dates.all_dates()
        if len(days) != 1:
            raise WizzAirUnsupportedQuery(
                "WizzAirQuoteSource MVP supports single-day DateRange queries"
            )
        if query.passengers != 1 or query.cabin != Cabin.ECONOMY:
            raise WizzAirUnsupportedQuery(
                "WizzAirQuoteSource MVP only supports 1 passenger in economy"
            )
        day = days[0]
        origin_place = self._place(query.origin)
        destination_place = self._place(query.destination)
        self._ensure_search_form()
        self._pick_place("Leaving from", origin_place)
        self._pick_place("Going to", destination_place)
        self._select_date(day)
        self._session.tap_text("Search flights", timeout_s=_WAIT_S)
        snapshot = self._session.wait_for(
            "Select flight outbound", timeout_s=_WAIT_S
        )
        retrieved_at = self._now()
        offers = parse_wizzair_offers(
            snapshot,
            query=query,
            origin_airport=origin_place.fallback_airport,
            destination_airport=destination_place.fallback_airport,
            retrieved_at=retrieved_at,
            source=self.name,
        )
        if not offers:
            raise WizzAirAutomationError(
                "no flight cards parsed from Wizz Air results"
            )
        exact_offers = filter_offers(offers, query)
        return QuoteBatch(
            source=self.name,
            query=query,
            offers=exact_offers,
            coverage=Coverage(
                requested_dates=(day,),
                searched_dates=(day,),
                notes=(
                    "WizzAirQuoteSource MVP: single day per call; visible result cards only; "
                    "calendar shows availability not prices; basic fare with no checked bag; "
                    "prices in displayed app currency (EUR)",
                ),
                filters_approximate=True,
            ),
            retrieved_at=retrieved_at,
        )
