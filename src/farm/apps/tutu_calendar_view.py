"""Tutu calendar geometry and viewport-content adapter.

Tutu uses Russian month headers and a Monday-first month grid. This module is
free of Tutu screen-flow imports so both tutu.py and tutu_calendar.py can use
it for generic calendar viewport centering and month measurement.
"""

from __future__ import annotations

import calendar as month_calendar
import re
from datetime import date

from farm.apps.calendar_viewport import CalendarContent, CalendarViewport
from farm.apps.session import ScreenSnapshot
from farm.vision.recognition import Detection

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
MONTH_BY_NAME = {
    name.casefold(): number for number, name in RUSSIAN_MONTHS.items()
}
_YEAR_RE = re.compile(r"\b(20\d{2})\b")
_DAY_TOKEN_RE = re.compile(r"^[^\d]{0,2}(\d{1,2})[^\d]{0,2}$")
_WEEKDAY_COLUMNS: dict[str, int] = {
    "пн": 0,
    "вт": 1,
    "ср": 2,
    "чт": 3,
    "пт": 4,
    "сб": 5,
    "вс": 6,
}
_TOP_CHROME_RE = re.compile(
    r"^(?:даты поездки|очистить|когда|обратно)$", re.IGNORECASE
)
_BOTTOM_CHROME_RE = re.compile(
    r"^(?:выбрать|только туда|туда-обратно|готово|применить)$",
    re.IGNORECASE,
)
_DEFAULT_ROW_PITCH_FRACTION = 0.0685
_DEFAULT_FIRST_ROW_OFFSET_FRACTION = 0.045
_PRICE_BOTTOM_FRACTION = 0.032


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


def month_header_key(text: str) -> tuple[int, int] | None:
    lowered = text.strip().casefold()
    year_match = _YEAR_RE.search(lowered)
    if year_match is None:
        return None
    for name, month in MONTH_BY_NAME.items():
        if name in lowered:
            return (int(year_match.group(1)), month)
    return None


def day_token_number(text: str) -> int | None:
    match = _DAY_TOKEN_RE.fullmatch(text.strip())
    if match is None:
        return None
    return int(match.group(1))


def _weekday_column(text: str) -> int | None:
    key = text.strip().casefold().replace(".", "")
    return _WEEKDAY_COLUMNS.get(key)


def _safe_viewport(snapshot: ScreenSnapshot) -> CalendarViewport:
    height = snapshot.view.height
    top_bottoms: list[float] = []
    bottom_tops: list[float] = []
    for det in snapshot.detections:
        if not det.text:
            continue
        text = det.text.strip()
        if _BOTTOM_CHROME_RE.match(text):
            bottom_tops.append(float(det.box[1]))
        elif _TOP_CHROME_RE.match(text):
            top_bottoms.append(float(det.box[1]) + float(det.box[3]))
    safe_top = max(top_bottoms) + 4.0 if top_bottoms else 0.23 * height
    safe_bottom = min(bottom_tops) - 4.0 if bottom_tops else 0.88 * height
    if safe_bottom <= safe_top + 40.0:
        safe_top = 0.23 * height
        safe_bottom = 0.88 * height
    return CalendarViewport(safe_top=safe_top, safe_bottom=safe_bottom)


class TutuCalendarSnapshot:
    """Parsed Tutu date-picker snapshot with month/viewport geometry."""

    def __init__(self, snapshot: ScreenSnapshot) -> None:
        self.snapshot = snapshot
        headers: list[tuple[int, int, float, Detection]] = []
        for det in snapshot.detections:
            if not det.text:
                continue
            key = month_header_key(det.text)
            if key is not None:
                headers.append((key[0], key[1], _center_y(det), det))
        headers.sort(key=lambda item: item[2])
        self._headers = tuple(headers)

    @property
    def headers(self) -> tuple[tuple[int, int, float, Detection], ...]:
        return self._headers

    @property
    def visible_months(self) -> tuple[tuple[int, int], ...]:
        return tuple((year, month) for year, month, _, _ in self._headers)

    def _month_entry(
        self, day: date
    ) -> tuple[int, int, float, Detection] | None:
        target = (day.year, day.month)
        return next(
            (
                item
                for item in self._headers
                if (item[0], item[1]) == target
            ),
            None,
        )

    def month_bounds(self, day: date) -> tuple[float, float] | None:
        entry = self._month_entry(day)
        if entry is None:
            return None
        header_y = entry[2]
        next_y = next(
            (item[2] for item in self._headers if item[2] > header_y),
            float(self.snapshot.view.height),
        )
        return header_y, next_y

    def _column_centers(
        self, day: date, header_y: float, next_y: float
    ) -> list[float]:
        area_x0, crop_w = _crop_geometry(self.snapshot)
        known: dict[int, float] = {}
        for det in self.snapshot.detections:
            if not det.text:
                continue
            column = _weekday_column(det.text)
            if column is None:
                continue
            cy = _center_y(det)
            if not (header_y < cy < next_y):
                continue
            known.setdefault(column, _center_x(det))
        if len(known) >= 2:
            indices = list(known)
            xs = [known[index] for index in indices]
            mean_i = sum(indices) / len(indices)
            mean_x = sum(xs) / len(xs)
            denom = sum((index - mean_i) ** 2 for index in indices)
            slope = (
                sum(
                    (index - mean_i) * (x - mean_x)
                    for index, x in zip(indices, xs, strict=True)
                )
                / denom
                if denom
                else 0.1336 * crop_w
            )
            if slope <= 0:
                slope = 0.1336 * crop_w
            origin = mean_x - slope * mean_i
            return [origin + slope * index for index in range(7)]
        if len(known) == 1:
            index, x = next(iter(known.items()))
            slope = 0.1336 * crop_w
            origin = x - slope * index
            return [origin + slope * index for index in range(7)]
        origin = area_x0 + 0.091 * crop_w
        slope = 0.1336 * crop_w
        return [origin + slope * index for index in range(7)]

    def _row_centers(
        self, day: date, header_y: float, next_y: float
    ) -> dict[int, float]:
        weeks = month_calendar.Calendar(firstweekday=0).monthdayscalendar(
            day.year, day.month
        )
        day_to_row = {
            value: row_index
            for row_index, week in enumerate(weeks)
            for value in week
            if value != 0
        }
        last_day = month_calendar.monthrange(day.year, day.month)[1]
        found: dict[int, list[float]] = {}
        for det in self.snapshot.detections:
            if not det.text:
                continue
            value = day_token_number(det.text)
            if value is None or not (1 <= value <= last_day):
                continue
            cy = _center_y(det)
            if not (header_y < cy < next_y):
                continue
            row_index = day_to_row.get(value)
            if row_index is None:
                continue
            found.setdefault(row_index, []).append(cy)
        height = self.snapshot.view.height
        row_count = len(weeks)
        observed = {
            row: sum(values) / len(values)
            for row, values in found.items()
            if values
        }
        if len(observed) >= 2:
            indices = sorted(observed)
            mean_i = sum(indices) / len(indices)
            mean_y = sum(observed[i] for i in indices) / len(indices)
            denom = sum((index - mean_i) ** 2 for index in indices)
            pitch = (
                sum(
                    (index - mean_i) * (observed[index] - mean_y)
                    for index in indices
                )
                / denom
                if denom
                else _DEFAULT_ROW_PITCH_FRACTION * height
            )
            if not (
                0.035 * height <= pitch <= 0.10 * height
            ):
                pitch = _DEFAULT_ROW_PITCH_FRACTION * height
            origin = mean_y - pitch * mean_i
        elif len(observed) == 1:
            row, row_y = next(iter(observed.items()))
            pitch = _DEFAULT_ROW_PITCH_FRACTION * height
            origin = row_y - pitch * row
        else:
            pitch = _DEFAULT_ROW_PITCH_FRACTION * height
            origin = header_y + _DEFAULT_FIRST_ROW_OFFSET_FRACTION * height
        return {
            row: origin + pitch * row for row in range(row_count)
        }

    def month_viewport_content(self, day: date) -> CalendarContent | None:
        entry = self._month_entry(day)
        if entry is None:
            return None
        bounds = self.month_bounds(day)
        if bounds is None:
            return None
        header_y, next_y = bounds
        header_det = entry[3]
        header_top = float(header_det.box[1])
        row_centers = self._row_centers(day, header_y, next_y)
        if not row_centers:
            return None
        last_row_center = row_centers[max(row_centers)]
        content_bottom = (
            last_row_center
            + _PRICE_BOTTOM_FRACTION * self.snapshot.view.height
        )
        if content_bottom <= header_top:
            content_bottom = header_top + 0.25 * self.snapshot.view.height
        return CalendarContent(
            viewport=_safe_viewport(self.snapshot),
            content_top=header_top,
            content_bottom=content_bottom,
        )

    def locate_day(self, day: date) -> Detection | None:
        bounds = self.month_bounds(day)
        if bounds is None:
            return None
        header_y, next_y = bounds
        _, crop_w = _crop_geometry(self.snapshot)
        height = self.snapshot.view.height
        row_centers = self._row_centers(day, header_y, next_y)
        column_centers = self._column_centers(day, header_y, next_y)
        weeks = month_calendar.Calendar(firstweekday=0).monthdayscalendar(
            day.year, day.month
        )
        row_index = next(
            (index for index, week in enumerate(weeks) if day.day in week),
            None,
        )
        if row_index is None or row_index not in row_centers:
            return None
        expected_row_y = row_centers[row_index]
        expected_x = column_centers[day.weekday()]
        column_tolerance = 0.06 * crop_w
        candidates = []
        for det in self.snapshot.detections:
            if not det.text:
                continue
            if day_token_number(det.text) != day.day:
                continue
            cy = _center_y(det)
            cx = _center_x(det)
            if (
                header_y < cy < next_y
                and abs(cx - expected_x) <= column_tolerance
                and abs(cy - expected_row_y) <= 0.025 * height
                and cy < 0.94 * height
            ):
                candidates.append(det)
        if not candidates:
            return None
        return min(
            candidates,
            key=lambda det: (
                abs(_center_y(det) - expected_row_y)
                + abs(_center_x(det) - expected_x)
            ),
        )
