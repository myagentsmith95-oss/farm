"""Pegasus calendar grid and visual flight-day classification.

The Pegasus date picker marks flight days in two independent ways:

* the day number is rendered bold, and
* a price token appears directly below the day number.

This module owns the screen-geometry model (month headers, weekday columns,
week rows, day cells) and the pixel-level boldness/price-ink measurements.
Navigation and tapping stay in pegasus_flow.py.
"""

from __future__ import annotations

import calendar as month_calendar
import math
import re
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

import numpy as np

from farm.apps.calendar_viewport import CalendarContent, CalendarViewport
from farm.apps.geometry import detection_center_y
from farm.apps.session import ScreenSnapshot
from farm.vision.recognition import Detection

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
_WEEKDAY_COLUMNS = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}
_PRICE_TEXT_RE = re.compile(
    r"^(?:[€₺]\s*)?\d[\d\s.,]*(?:\s*(?:€|₺|eur|try|tl))?$",
    re.IGNORECASE,
)
_DAY_TOKEN_RE = re.compile(r"^[^\d]{0,2}(\d{1,2})[^\d]{0,2}$")
_BOLD_RATIO_HIGH = 0.22
_BOLD_RATIO_LOW = 0.15
_PRICE_INK_THRESHOLD = 45.0
_PRICE_INK_MIN_RATIO = 0.02
_TOP_CHROME_RE = re.compile(
    r"^(?:date selection|return|one-way|departure date|select|de[pр]\s*-)",
    re.IGNORECASE,
)
_PRICE_CARD_RE = re.compile(
    r"^(?:[€₺]\s*)?\d[\d\s.,]*\s*(?:eur|try|tl|€|₺)$",
    re.IGNORECASE,
)
_CURRENCY_LABEL_RE = re.compile(
    r"listed with prices\s*([a-z]{2,3}|[€₺])", re.IGNORECASE
)
_BOTTOM_CHROME_RE = re.compile(
    r"(?:listed with prices|change currency|confirm date)",
    re.IGNORECASE,
)


class CalendarDayKind(StrEnum):
    FLIGHT = "flight"
    NO_FLIGHT = "no_flight"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class DayVisualSignals:
    selected: bool
    bold: bool | None
    boldness_ratio: float | None
    price_ink: bool | None
    price_ink_pixels: int | None


@dataclass(frozen=True)
class CalendarDayAssessment:
    day: date
    detection: Detection
    price_detection: Detection | None
    signals: DayVisualSignals
    kind: CalendarDayKind


def month_key(text: str) -> tuple[int, int] | None:
    match = _MONTH_HEADER_RE.fullmatch(text.strip())
    if match is None:
        return None
    month = _EN_MONTHS.get(match.group(1).casefold())
    if month is None:
        return None
    return (int(match.group(2)), month)


def _center_x(det: Detection) -> float:
    return float(det.box[0]) + float(det.box[2]) / 2.0


def _crop_geometry(snapshot: ScreenSnapshot) -> tuple[float, float]:
    area = snapshot.view.area or (
        0,
        0,
        snapshot.view.width - 1,
        snapshot.view.height - 1,
    )
    return float(area[0]), float(area[2] - area[0] + 1)


def _frame_has_view_pixels(snapshot: ScreenSnapshot) -> bool:
    gray = snapshot.frame.gray
    return gray.ndim == 2 and gray.shape == (
        snapshot.view.height,
        snapshot.view.width,
    )


def _is_price_text(text: str) -> bool:
    return _PRICE_TEXT_RE.fullmatch(text.strip()) is not None


def _calendar_day_number(text: str) -> int | None:
    """Extract 1-31 day number, tolerating selection-ring OCR like '(13'."""
    match = _DAY_TOKEN_RE.fullmatch(text.strip())
    if match is None:
        return None
    return int(match.group(1))


def _clip(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


class PegasusCalendarSnapshot:
    """Parsed Pegasus Date Selection screen for one target month."""

    def __init__(self, snapshot: ScreenSnapshot) -> None:
        self.snapshot = snapshot
        headers: list[tuple[int, int, float, Detection]] = []
        for det in snapshot.detections:
            if not det.text:
                continue
            key = month_key(det.text)
            if key is not None:
                headers.append((key[0], key[1], detection_center_y(det), det))
        headers.sort(key=lambda item: item[2])
        self._headers = tuple(headers)

    @property
    def visible_month_keys(self) -> tuple[tuple[int, int], ...]:
        return tuple((year, month) for year, month, _, _ in self._headers)

    @property
    def currency_label(self) -> str | None:
        """Currency shown in the calendar legend, e.g. EUR/TL, if visible."""
        for det in self.snapshot.detections:
            if not det.text:
                continue
            match = _CURRENCY_LABEL_RE.search(det.text)
            if match is not None:
                return match.group(1).upper()
        return None

    def month_bounds(self, day: date) -> tuple[float, float] | None:
        target_key = (day.year, day.month)
        target = next(
            (
                item
                for item in self._headers
                if (item[0], item[1]) == target_key
            ),
            None,
        )
        if target is None:
            return None
        header_y = target[2]
        next_y = next(
            (item[2] for item in self._headers if item[2] > header_y),
            float("inf"),
        )
        return header_y, next_y

    def _safe_viewport(self) -> CalendarViewport:
        height = self.snapshot.view.height
        top_bottoms: list[float] = []
        bottom_tops: list[float] = []
        for det in self.snapshot.detections:
            if not det.text:
                continue
            text = det.text.strip()
            if _BOTTOM_CHROME_RE.search(text):
                bottom_tops.append(float(det.box[1]))
            elif _TOP_CHROME_RE.match(text) or _PRICE_CARD_RE.fullmatch(text):
                top_bottoms.append(float(det.box[1]) + float(det.box[3]))
        safe_top = max(top_bottoms) + 4.0 if top_bottoms else 0.24 * height
        safe_bottom = min(bottom_tops) - 4.0 if bottom_tops else 0.82 * height
        if safe_bottom <= safe_top + 40.0:
            safe_top = 0.24 * height
            safe_bottom = 0.82 * height
        return CalendarViewport(safe_top=safe_top, safe_bottom=safe_bottom)

    def month_viewport_content(self, day: date) -> CalendarContent | None:
        """Estimate full target-month block bounds, even when part is off-screen."""
        bounds = self.month_bounds(day)
        if bounds is None:
            return None
        target_key = (day.year, day.month)
        target_item = next(
            (
                item
                for item in self._headers
                if (item[0], item[1]) == target_key
            ),
            None,
        )
        if target_item is None:
            return None
        header_det = target_item[3]
        header_center = target_item[2]
        header_top = float(header_det.box[1])
        header_y, next_y = bounds
        column_centers = self._column_centers(header_y, next_y)
        row_centers = self._row_centers(
            day, header_y, next_y, column_centers
        )
        weeks = month_calendar.Calendar(firstweekday=6).monthdayscalendar(
            day.year, day.month
        )
        row_count = len(weeks)
        height = self.snapshot.view.height
        if len(row_centers) >= 2:
            indices = sorted(row_centers)
            mean_i = sum(indices) / len(indices)
            mean_y = sum(row_centers[index] for index in indices) / len(indices)
            denom = sum((index - mean_i) ** 2 for index in indices)
            pitch = (
                sum(
                    (index - mean_i) * (row_centers[index] - mean_y)
                    for index in indices
                )
                / denom
                if denom
                else 0.06 * height
            )
            if not (0.035 * height <= pitch <= 0.09 * height):
                pitch = 0.06 * height
            origin = mean_y - pitch * mean_i
        elif len(row_centers) == 1:
            index, row_y = next(iter(row_centers.items()))
            pitch = 0.06 * height
            origin = row_y - pitch * index
        else:
            pitch = 0.06 * height
            origin = header_center + 0.08 * height
        last_row_center = origin + pitch * (row_count - 1)
        content_bottom = last_row_center + 0.045 * height
        if content_bottom <= header_top:
            content_bottom = header_top + row_count * pitch
        return CalendarContent(
            viewport=self._safe_viewport(),
            content_top=header_top,
            content_bottom=content_bottom,
        )

    def _column_centers(self, header_y: float, next_y: float) -> list[float]:
        area_x0, crop_w = _crop_geometry(self.snapshot)
        known: dict[int, float] = {}
        for det in self.snapshot.detections:
            if not det.text:
                continue
            column = _WEEKDAY_COLUMNS.get(det.text.strip().casefold())
            if column is None:
                continue
            cy = detection_center_y(det)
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
                else 0.0
            )
            if slope <= 0:
                slope = 0.132 * crop_w
            origin = mean_x - slope * mean_i
            return [origin + slope * index for index in range(7)]
        if len(known) == 1:
            index, x = next(iter(known.items()))
            slope = 0.132 * crop_w
            origin = x - slope * index
            return [origin + slope * index for index in range(7)]
        origin = area_x0 + 0.105 * crop_w
        slope = 0.132 * crop_w
        return [origin + slope * index for index in range(7)]

    def _row_centers(
        self,
        day: date,
        header_y: float,
        next_y: float,
        column_centers: list[float],
    ) -> dict[int, float]:
        _, crop_w = _crop_geometry(self.snapshot)
        height = self.snapshot.view.height
        column_tolerance = 0.06 * crop_w
        row_tolerance = 0.02 * height
        weeks = month_calendar.Calendar(firstweekday=6).monthdayscalendar(
            day.year, day.month
        )
        text_detections = [
            det for det in self.snapshot.detections if det.text
        ]
        row_centers: dict[int, float] = {}
        for row_index, week in enumerate(weeks):
            points: list[tuple[float, int]] = []
            for column, value in enumerate(week):
                if value == 0:
                    continue
                expected_x = column_centers[column]
                for det in text_detections:
                    if not det.text or _calendar_day_number(det.text) != value:
                        continue
                    cy = detection_center_y(det)
                    if (
                        abs(_center_x(det) - expected_x) <= column_tolerance
                        and header_y + 0.005 * height < cy < next_y
                    ):
                        points.append((cy, value))
            if not points:
                continue
            points.sort(key=lambda item: item[0])
            clusters: list[list[tuple[float, int]]] = []
            for point in points:
                if not clusters or (
                    point[0] - clusters[-1][-1][0] > row_tolerance
                ):
                    clusters.append([point])
                else:
                    clusters[-1].append(point)
            best = max(
                clusters,
                key=lambda cluster: (
                    len({value for _, value in cluster}),
                    len(cluster),
                ),
            )
            ys = sorted(y for y, _ in best)
            row_centers[row_index] = ys[len(ys) // 2]
        return row_centers

    def locate_day(self, day: date) -> Detection | None:
        bounds = self.month_bounds(day)
        if bounds is None:
            return None
        header_y, next_y = bounds
        column_centers = self._column_centers(header_y, next_y)
        row_centers = self._row_centers(
            day, header_y, next_y, column_centers
        )
        weeks = month_calendar.Calendar(firstweekday=6).monthdayscalendar(
            day.year, day.month
        )
        row_index = next(
            (index for index, week in enumerate(weeks) if day.day in week),
            None,
        )
        if row_index is None or row_index not in row_centers:
            return None
        row_y = row_centers[row_index]
        expected_x = column_centers[(day.weekday() + 1) % 7]
        _, crop_w = _crop_geometry(self.snapshot)
        height = self.snapshot.view.height
        column_tolerance = 0.06 * crop_w
        row_match_tolerance = 0.017 * height
        candidates = []
        for det in self.snapshot.detections:
            if not det.text or _calendar_day_number(det.text) != day.day:
                continue
            cy = detection_center_y(det)
            if (
                abs(_center_x(det) - expected_x) <= column_tolerance
                and abs(cy - row_y) <= row_match_tolerance
                and header_y < cy < next_y
                and cy < 0.84 * height
            ):
                candidates.append(det)
        if not candidates:
            return None
        return min(
            candidates, key=lambda det: abs(detection_center_y(det) - row_y)
        )

    def find_price(self, day_det: Detection) -> Detection | None:
        _, crop_w = _crop_geometry(self.snapshot)
        height = self.snapshot.view.height
        day_cx = _center_x(day_det)
        day_cy = detection_center_y(day_det)
        x_tolerance = 0.06 * crop_w
        y_low = day_cy + 0.01 * height
        # Stay well above the next calendar week's day numbers (~65px below);
        # Pegasus price labels sit ~25-31px below their day number.
        y_high = day_cy + 0.042 * height
        for det in self.snapshot.detections:
            if (
                not det.text
                or det is day_det
                or not _is_price_text(det.text)
            ):
                continue
            cy = detection_center_y(det)
            if (
                abs(_center_x(det) - day_cx) <= x_tolerance
                and y_low <= cy <= y_high
            ):
                return det
        return None

    def price_region(
        self, day_det: Detection
    ) -> tuple[float, float, float, float]:
        _, crop_w = _crop_geometry(self.snapshot)
        width = self.snapshot.view.width
        height = self.snapshot.view.height
        day_cx = _center_x(day_det)
        day_cy = detection_center_y(day_det)
        x_tolerance = 0.06 * crop_w
        x0 = max(0.0, (day_cx - x_tolerance) / width)
        x1 = min(1.0, (day_cx + x_tolerance) / width)
        y0 = max(0.0, (day_cy + 0.008 * height) / height)
        y1 = min(1.0, (day_cy + 0.045 * height) / height)
        return (x0, y0, x1, y1)

    def _price_pixel_bounds(
        self, day_det: Detection
    ) -> tuple[int, int, int, int] | None:
        if not _frame_has_view_pixels(self.snapshot):
            return None
        _, crop_w = _crop_geometry(self.snapshot)
        height = self.snapshot.view.height
        image_h, image_w = self.snapshot.frame.bgr.shape[:2]
        day_cx = _center_x(day_det)
        day_cy = detection_center_y(day_det)
        x_tolerance = 0.06 * crop_w
        x0 = _clip(math.floor(day_cx - x_tolerance), 0, image_w)
        x1 = _clip(math.ceil(day_cx + x_tolerance), 0, image_w)
        y0 = _clip(math.floor(day_cy + 0.008 * height), 0, image_h)
        y1 = _clip(math.ceil(day_cy + 0.045 * height), 0, image_h)
        if x1 <= x0 or y1 <= y0:
            return None
        return x0, y0, x1, y1

    def _measure_boldness(
        self, day_det: Detection
    ) -> tuple[bool, bool | None, float | None]:
        if not _frame_has_view_pixels(self.snapshot):
            return False, None, None
        image_h, image_w = self.snapshot.frame.bgr.shape[:2]
        x, y, w, h = day_det.box
        x0 = _clip(math.floor(x - 4), 0, image_w)
        x1 = _clip(math.ceil(x + w + 4), 0, image_w)
        y0 = _clip(math.floor(y - 3), 0, image_h)
        y1 = _clip(math.ceil(y + h + 3), 0, image_h)
        if x1 <= x0 or y1 <= y0:
            return False, None, None
        crop_bgr = self.snapshot.frame.bgr[y0:y1, x0:x1]
        bg_bgr = np.median(crop_bgr.reshape(-1, 3), axis=0)
        chroma = float(bg_bgr.max() - bg_bgr.min())
        selected = (
            chroma >= 60.0
            and float(bg_bgr[2]) >= 180.0
            and float(bg_bgr[1]) >= 120.0
            and float(bg_bgr[0]) <= 160.0
        )
        if selected:
            return True, None, None
        gray = self.snapshot.frame.gray[y0:y1, x0:x1]
        background = float(np.percentile(gray, 90))
        if background < 100.0:
            return False, None, None
        ink = gray < background - 35.0
        ink_count = int(np.count_nonzero(ink))
        if ink_count < 8:
            return False, None, None
        very_dark_count = int(
            np.count_nonzero(gray < background * 0.38)
        )
        ratio = very_dark_count / ink_count
        if ratio >= _BOLD_RATIO_HIGH:
            bold: bool | None = True
        elif ratio <= _BOLD_RATIO_LOW:
            bold = False
        else:
            bold = None
        return False, bold, ratio

    def _measure_price_ink(
        self, day_det: Detection
    ) -> tuple[bool | None, int | None]:
        bounds = self._price_pixel_bounds(day_det)
        if bounds is None:
            return None, None
        x0, y0, x1, y1 = bounds
        crop = self.snapshot.frame.bgr[y0:y1, x0:x1]
        if crop.size == 0:
            return None, None
        background = np.median(crop.reshape(-1, 3), axis=0)
        diff = np.linalg.norm(
            crop.astype(np.float32)
            - background.astype(np.float32),
            axis=2,
        )
        ink_pixels = int(np.count_nonzero(diff > _PRICE_INK_THRESHOLD))
        area = float(crop.shape[0] * crop.shape[1])
        ratio = ink_pixels / area if area else 0.0
        return ratio >= _PRICE_INK_MIN_RATIO, ink_pixels

    @staticmethod
    def _classify(
        price_detection: Detection | None,
        signals: DayVisualSignals,
    ) -> CalendarDayKind:
        if price_detection is not None or signals.price_ink is True:
            return CalendarDayKind.FLIGHT
        if signals.selected or signals.bold is False:
            return CalendarDayKind.NO_FLIGHT
        return CalendarDayKind.AMBIGUOUS

    def assess_day(self, day: date) -> CalendarDayAssessment | None:
        day_det = self.locate_day(day)
        if day_det is None:
            return None
        price_detection = self.find_price(day_det)
        selected, bold, boldness_ratio = self._measure_boldness(day_det)
        price_ink, price_ink_pixels = self._measure_price_ink(day_det)
        signals = DayVisualSignals(
            selected=selected,
            bold=bold,
            boldness_ratio=boldness_ratio,
            price_ink=price_ink,
            price_ink_pixels=price_ink_pixels,
        )
        return CalendarDayAssessment(
            day=day,
            detection=day_det,
            price_detection=price_detection,
            signals=signals,
            kind=self._classify(price_detection, signals),
        )
