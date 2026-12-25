"""Pegasus navigation flow: route picker and date picker only."""

from __future__ import annotations

import calendar as month_calendar
import re
import time
from datetime import date

from farm.apps.geometry import detection_center_y, relative_center
from farm.apps.pegasus_errors import PegasusAutomationError, PegasusNoFlightDate
from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.vision.recognition import Detection, TextTarget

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
_WEEKDAY_COLUMNS = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}
_PRICE_TEXT_RE = re.compile(r"^\d[\d\s.,]*$")


_HOMOGLYPHS = str.maketrans(
    {
        "а": "a",
        "е": "e",
        "о": "o",
        "р": "p",
        "с": "c",
        "т": "t",
        "у": "y",
        "х": "x",
    }
)


def _label_key(value: str) -> str:
    return value.strip().casefold().translate(_HOMOGLYPHS)


def _month_key(text: str) -> tuple[int, int] | None:
    match = _MONTH_HEADER_RE.fullmatch(text.strip())
    if match is None:
        return None
    month = _EN_MONTHS.get(match.group(1).casefold())
    if month is None:
        return None
    return (int(match.group(2)), month)


class PegasusFlow:
    """Route and date navigation; quote parsing stays in pegasus_results."""

    def __init__(self, session: AppSession) -> None:
        self._session = session

    def tap_top_exact(self, query: str) -> None:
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
            min(matches, key=detection_center_y), snapshot
        )

    _FROM_LABELS = ("from",)
    _TO_LABELS = ("to", "тo")

    @staticmethod
    def _label_detection(
        snapshot: ScreenSnapshot, labels: tuple[str, ...]
    ) -> Detection:
        wanted = {_label_key(label) for label in labels}
        matches = [
            det
            for det in snapshot.detections
            if det.text and _label_key(det.text) in wanted
        ]
        if not matches:
            raise PegasusAutomationError(
                f"Pegasus route label {labels!r} is not visible"
            )
        return min(matches, key=detection_center_y)

    @classmethod
    def _field_detection(
        cls, snapshot: ScreenSnapshot, labels: tuple[str, ...]
    ) -> Detection | None:
        label = cls._label_detection(snapshot, labels)
        label_y = detection_center_y(label)
        label_keys = {
            _label_key(label_name)
            for label_name in (*cls._FROM_LABELS, *cls._TO_LABELS)
        }
        all_labels = [
            detection_center_y(det)
            for det in snapshot.detections
            if det.text and _label_key(det.text) in label_keys
        ]
        next_label_y = min(
            (y for y in all_labels if y > label_y),
            default=label_y + 140.0,
        )
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and label_y
            < detection_center_y(det)
            < min(
                next_label_y - 4.0,
                label_y + 0.07 * snapshot.view.height,
            )
            and _label_key(det.text) not in label_keys
        ]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda det: (float(det.box[2]), -detection_center_y(det)),
        )

    def _field_tap_display(
        self, snapshot: ScreenSnapshot, labels: tuple[str, ...]
    ) -> tuple[float, float]:
        """Tap the middle of a route field row, independent of its text length."""
        label = self._label_detection(snapshot, labels)
        value = self._field_detection(snapshot, labels)
        fy = (
            detection_center_y(value)
            if value is not None
            else detection_center_y(label) + 0.035 * snapshot.view.height
        )
        area = snapshot.view.area or (
            0,
            0,
            snapshot.view.width - 1,
            snapshot.view.height - 1,
        )
        fx = (float(area[0]) + float(area[2])) / 2.0
        dx, dy = snapshot.view.full_to_display(
            fx, fy, self._session.display_w, self._session.display_h
        )
        return float(dx), float(dy)

    _EMPTY_FIELD_TEXT = frozenset({"", "make a selection"})

    @staticmethod
    def _field_value_key(
        snapshot: ScreenSnapshot, labels: tuple[str, ...]
    ) -> str:
        value = PegasusFlow._field_detection(snapshot, labels)
        if value is None or not value.text:
            return ""
        return value.text.strip().casefold()

    def _clear_field(self, labels: tuple[str, ...]) -> ScreenSnapshot:
        snapshot = self._session.snapshot()
        before = self._field_value_key(snapshot, labels)
        for _ in range(2):
            dx, dy = self._field_tap_display(snapshot, labels)
            self._session.tap_display(dx, dy, settle_s=0.5, guard=True)
            self._session.press_key("DEL", count=32, settle_s=0.3, guard=True)
            snapshot = self._session.snapshot()
            after = self._field_value_key(snapshot, labels)
            if (
                before in self._EMPTY_FIELD_TEXT
                or after in self._EMPTY_FIELD_TEXT
                or after != before
            ):
                return snapshot
        raise PegasusAutomationError(
            f"Pegasus route field was not cleared: {labels!r}"
        )

    def _clear_route_picker(self) -> None:
        """Empty destination first, then origin, before filling a new route.

        Changing origin while an old destination is still present makes the
        Pegasus route picker auto-search that old destination, leaving To
        disabled behind a "Searching flights..." spinner. Clearing To first
        keeps the picker inert so both fields can be selected deterministically.
        """
        self._clear_field(self._TO_LABELS)
        self._clear_field(self._FROM_LABELS)

    def _fill_place(
        self,
        *,
        labels: tuple[str, ...],
        search_text: str,
        display_text: str,
    ) -> ScreenSnapshot:
        snapshot = self._session.snapshot()
        dx, dy = self._field_tap_display(snapshot, labels)
        self._session.tap_display(dx, dy, settle_s=0.5, guard=True)
        self._session.press_key("DEL", count=32, settle_s=0.3, guard=True)
        self._session.type_text(search_text, settle_s=0.4)
        self._session.wait_for("Search Results", timeout_s=_WAIT_S)
        try:
            self._session.tap_target(
                TextTarget(
                    display_text,
                    mode="exact",
                    region=(0.0, 0.35, 1.0, 0.85),
                )
            )
        except ScreenTimeoutError:
            # Long airport labels are often OCR-truncated (for example
            # "Istanbul Sabiha Gok..."); fall back to a contained label in
            # the results region, never the search input above it.
            self._session.tap_target(
                TextTarget(
                    display_text,
                    mode="contains",
                    region=(0.0, 0.35, 1.0, 0.85),
                )
            )
        settle = getattr(self._session, "wait_settled", None)
        if callable(settle):
            try:
                settle(timeout_s=3.0, poll_s=0.15, stable_reads=3)
            except ScreenTimeoutError:
                pass
        return self._session.snapshot()

    def _wait_field_applied(
        self,
        labels: tuple[str, ...],
        display_text: str,
        *,
        timeout_s: float = 10.0,
    ) -> ScreenSnapshot:
        deadline = time.monotonic() + timeout_s
        last: ScreenSnapshot | None = None
        while time.monotonic() < deadline:
            last = self._session.snapshot()
            try:
                if self._field_matches(last, labels, display_text):
                    return last
            except PegasusAutomationError:
                if last.matching_text("SEARCH CHEAP FLIGHTS", mode="contains"):
                    return last
            time.sleep(0.3)
        raise PegasusAutomationError(
            f"Pegasus field was not applied: {display_text!r}"
        )

    @staticmethod
    def _field_matches(
        snapshot: ScreenSnapshot, labels: tuple[str, ...], display_text: str
    ) -> bool:
        value = PegasusFlow._field_detection(snapshot, labels)
        if value is None or not value.text:
            return False
        wanted = display_text.strip().casefold()
        found = value.text.strip().casefold()
        return wanted in found or found in wanted or found.startswith(wanted[:12])

    def select_route(
        self,
        *,
        origin_search: str,
        origin_display: str,
        destination_search: str,
        destination_display: str,
    ) -> None:
        snapshot = self._session.snapshot()
        if snapshot.matching_text("SEARCH CHEAP FLIGHTS", mode="contains") and (
            self._form_route_matches(
                snapshot, origin_display, destination_display
            )
        ):
            return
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
            dep_cy = detection_center_y(dep_date)
            low = dep_cy - 0.16 * snapshot.view.height
            high = dep_cy - 0.02 * snapshot.view.height
        else:
            low = 0.25 * snapshot.view.height
            high = 0.60 * snapshot.view.height
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and low <= detection_center_y(det) <= high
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
        self._clear_route_picker()
        self._fill_place(
            labels=self._FROM_LABELS,
            search_text=origin_search,
            display_text=origin_display,
        )
        origin_snapshot = self._wait_field_applied(
            self._FROM_LABELS, origin_display
        )
        if not self._field_matches(
            origin_snapshot, self._FROM_LABELS, origin_display
        ):
            raise PegasusAutomationError(
                f"Pegasus origin was not applied: {origin_display!r}"
            )
        self._fill_place(
            labels=self._TO_LABELS,
            search_text=destination_search,
            display_text=destination_display,
        )
        # Selecting the destination normally closes the route picker and
        # applies the route automatically. Do not tap X (that cancels the
        # pending selection); wait for the form, then verify both form fields.
        snapshot = self._session.wait_for(
            "SEARCH CHEAP FLIGHTS", timeout_s=_WAIT_S
        )
        if not self._form_route_matches(
            snapshot, origin_display, destination_display
        ):
            raise PegasusAutomationError(
                "Pegasus route picker closed without the requested route"
            )

    @staticmethod
    def _place_text_matches(text: str, display_text: str) -> bool:
        found = text.strip().casefold()
        wanted = display_text.strip().casefold()
        if not found or not wanted:
            return False
        return wanted in found or found in wanted or found.startswith(wanted[:8])

    def _form_route_matches(
        self,
        snapshot: ScreenSnapshot,
        origin_display: str,
        destination_display: str,
    ) -> bool:
        dep_date = next(
            (
                det
                for det in snapshot.detections
                if det.text and "departure date" in det.text.casefold()
            ),
            None,
        )
        if dep_date is None:
            return False
        dep_y = detection_center_y(dep_date)
        height = snapshot.view.height
        origin_ok = False
        destination_ok = False
        for det in snapshot.detections:
            if not det.text:
                continue
            cy = detection_center_y(det)
            if not (dep_y - 0.16 * height <= cy <= dep_y - 0.02 * height):
                continue
            rel_x, _ = relative_center(det, snapshot.view.area, snapshot.view)
            if rel_x < 0.55 and self._place_text_matches(
                det.text, origin_display
            ):
                origin_ok = True
            if rel_x >= 0.55 and self._place_text_matches(
                det.text, destination_display
            ):
                destination_ok = True
        return origin_ok and destination_ok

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

    @staticmethod
    def _calendar_headers(
        snapshot: ScreenSnapshot,
    ) -> list[tuple[int, int, float, Detection]]:
        headers: list[tuple[int, int, float, Detection]] = []
        for det in snapshot.detections:
            if not det.text:
                continue
            key = _month_key(det.text)
            if key is not None:
                headers.append((key[0], key[1], detection_center_y(det), det))
        headers.sort(key=lambda item: item[2])
        return headers

    @staticmethod
    def _crop_geometry(snapshot: ScreenSnapshot) -> tuple[float, float]:
        area = snapshot.view.area or (
            0,
            0,
            snapshot.view.width - 1,
            snapshot.view.height - 1,
        )
        return float(area[0]), float(area[2] - area[0] + 1)

    def _calendar_column_centers(
        self, snapshot: ScreenSnapshot, header_y: float, next_y: float
    ) -> list[float]:
        area_x0, crop_w = self._crop_geometry(snapshot)
        known: dict[int, float] = {}
        for det in snapshot.detections:
            if not det.text:
                continue
            column = _WEEKDAY_COLUMNS.get(det.text.strip().casefold())
            if column is None:
                continue
            cy = detection_center_y(det)
            if not (header_y < cy < next_y):
                continue
            cx = float(det.box[0]) + float(det.box[2]) / 2.0
            known.setdefault(column, cx)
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

    def _calendar_row_centers(
        self,
        snapshot: ScreenSnapshot,
        day: date,
        header_y: float,
        next_y: float,
        column_centers: list[float],
    ) -> dict[int, float]:
        _, crop_w = self._crop_geometry(snapshot)
        height = snapshot.view.height
        column_tolerance = 0.06 * crop_w
        row_tolerance = 0.02 * height
        weeks = month_calendar.Calendar(firstweekday=6).monthdayscalendar(
            day.year, day.month
        )
        text_detections = [
            det for det in snapshot.detections if det.text
        ]
        row_centers: dict[int, float] = {}
        for row_index, week in enumerate(weeks):
            points: list[tuple[float, int]] = []
            for column, value in enumerate(week):
                if value == 0:
                    continue
                expected_x = column_centers[column]
                for det in text_detections:
                    if det.text and det.text.strip() != str(value):
                        continue
                    cx = float(det.box[0]) + float(det.box[2]) / 2.0
                    cy = detection_center_y(det)
                    if (
                        abs(cx - expected_x) <= column_tolerance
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

    def _locate_calendar_day(
        self, snapshot: ScreenSnapshot, day: date
    ) -> Detection | None:
        target_key = (day.year, day.month)
        headers = self._calendar_headers(snapshot)
        target_header = next(
            (item for item in headers if (item[0], item[1]) == target_key),
            None,
        )
        if target_header is None:
            return None
        header_y = target_header[2]
        next_y = next(
            (item[2] for item in headers if item[2] > header_y),
            float("inf"),
        )
        column_centers = self._calendar_column_centers(
            snapshot, header_y, next_y
        )
        row_centers = self._calendar_row_centers(
            snapshot, day, header_y, next_y, column_centers
        )
        weeks = month_calendar.Calendar(firstweekday=6).monthdayscalendar(
            day.year, day.month
        )
        row_index = next(
            (
                index
                for index, week in enumerate(weeks)
                if day.day in week
            ),
            None,
        )
        if row_index is None or row_index not in row_centers:
            return None
        row_y = row_centers[row_index]
        expected_x = column_centers[(day.weekday() + 1) % 7]
        _, crop_w = self._crop_geometry(snapshot)
        height = snapshot.view.height
        column_tolerance = 0.06 * crop_w
        row_match_tolerance = 0.017 * height
        candidates = []
        for det in snapshot.detections:
            if not det.text or det.text.strip() != str(day.day):
                continue
            cx = float(det.box[0]) + float(det.box[2]) / 2.0
            cy = detection_center_y(det)
            if (
                abs(cx - expected_x) <= column_tolerance
                and abs(cy - row_y) <= row_match_tolerance
                and header_y < cy < next_y
                and cy < 0.84 * height
            ):
                candidates.append(det)
        if not candidates:
            return None
        return min(candidates, key=lambda det: abs(detection_center_y(det) - row_y))

    @staticmethod
    def _is_price_text(text: str) -> bool:
        return _PRICE_TEXT_RE.fullmatch(text.strip()) is not None

    def _find_calendar_price(
        self, snapshot: ScreenSnapshot, day_det: Detection
    ) -> Detection | None:
        _, crop_w = self._crop_geometry(snapshot)
        height = snapshot.view.height
        day_cx = float(day_det.box[0]) + float(day_det.box[2]) / 2.0
        day_cy = detection_center_y(day_det)
        x_tolerance = 0.06 * crop_w
        y_low = day_cy + 0.01 * height
        # Stay well above the next calendar week's day numbers (~65px below);
        # Pegasus price labels sit ~25-31px below their day number.
        y_high = day_cy + 0.042 * height
        for det in snapshot.detections:
            if not det.text or det is day_det or not self._is_price_text(det.text):
                continue
            cx = float(det.box[0]) + float(det.box[2]) / 2.0
            cy = detection_center_y(det)
            if abs(cx - day_cx) <= x_tolerance and y_low <= cy <= y_high:
                return det
        return None

    def _calendar_price_region(
        self, snapshot: ScreenSnapshot, day_det: Detection
    ) -> tuple[float, float, float, float]:
        _, crop_w = self._crop_geometry(snapshot)
        width = snapshot.view.width
        height = snapshot.view.height
        day_cx = float(day_det.box[0]) + float(day_det.box[2]) / 2.0
        day_cy = detection_center_y(day_det)
        x_tolerance = 0.06 * crop_w
        x0 = max(0.0, (day_cx - x_tolerance) / width)
        x1 = min(1.0, (day_cx + x_tolerance) / width)
        y0 = max(0.0, (day_cy + 0.008 * height) / height)
        y1 = min(1.0, (day_cy + 0.045 * height) / height)
        return (x0, y0, x1, y1)

    def _confirm_calendar_price(
        self, day: date, day_det: Detection
    ) -> bool:
        settle = getattr(self._session, "wait_settled", None)
        if callable(settle):
            try:
                settle(timeout_s=1.5, poll_s=0.15, stable_reads=2)
            except ScreenTimeoutError:
                pass
        fresh = self._session.snapshot()
        fresh_day = self._locate_calendar_day(fresh, day) or day_det
        if self._find_calendar_price(fresh, fresh_day) is not None:
            return True
        region = self._calendar_price_region(fresh, fresh_day)
        roi = self._session.snapshot(region=region)
        return self._find_calendar_price(roi, fresh_day) is not None

    def _pick_calendar_day(
        self, day: date
    ) -> tuple[ScreenSnapshot, Detection, bool]:
        target_key = (day.year, day.month)
        for _ in range(24):
            snapshot = self._session.snapshot()
            headers = self._calendar_headers(snapshot)
            target_header = next(
                (item for item in headers if (item[0], item[1]) == target_key),
                None,
            )
            if target_header is not None:
                header_y = target_header[2]
                day_det = self._locate_calendar_day(snapshot, day)
                if day_det is not None:
                    if self._find_calendar_price(snapshot, day_det) is not None:
                        return snapshot, day_det, True
                    if self._confirm_calendar_price(day, day_det):
                        latest = self._session.snapshot()
                        latest_det = (
                            self._locate_calendar_day(latest, day) or day_det
                        )
                        return latest, latest_det, True
                    return snapshot, day_det, False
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

    def select_date(self, day: date) -> None:
        self._session.tap_text(
            "Departure date",
            exact=True,
            timeout_s=_WAIT_S,
        )
        self._session.wait_for("Date Selection", timeout_s=_WAIT_S)
        snapshot, day_det, has_price = self._pick_calendar_day(day)
        if not has_price:
            self.tap_top_exact("X")
            self._session.wait_for("SEARCH CHEAP FLIGHTS", timeout_s=_WAIT_S)
            raise PegasusNoFlightDate(
                f"Pegasus calendar shows no price for {day.isoformat()}"
            )
        self._session.tap_detection(day_det, snapshot)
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
