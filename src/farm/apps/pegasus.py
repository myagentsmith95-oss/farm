"""Pegasus Airlines flight search adapter behind the generic QuoteSource seam.

Pegasus-specific English labels, route/date pickers, calendar scrolling and
visible-card OCR parsing live here. AppSession remains app-agnostic.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone

from farm.apps.pegasus_results import parse_pegasus_offers
from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.travel.filters import filter_offers
from farm.travel.model import (
    Airport,
    Cabin,
    Coverage,
    LegQuery,
    QuoteBatch,
)
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection, TextTarget

PEGASUS_FORBIDDEN_SCREENS: tuple[str, ...] = (
    "Passenger Information",
    "Passenger Details",
    "Payment",
    "Pay Now",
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
_MONTH_HEADER_RE = re.compile(r"^([a-z]+)\s+(20\d{2})$", re.IGNORECASE)
class PegasusError(RuntimeError):
    """Base error for the Pegasus adapter."""


class PegasusUnsupportedQuery(PegasusError):
    """The MVP Pegasus adapter cannot express this query."""


class PegasusAutomationError(PegasusError):
    """Pegasus UI did not reach the expected state."""


@dataclass(frozen=True)
class PegasusPlace:
    search_text: str
    display_text: str
    fallback_airport: Airport


PEGASUS_PLACES: dict[str, PegasusPlace] = {
    "MOW": PegasusPlace(
        "Moscow",
        "Moscow-Vnukovo",
        Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    ),
    "VKO": PegasusPlace(
        "Moscow",
        "Moscow-Vnukovo",
        Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    ),
    "AYT": PegasusPlace(
        "Antalya",
        "Antalya",
        Airport("AYT", "AYT", "Europe/Istanbul", "TR"),
    ),
    "TLL": PegasusPlace(
        "Tallinn",
        "Tallinn",
        Airport("TLL", "TLL", "Europe/Tallinn", "EE"),
    ),
    "EVN": PegasusPlace(
        "Yerevan",
        "Yerevan",
        Airport("EVN", "EVN", "Asia/Yerevan", "AM"),
    ),
    "HEL": PegasusPlace(
        "Helsinki",
        "Helsinki",
        Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
    ),
}


def _has_exact(snapshot: ScreenSnapshot, value: str) -> bool:
    wanted = value.strip().casefold()
    return any(
        det.text and det.text.strip().casefold() == wanted
        for det in snapshot.detections
    )


def _detection_center_y(det: Detection) -> float:
    box = det.box
    return float(box[1]) + float(box[3]) / 2.0


def _relative_center(
    det: Detection, area: tuple[int, int, int, int] | None, view: FrameView
) -> tuple[float, float]:
    x0, y0, x1, y1 = area or (
        0,
        0,
        view.width - 1,
        view.height - 1,
    )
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


class PegasusQuoteSource:
    """MVP Pegasus adapter: guest one-way single-day quotes from visible cards."""

    name = "pegasus"

    def __init__(
        self,
        session: AppSession,
        *,
        places: Mapping[str, PegasusPlace] | None = None,
        clock: Callable[[], datetime] | None = None,
        manage_preferences: bool = True,
    ) -> None:
        self._session = session
        self._places = {
            key.upper(): value for key, value in (places or PEGASUS_PLACES).items()
        }
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._manage_preferences = manage_preferences

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise PegasusAutomationError(
                "clock must return timezone-aware datetime"
            )
        return value

    def _place(self, code: str) -> PegasusPlace:
        place = self._places.get(code.strip().upper())
        if place is None:
            raise PegasusUnsupportedQuery(
                f"Pegasus place is not configured: {code!r}"
            )
        return place

    def _ensure_search_form(self) -> ScreenSnapshot:
        snapshot = self._session.snapshot()
        if snapshot.matching_text("SEARCH CHEAP FLIGHTS", mode="contains") is None:
            raise PegasusAutomationError(
                "Pegasus search form is not visible; open the Home tab first"
            )
        return snapshot

    def _tap_top_exact(self, query: str) -> None:
        snapshot = self._session.wait_for(
            TextTarget(query, mode="exact"), timeout_s=_WAIT_S
        )
        matches = [
            det
            for det in snapshot.detections
            if det.text and det.text.strip().casefold() == query.casefold()
        ]
        if not matches:
            raise PegasusAutomationError(f"text not found on screen: {query!r}")
        self._session.tap_detection(
            min(matches, key=_detection_center_y), snapshot
        )

    def _route_field_detection(
        self, snapshot: ScreenSnapshot, y0: float, y1: float
    ) -> Detection:
        height = snapshot.view.height
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and y0 * height
            <= _detection_center_y(det)
            <= y1 * height
            and det.text.strip().casefold() not in ("from", "to")
        ]
        if not candidates:
            raise PegasusAutomationError("route field is not visible")
        return max(candidates, key=lambda det: det.box[2])

    def _fill_place(self, place: PegasusPlace, *, y0: float, y1: float) -> None:
        snapshot = self._session.snapshot()
        detection = self._route_field_detection(snapshot, y0, y1)
        box = detection.box
        # Tap the right edge of the field text so backspace clears the whole
        # prefilled value, then type the fresh Latin transliteration.
        fx = float(box[0]) + float(box[2]) - 2.0
        fy = _detection_center_y(detection)
        dx, dy = snapshot.view.full_to_display(
            fx, fy, self._session.display_w, self._session.display_h
        )
        self._session.tap_display(float(dx), float(dy), settle_s=0.3, guard=True)
        self._session.press_key("DEL", count=32, settle_s=0.3, guard=True)
        self._session.type_text(place.search_text, settle_s=0.3)
        self._session.wait_for("Search Results", timeout_s=_WAIT_S)
        self._session.tap_target(
            TextTarget(
                place.display_text,
                mode="exact",
                region=(0.0, 0.35, 1.0, 0.85),
            )
        )

    def ensure_preferences(self) -> None:
        """Ensure Pegasus app language is English and currency is EUR."""
        session = self._session
        session.tap_text(
            "More",
            exact=True,
            timeout_s=_WAIT_S,
            region=(0.0, 0.80, 1.0, 1.0),
        )
        session.wait_for("Settings", timeout_s=_WAIT_S)
        session.tap_text("Settings", exact=True, timeout_s=_WAIT_S)
        session.wait_for("Language Selection", timeout_s=_WAIT_S)
        snapshot = session.snapshot()
        if not _has_exact(snapshot, "English"):
            session.tap_text("Language Selection", exact=True, timeout_s=_WAIT_S)
            session.wait_for("Turkish", timeout_s=_WAIT_S)
            session.tap_text("English", exact=True, timeout_s=_WAIT_S)
            snapshot = session.wait_for("English", timeout_s=_WAIT_S)
        if not _has_exact(snapshot, "EUR"):
            session.tap_text("Currency", exact=True, timeout_s=_WAIT_S)
            session.wait_for("EUR", timeout_s=_WAIT_S)
            session.tap_text(
                "EUR",
                exact=True,
                timeout_s=_WAIT_S,
                region=(0.0, 0.60, 1.0, 0.95),
            )
            snapshot = session.wait_for("EUR", timeout_s=_WAIT_S)
        snapshot = session.snapshot()
        if not (_has_exact(snapshot, "English") and _has_exact(snapshot, "EUR")):
            raise PegasusAutomationError(
                "Pegasus preferences were not confirmed as English/EUR"
            )
        session.tap_text(
            "Home",
            exact=True,
            timeout_s=_WAIT_S,
            region=(0.0, 0.80, 1.0, 1.0),
        )
        session.wait_for("SEARCH CHEAP FLIGHTS", timeout_s=_WAIT_S)

    def _select_route(self, origin: PegasusPlace, destination: PegasusPlace) -> None:
        snapshot = self._session.snapshot()
        excluded = {
            "one-way",
            "return",
            "departure date",
            "return date",
            "passengers",
            "search cheap flights",
            "where should i go?",
            "from",
            "to",
            "x",
            ".",
        }
        dep_date = next(
            (
                det
                for det in snapshot.detections
                if det.text and "departure date" in det.text.casefold()
            ),
            None,
        )
        if dep_date is not None:
            dep_cy = _detection_center_y(dep_date)
            low = dep_cy - 0.16 * snapshot.view.height
            high = dep_cy - 0.02 * snapshot.view.height
        else:
            low = 0.25 * snapshot.view.height
            high = 0.60 * snapshot.view.height
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and low <= _detection_center_y(det) <= high
            and det.text.strip().casefold() not in excluded
            and not re.search(r"\d", det.text)
        ]
        if candidates:
            route_field = max(candidates, key=lambda det: float(det.box[2]))
            self._session.tap_detection(route_field, snapshot, settle_s=0.5)
        else:
            self._session.tap_target(
                TextTarget(
                    r"^\s*(?:From|To)\s*$",
                    mode="regex",
                    region=(0.0, 0.10, 1.0, 0.70),
                )
            )
        self._session.wait_for("Select Route", timeout_s=_WAIT_S)
        self._fill_place(origin, y0=0.12, y1=0.20)
        self._session.wait_for("Select Route", timeout_s=_WAIT_S)
        self._fill_place(destination, y0=0.22, y1=0.28)
        self._session.wait_for("SEARCH CHEAP FLIGHTS", timeout_s=_WAIT_S)

    def _scroll_calendar(self, direction: str, *, distance: str) -> None:
        width = self._session.display_w
        height = self._session.display_h
        x = float(width // 2)
        if direction == "up":
            start_y = height * (0.72 if distance == "small" else 0.78)
            end_y = height * (0.52 if distance == "small" else 0.32)
        else:
            start_y = height * (0.52 if distance == "small" else 0.32)
            end_y = height * (0.72 if distance == "small" else 0.78)
        self._session.swipe_display(
            x,
            float(start_y),
            x,
            float(end_y),
            duration_ms=300,
            settle_s=1.0,
        )

    def _pick_calendar_day(self, day: date) -> None:
        target_key = (day.year, day.month)
        for _ in range(10):
            snapshot = self._session.snapshot()
            headers: list[tuple[int, int, float, Detection]] = []
            for det in snapshot.detections:
                if not det.text:
                    continue
                key = _month_key(det.text)
                if key is not None:
                    headers.append((key[0], key[1], _detection_center_y(det), det))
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
                day_det = next(
                    (
                        det
                        for det in snapshot.detections
                        if det.text
                        and det.text.strip() == str(day.day)
                        and header_y < _detection_center_y(det) < next_y
                        and _detection_center_y(det) < 0.84 * snapshot.view.height
                    ),
                    None,
                )
                if day_det is not None:
                    self._session.tap_detection(day_det, snapshot)
                    return
                if header_y > 0.34 * snapshot.view.height:
                    self._scroll_calendar("up", distance="small")
                else:
                    self._scroll_calendar("down", distance="small")
            elif not headers:
                self._scroll_calendar("up", distance="small")
            else:
                visible_keys = [(item[0], item[1]) for item in headers]
                if target_key > max(visible_keys):
                    self._scroll_calendar("up", distance="large")
                elif target_key < min(visible_keys):
                    self._scroll_calendar("down", distance="large")
                else:
                    self._scroll_calendar("up", distance="small")
        raise PegasusAutomationError(
            f"date {day.isoformat()} is not visible in the Pegasus date picker"
        )

    def _select_date(self, day: date) -> None:
        self._session.tap_text(
            "Departure date",
            exact=True,
            timeout_s=_WAIT_S,
        )
        self._session.wait_for("Date Selection", timeout_s=_WAIT_S)
        self._pick_calendar_day(day)
        date_target = TextTarget(
            rf"\b0?{day.day}\s*[.,]\s*{day.month:02d}\s*[.,]\s*{day.year}\b",
            mode="regex",
        )
        self._session.wait_for(date_target, timeout_s=_WAIT_S)
        settle = getattr(self._session, "wait_settled", None)
        if callable(settle):
            try:
                settle(timeout_s=2.0, poll_s=0.15, stable_reads=3)
            except ScreenTimeoutError:
                pass
        for attempt in range(2):
            self._session.tap_text("Confirm Date", exact=True, timeout_s=_WAIT_S)
            try:
                self._session.wait_for(
                    "SEARCH CHEAP FLIGHTS",
                    timeout_s=8.0 if attempt == 0 else _WAIT_S,
                )
            except ScreenTimeoutError:
                if attempt == 1:
                    raise
                continue
            break
        self._session.wait_for(date_target, timeout_s=_WAIT_S)

    def quotes(self, query: LegQuery) -> QuoteBatch:
        days = query.dates.all_dates()
        if len(days) != 1:
            raise PegasusUnsupportedQuery(
                "PegasusQuoteSource MVP supports single-day DateRange queries"
            )
        if query.passengers != 1 or query.cabin != Cabin.ECONOMY:
            raise PegasusUnsupportedQuery(
                "PegasusQuoteSource MVP only supports 1 passenger in economy"
            )
        day = days[0]
        origin_place = self._place(query.origin)
        destination_place = self._place(query.destination)
        self._ensure_search_form()
        if self._manage_preferences:
            self.ensure_preferences()
        self._select_route(origin_place, destination_place)
        self._tap_top_exact("One-way")
        self._select_date(day)
        self._session.tap_text(
            "SEARCH CHEAP FLIGHTS", exact=True, timeout_s=_WAIT_S
        )
        snapshot = self._session.wait_for("Departure Flights", timeout_s=_WAIT_S)
        retrieved_at = self._now()
        offers = parse_pegasus_offers(
            snapshot,
            query=query,
            origin_airport=origin_place.fallback_airport,
            destination_airport=destination_place.fallback_airport,
            retrieved_at=retrieved_at,
            source=self.name,
        )
        if not offers:
            raise PegasusAutomationError(
                "no flight cards parsed from Pegasus results"
            )
        exact_offers = filter_offers(offers, query)
        currencies = sorted({offer.price.currency for offer in exact_offers})
        currency_text = ",".join(currencies) if currencies else "none"
        return QuoteBatch(
            source=self.name,
            query=query,
            offers=exact_offers,
            coverage=Coverage(
                requested_dates=(day,),
                searched_dates=(day,),
                notes=(
                    "PegasusQuoteSource MVP: single day per call; visible result cards only; "
                    "exact constraints applied locally; prices in displayed app currency "
                    f"({currency_text})",
                ),
                filters_approximate=True,
            ),
            retrieved_at=retrieved_at,
        )
