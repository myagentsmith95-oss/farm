"""Pegasus navigation flow: route picker and date picker only."""

from __future__ import annotations

import re
from datetime import date

from farm.apps.geometry import detection_center_y
from farm.apps.pegasus_errors import PegasusAutomationError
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

    def _route_field_detection(
        self, snapshot: ScreenSnapshot, y0: float, y1: float
    ) -> Detection:
        height = snapshot.view.height
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and y0 * height
            <= detection_center_y(det)
            <= y1 * height
            and det.text.strip().casefold() not in ("from", "to")
        ]
        if not candidates:
            raise PegasusAutomationError("route field is not visible")
        return max(candidates, key=lambda det: det.box[2])

    def _fill_place(
        self, search_text: str, display_text: str, *, y0: float, y1: float
    ) -> None:
        snapshot = self._session.snapshot()
        detection = self._route_field_detection(snapshot, y0, y1)
        box = detection.box
        # Tap the right edge of the field text so backspace clears the whole
        # prefilled value, then type the fresh Latin transliteration.
        fx = float(box[0]) + float(box[2]) - 2.0
        fy = detection_center_y(detection)
        dx, dy = snapshot.view.full_to_display(
            fx, fy, self._session.display_w, self._session.display_h
        )
        self._session.tap_display(float(dx), float(dy), settle_s=0.3, guard=True)
        self._session.press_key("DEL", count=32, settle_s=0.3, guard=True)
        self._session.type_text(search_text, settle_s=0.3)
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

    def select_route(
        self,
        *,
        origin_search: str,
        origin_display: str,
        destination_search: str,
        destination_display: str,
    ) -> None:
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
        self._fill_place(origin_search, origin_display, y0=0.12, y1=0.20)
        self._session.wait_for("Select Route", timeout_s=_WAIT_S)
        self._fill_place(
            destination_search, destination_display, y0=0.22, y1=0.28
        )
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
        for _ in range(24):
            snapshot = self._session.snapshot()
            headers: list[tuple[int, int, float, Detection]] = []
            for det in snapshot.detections:
                if not det.text:
                    continue
                key = _month_key(det.text)
                if key is not None:
                    headers.append((key[0], key[1], detection_center_y(det), det))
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
                        and header_y < detection_center_y(det) < next_y
                        and detection_center_y(det) < 0.84 * snapshot.view.height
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

    def select_date(self, day: date) -> None:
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
