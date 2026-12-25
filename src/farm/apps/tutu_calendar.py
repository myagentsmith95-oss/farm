"""Tutu fare-calendar extraction for a targeted one-way directed market.

The Tutu date picker displays a monthly grid of day numbers with a "from"
price beneath each day. This module parses that grid by geometry and records
directed-market calendar observations without pretending they are full flight
offers.
"""

from __future__ import annotations

import calendar as month_calendar
import re
import statistics
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from farm.apps.calendar_viewport import (
    CalendarContent,
    center_calendar_viewport,
)
from farm.apps.session import AppSession, ScreenSnapshot
from farm.apps.tutu import (
    _WAIT_S,
    TUTU_PLACES,
    TutuPlace,
    TutuQuoteSource,
    validate_tutu_scope,
)
from farm.apps.tutu_calendar_view import (
    TutuCalendarSnapshot,
    day_token_number,
)
from farm.travel.calendar import (
    CalendarPriceObservation,
    ObservationStatus,
    ScanRun,
)
from farm.travel.model import Money
from farm.vision.recognition import Detection

_PRICE_RE = re.compile(r"^(?:от\s*)?(\d[\d\s]{0,12}?)\s*(?:[₽P])?$", re.IGNORECASE)
_ROW_TOLERANCE_FRACTION = 30.0 / 1080.0
_DAY_PRICE_DELTA_FRACTION = 21.0 / 1080.0
_MAX_COLUMN_TOLERANCE_FRACTION = 42.0 / 494.0


@dataclass(frozen=True)
class _PriceCell:
    amount_rub: int
    detection: Detection
    center_x: float
    center_y: float


def _center_x(det: Detection) -> float:
    return float(det.box[0]) + float(det.box[2]) / 2.0


def _center_y(det: Detection) -> float:
    return float(det.box[1]) + float(det.box[3]) / 2.0


def _crop_geometry(snapshot: ScreenSnapshot) -> tuple[float, float]:
    area = snapshot.view.area or (
        0,
        0,
        snapshot.view.width - 1,
        snapshot.view.height - 1,
    )
    return float(area[0]), float(area[2] - area[0] + 1)


def visible_tutu_months(snapshot: ScreenSnapshot) -> tuple[tuple[int, int], ...]:
    return TutuCalendarSnapshot(snapshot).visible_months


def _parse_price(det: Detection) -> _PriceCell | None:
    if not det.text:
        return None
    match = _PRICE_RE.fullmatch(det.text.strip())
    if match is None:
        return None
    digits = re.sub(r"\s+", "", match.group(1))
    if not digits.isdigit():
        return None
    value = int(digits)
    if value < 100:
        return None
    return _PriceCell(value, det, _center_x(det), _center_y(det))


def _cluster_centers(values: list[float], tolerance: float) -> list[float]:
    if not values:
        return []
    ordered = sorted(values)
    clusters: list[list[float]] = [[ordered[0]]]
    for value in ordered[1:]:
        current_mean = statistics.fmean(clusters[-1])
        if abs(value - current_mean) <= tolerance:
            clusters[-1].append(value)
        else:
            clusters.append([value])
    return [statistics.fmean(cluster) for cluster in clusters]


def _fit_columns(column_xs: dict[int, list[float]]) -> list[float] | None:
    known = [
        (column, statistics.median(values))
        for column, values in sorted(column_xs.items())
        if values
    ]
    if len(known) < 2:
        return None
    mean_col = statistics.fmean(col for col, _ in known)
    mean_x = statistics.fmean(x for _, x in known)
    variance = sum((col - mean_col) ** 2 for col, _ in known)
    if variance == 0:
        return None
    covariance = sum((col - mean_col) * (x - mean_x) for col, x in known)
    slope = covariance / variance
    if slope <= 0:
        return None
    intercept = mean_x - slope * mean_col
    return [intercept + slope * column for column in range(7)]


def _parse_month_section(
    snapshot: ScreenSnapshot,
    *,
    year: int,
    month: int,
    header_y: float,
    section_end_y: float,
    origin_city: str,
    destination_city: str,
    source: str,
    observed_at: datetime,
) -> list[CalendarPriceObservation]:
    last_day = month_calendar.monthrange(year, month)[1]
    first_weekday = date(year, month, 1).weekday()  # Monday=0
    height = snapshot.view.height
    _, crop_w = _crop_geometry(snapshot)
    row_tolerance = _ROW_TOLERANCE_FRACTION * height
    day_price_delta = _DAY_PRICE_DELTA_FRACTION * height
    max_column_tolerance = _MAX_COLUMN_TOLERANCE_FRACTION * crop_w
    detections = [
        det
        for det in snapshot.detections
        if det.text
        and header_y < _center_y(det) < section_end_y
        and _center_y(det) < 0.94 * height
    ]
    days: list[tuple[Detection, int]] = []
    prices: list[_PriceCell] = []
    for det in detections:
        text = (det.text or "").strip()
        day_value = day_token_number(text)
        if day_value is not None and 1 <= day_value <= last_day:
            days.append((det, day_value))
            continue
        price_cell = _parse_price(det)
        if price_cell is not None:
            prices.append(price_cell)

    if not days and not prices:
        return []

    column_xs: dict[int, list[float]] = {}
    for det, day_value in days:
        column = date(year, month, day_value).weekday()
        column_xs.setdefault(column, []).append(_center_x(det))
    column_centers = _fit_columns(column_xs)
    if column_centers is None:
        # Fallback to fixed relative spacing if geometry fit lacks anchors.
        return []
    spacing = column_centers[-1] - column_centers[0]
    if spacing <= 0:
        return []
    column_step = spacing / 6.0
    max_col_tolerance = min(max_column_tolerance, column_step * 0.48)

    row_anchors = [_center_y(det) for det, _ in days] + [
        price.center_y - day_price_delta for price in prices
    ]
    row_centers = _cluster_centers(row_anchors, row_tolerance)
    if not row_centers:
        return []

    def row_index(y: float) -> int | None:
        distances = [abs(y - center) for center in row_centers]
        best = min(range(len(row_centers)), key=lambda i: distances[i])
        return best if distances[best] <= row_tolerance else None

    day_cells: dict[tuple[int, int], tuple[Detection, int]] = {}
    for det, day_value in days:
        row = row_index(_center_y(det))
        if row is None:
            continue
        col = date(year, month, day_value).weekday()
        existing = day_cells.get((row, col))
        if existing is None or det.score > existing[0].score:
            day_cells[(row, col)] = (det, day_value)

    price_cells: dict[tuple[int, int], _PriceCell] = {}
    for cell in prices:
        row = row_index(cell.center_y - day_price_delta)
        if row is None:
            continue
        col = min(
            range(7),
            key=lambda i: abs(cell.center_x - column_centers[i]),
        )
        if abs(cell.center_x - column_centers[col]) > max_col_tolerance:
            continue
        existing_price = price_cells.get((row, col))
        if existing_price is None or cell.detection.score > existing_price.detection.score:
            price_cells[(row, col)] = cell

    observations: list[CalendarPriceObservation] = []
    evidence_ref = f"tutu-frame:{snapshot.view.captured_ns}"
    occupied = set(day_cells) | set(price_cells)
    for row, col in sorted(occupied):
        day_number = row * 7 + col - first_weekday + 1
        if not (1 <= day_number <= last_day):
            continue
        travel_date = date(year, month, day_number)
        day_cell = day_cells.get((row, col))
        price_cell = price_cells.get((row, col))
        if price_cell is not None:
            confidence = price_cell.detection.score
            notes: tuple[str, ...] = ()
            if day_cell is not None:
                confidence = min(confidence, day_cell[0].score)
            else:
                notes = ("price assigned by calendar grid geometry",)
            observations.append(
                CalendarPriceObservation(
                    source=source,
                    origin_city=origin_city,
                    destination_city=destination_city,
                    travel_date=travel_date,
                    status=ObservationStatus.OBSERVED,
                    observed_at=observed_at,
                    price=Money(price_cell.amount_rub * 100, "RUB"),
                    confidence=min(1.0, float(confidence)),
                    evidence_ref=evidence_ref,
                    notes=notes,
                )
            )
        elif day_cell is not None:
            observations.append(
                CalendarPriceObservation(
                    source=source,
                    origin_city=origin_city,
                    destination_city=destination_city,
                    travel_date=travel_date,
                    status=ObservationStatus.UNAVAILABLE,
                    observed_at=observed_at,
                    confidence=min(1.0, float(day_cell[0].score)),
                    evidence_ref=evidence_ref,
                    notes=("no price shown in calendar cell",),
                )
            )
    return observations


def parse_tutu_month(
    snapshot: ScreenSnapshot,
    *,
    year: int,
    month: int,
    origin_city: str,
    destination_city: str,
    source: str = "tutu",
    observed_at: datetime,
) -> tuple[CalendarPriceObservation, ...]:
    """Extract one centered Tutu month grid."""
    headers = TutuCalendarSnapshot(snapshot).headers
    for index, item in enumerate(headers):
        if (item[0], item[1]) != (year, month):
            continue
        next_y = (
            headers[index + 1][2]
            if index + 1 < len(headers)
            else float(snapshot.view.height)
        )
        return tuple(
            _parse_month_section(
                snapshot,
                year=year,
                month=month,
                header_y=item[2],
                section_end_y=next_y,
                origin_city=origin_city,
                destination_city=destination_city,
                source=source,
                observed_at=observed_at,
            )
        )
    return ()


def parse_tutu_calendar(
    snapshot: ScreenSnapshot,
    *,
    origin_city: str,
    destination_city: str,
    source: str = "tutu",
    observed_at: datetime,
) -> tuple[CalendarPriceObservation, ...]:
    """Extract visible Tutu calendar cells for all visible month grids."""
    headers = TutuCalendarSnapshot(snapshot).headers
    observations: list[CalendarPriceObservation] = []
    for index, (year, month, header_y, _) in enumerate(headers):
        next_y = (
            headers[index + 1][2]
            if index + 1 < len(headers)
            else float(snapshot.view.height)
        )
        observations.extend(
            _parse_month_section(
                snapshot,
                year=year,
                month=month,
                header_y=header_y,
                section_end_y=next_y,
                origin_city=origin_city,
                destination_city=destination_city,
                source=source,
                observed_at=observed_at,
            )
        )
    return tuple(sorted(observations, key=lambda obs: obs.travel_date))


class TutuCalendarSource:
    """Scan a Tutu one-way calendar for one directed market and date range."""

    name = "tutu"

    def __init__(
        self,
        session: AppSession,
        *,
        places: Mapping[str, TutuPlace] | None = None,
        clock: Callable[[], datetime] | None = None,
        seat: str = "unknown",
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._session = session
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._seat = seat
        self._sleep = sleep
        self._flow = TutuQuoteSource(session, places=places, clock=clock)
        self._places = dict(places or TUTU_PLACES)

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return timezone-aware datetime")
        return value

    def _place(self, code: str) -> TutuPlace:
        key = code.strip().upper()
        place = self._places.get(key)
        if place is None:
            from farm.apps.tutu import TutuUnsupportedQuery

            raise TutuUnsupportedQuery(f"Tutu place is not configured: {code!r}")
        return place

    def _scroll_months(
        self,
        direction: str,
        *,
        guard_snapshot: ScreenSnapshot,
    ) -> None:
        width = self._session.display_w
        height = self._session.display_h
        x = float(width // 2)
        # Controlled half-screen drag keeps month headers visible; fast/long
        # flings can skip a month header and make OCR lose the month.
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
        self._session.wait_settled(timeout_s=4.0, poll_s=0.15, stable_reads=3)

    @staticmethod
    def _month_keys(
        start_date: date, end_date: date
    ) -> list[tuple[int, int]]:
        keys: list[tuple[int, int]] = []
        year, month = start_date.year, start_date.month
        end_key = (end_date.year, end_date.month)
        while (year, month) <= end_key:
            keys.append((year, month))
            month += 1
            if month > 12:
                year += 1
                month = 1
        return keys

    def _nudge_month(
        self, snapshot: ScreenSnapshot, day: date
    ) -> None:
        visible = list(TutuCalendarSnapshot(snapshot).visible_months)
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
        self._scroll_months(direction, guard_snapshot=snapshot)

    @staticmethod
    def _requested_dates(start_date: date, end_date: date) -> list[date]:
        return [
            start_date + timedelta(days=offset)
            for offset in range((end_date - start_date).days + 1)
        ]

    @staticmethod
    def _merge(
        existing: dict[date, CalendarPriceObservation],
        incoming: CalendarPriceObservation,
    ) -> bool:
        current = existing.get(incoming.travel_date)
        if current is None:
            existing[incoming.travel_date] = incoming
            return True
        current_observed = current.status is ObservationStatus.OBSERVED
        incoming_observed = incoming.status is ObservationStatus.OBSERVED
        if current_observed and not incoming_observed:
            return False
        if incoming_observed and not current_observed:
            existing[incoming.travel_date] = incoming
            return True
        if current_observed and incoming_observed:
            if (
                current.price != incoming.price
                or incoming.confidence > current.confidence
            ):
                if current.price != incoming.price:
                    incoming = CalendarPriceObservation(
                        source=incoming.source,
                        origin_city=incoming.origin_city,
                        destination_city=incoming.destination_city,
                        travel_date=incoming.travel_date,
                        status=incoming.status,
                        observed_at=incoming.observed_at,
                        price=incoming.price,
                        confidence=incoming.confidence,
                        evidence_ref=incoming.evidence_ref,
                        notes=incoming.notes + ("multiple calendar prices observed",),
                    )
                existing[incoming.travel_date] = incoming
                return True
            return False
        return False

    def scan(
        self,
        origin: str,
        destination: str,
        start_date: date,
        end_date: date,
    ) -> ScanRun:
        if end_date < start_date:
            raise ValueError("end_date must not be before start_date")
        origin_code = origin.strip().upper()
        destination_code = destination.strip().upper()
        origin_place = self._place(origin_code)
        destination_place = self._place(destination_code)
        validate_tutu_scope(origin_place, destination_place)
        requested_dates = self._requested_dates(start_date, end_date)
        form_snapshot = self._flow._ensure_search_form()
        after_origin = self._flow._pick_place(
            "Откуда", origin_place, snapshot=form_snapshot
        )
        after_destination = self._flow._pick_place(
            "Куда", destination_place, snapshot=after_origin
        )
        self._session.tap_text(
            "Когда",
            exact=True,
            timeout_s=_WAIT_S,
            snapshot=after_destination,
        )
        self._session.wait_for(
            "Даты поездки", timeout_s=_WAIT_S, settle_first=True
        )

        collected: dict[date, CalendarPriceObservation] = {}
        for year, month in self._month_keys(start_date, end_date):
            month_start = date(year, month, 1)

            def observe_month(snapshot: ScreenSnapshot) -> CalendarContent | None:
                return TutuCalendarSnapshot(snapshot).month_viewport_content(
                    month_start
                )

            def nudge_month(snapshot: ScreenSnapshot) -> None:
                self._nudge_month(snapshot, month_start)

            result = center_calendar_viewport(
                self._session,
                observe_month,
                nudge_missing=nudge_month,
                tolerance_px=28.0,
                margin_px=10.0,
                max_attempts=16,
            )
            observed_at = self._now()
            parsed = parse_tutu_month(
                result.snapshot,
                year=year,
                month=month,
                origin_city=origin_code,
                destination_city=destination_code,
                source=self.name,
                observed_at=observed_at,
            )
            for observation in parsed:
                if start_date <= observation.travel_date <= end_date:
                    self._merge(collected, observation)
            if all(day in collected for day in requested_dates):
                break

        observations: list[CalendarPriceObservation] = []
        for day in requested_dates:
            stored = collected.get(day)
            if stored is None:
                stored = CalendarPriceObservation(
                    source=self.name,
                    origin_city=origin_code,
                    destination_city=destination_code,
                    travel_date=day,
                    status=ObservationStatus.FAILED,
                    observed_at=self._now(),
                    confidence=1.0,
                    notes=("date not seen in calendar scan",),
                )
            observations.append(stored)
        return ScanRun(
            source=self.name,
            origin_city=origin_code,
            destination_city=destination_code,
            date_start=start_date,
            date_end=end_date,
            seat=self._seat,
            retrieved_at=self._now(),
            observations=tuple(observations),
            notes=(
                "Tutu one-way calendar grid; lowest displayed from price in RUB; "
                "flight times/stops/baggage not shown in calendar",
            ),
        )
