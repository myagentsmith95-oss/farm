"""Pegasus Airlines flight search adapter behind the generic QuoteSource seam.

Pegasus-specific English labels, route/date pickers, calendar scrolling and
visible-card OCR parsing live here. AppSession remains app-agnostic.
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
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_DURATION_RE = re.compile(r"(\d+)\s*h\s*(\d+)\s*m", re.IGNORECASE)
_PRICE_SUFFIX_RE = re.compile(
    r"(\d[\d.,\s]*?)\s*(TL|TRY|₽|RUB|USD|\$|EUR|€)", re.IGNORECASE
)
_PRICE_PREFIX_RE = re.compile(
    r"(TL|TRY|₽|RUB|USD|\$|EUR|€)\s*(\d[\d.,\s]*)", re.IGNORECASE
)
_CURRENCIES: dict[str, str] = {
    "TL": "TRY",
    "TRY": "TRY",
    "₽": "RUB",
    "RUB": "RUB",
    "USD": "USD",
    "$": "USD",
    "EUR": "EUR",
    "€": "EUR",
}
_AIRPORTS: dict[str, Airport] = {
    "VKO": Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    "SVO": Airport("SVO", "MOW", "Europe/Moscow", "RU"),
    "DME": Airport("DME", "MOW", "Europe/Moscow", "RU"),
    "AYT": Airport("AYT", "AYT", "Europe/Istanbul", "TR"),
    "SAW": Airport("SAW", "IST", "Europe/Istanbul", "TR"),
    "IST": Airport("IST", "IST", "Europe/Istanbul", "TR"),
    "TLL": Airport("TLL", "TLL", "Europe/Tallinn", "EE"),
    "EVN": Airport("EVN", "EVN", "Asia/Yerevan", "AM"),
    "HEL": Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
}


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


def _normalize_text(value: str) -> str:
    return value.strip().casefold()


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


def _price_from_text(text: str) -> tuple[int, str] | None:
    cleaned = text.strip()
    suffix = _PRICE_SUFFIX_RE.fullmatch(cleaned)
    if suffix is not None:
        amount_raw, currency_raw = suffix.group(1), suffix.group(2)
    else:
        prefix = _PRICE_PREFIX_RE.fullmatch(cleaned)
        if prefix is None:
            return None
        currency_raw, amount_raw = prefix.group(1), prefix.group(2)
    currency = _CURRENCIES.get(currency_raw.upper())
    if currency is None:
        return None
    amount_minor = _parse_amount_minor(amount_raw)
    if amount_minor is None:
        return None
    return (amount_minor, currency)


def _airport_for_code(code: str, fallback: Airport) -> Airport:
    return _AIRPORTS.get(code.strip().upper(), fallback)


def _duration_minutes(card_dets: list[Detection]) -> int | None:
    for det in sorted(card_dets, key=_detection_center_y):
        if not det.text:
            continue
        match = _DURATION_RE.search(det.text)
        if match is not None:
            return int(match.group(1)) * 60 + int(match.group(2))
    return None


def parse_pegasus_offers(
    snapshot: ScreenSnapshot,
    *,
    query: LegQuery,
    origin_airport: Airport,
    destination_airport: Airport,
    retrieved_at: datetime,
    source: str = "pegasus",
) -> tuple[LegOffer, ...]:
    """Extract visible Pegasus result cards from OCR detections."""
    view = snapshot.view
    detections = [det for det in snapshot.detections if det.text]
    departures = sorted(
        (
            det
            for det in detections
            if _TIME_RE.fullmatch((det.text or "").strip())
            and _relative_center(det, view.area, view)[0] < 0.45
            and _relative_center(det, view.area, view)[1] > 0.30
        ),
        key=_detection_center_y,
    )
    unique_departures: list[Detection] = []
    for det in departures:
        cy = _detection_center_y(det)
        if (
            not unique_departures
            or abs(cy - _detection_center_y(unique_departures[-1])) > 8
        ):
            unique_departures.append(det)

    offers: list[LegOffer] = []
    for index, dep_det in enumerate(unique_departures[:5]):
        dep_cy = _detection_center_y(dep_det)
        next_cy = (
            _detection_center_y(unique_departures[index + 1])
            if index + 1 < len(unique_departures)
            else 1e9
        )
        arr_dets = [
            det
            for det in detections
            if _TIME_RE.fullmatch((det.text or "").strip())
            and _relative_center(det, view.area, view)[0] > 0.55
            and abs(_detection_center_y(det) - dep_cy) <= 24
        ]
        if not arr_dets:
            continue
        arr_det = min(
            arr_dets, key=lambda det: abs(_detection_center_y(det) - dep_cy)
        )
        card_dets = [
            det
            for det in detections
            if dep_cy - 60
            <= _detection_center_y(det)
            < min(next_cy - 40, dep_cy + 250)
        ]
        price_candidates: list[tuple[float, int, str, Detection]] = []
        for det in card_dets:
            parsed = _price_from_text(det.text or "")
            if parsed is None:
                continue
            cy = _detection_center_y(det)
            if cy <= dep_cy + 20:
                continue
            price_candidates.append((cy, parsed[0], parsed[1], det))
        if not price_candidates:
            continue
        price_candidates.sort(key=lambda item: item[0])
        _, amount_minor, currency, price_det = price_candidates[0]

        origin_det = next(
            (
                det
                for det in card_dets
                if re.fullmatch(r"[A-Z]{3}", (det.text or "").strip())
                and _relative_center(det, view.area, view)[0] < 0.45
                and _detection_center_y(det) < dep_cy
            ),
            None,
        )
        destination_det = next(
            (
                det
                for det in card_dets
                if re.fullmatch(r"[A-Z]{3}", (det.text or "").strip())
                and _relative_center(det, view.area, view)[0] > 0.55
                and _detection_center_y(det) < dep_cy
            ),
            None,
        )
        origin = _airport_for_code(
            (origin_det.text or "") if origin_det is not None else "",
            origin_airport,
        )
        destination = _airport_for_code(
            (destination_det.text or "") if destination_det is not None else "",
            destination_airport,
        )

        card_text = " ".join(_normalize_text(det.text or "") for det in card_dets)
        via_airports = re.findall(r"\bvia\s+[a-z]{3}\b", card_text)
        if "direct" in card_text:
            stops = 0
        else:
            stop_match = re.search(r"(\d+)\s*stop", card_text)
            if stop_match is not None:
                stops = int(stop_match.group(1))
            elif "connecting" in card_text:
                stops = 1
            elif via_airports:
                stops = len(via_airports)
            elif "layover" in card_text:
                stops = 1
            else:
                stops = 0

        duration_minutes = _duration_minutes(card_dets)
        dep_text = (dep_det.text or "").strip()
        arr_text = (arr_det.text or "").strip()
        dep_hour, dep_minute = map(int, dep_text.split(":"))
        arr_hour, arr_minute = map(int, arr_text.split(":"))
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
            if arrive_local.astimezone(timezone.utc) <= depart_local.astimezone(
                timezone.utc
            ):
                arrive_local += timedelta(days=1)

        offers.append(
            LegOffer(
                source=source,
                origin=origin,
                destination=destination,
                depart_local=depart_local,
                arrive_local=arrive_local,
                carrier="Pegasus Airlines",
                price=Money(amount_minor, currency),
                stops=stops,
                baggage=BaggageRule(checked_included=False),
                fare_key="pegasus_visible",
                retrieved_at=retrieved_at,
                confidence=min(
                    float(dep_det.score),
                    float(arr_det.score),
                    float(price_det.score),
                ),
                evidence_ref=f"pegasus-frame:{view.captured_ns}",
                passengers=query.passengers,
                cabin=query.cabin,
            )
        )
    return tuple(offers)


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
