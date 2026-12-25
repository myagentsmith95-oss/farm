"""Wizz Air navigation flow: route picker and date picker only."""

from __future__ import annotations

import re
from datetime import date

from farm.apps.geometry import detection_center_y
from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.apps.wizzair_errors import WizzAirAutomationError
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


def _month_key(text: str) -> tuple[int, int] | None:
    match = _MONTH_HEADER_RE.fullmatch(text.strip())
    if match is None:
        return None
    month = _EN_MONTHS.get(match.group(1).casefold())
    if month is None:
        return None
    return (int(match.group(2)), month)


class WizzFlow:
    """Route and date navigation; quote parsing stays in wizzair_results."""

    def __init__(self, session: AppSession) -> None:
        self._session = session

    def _ensure_form(self) -> ScreenSnapshot:
        snapshot = self._session.snapshot()
        if "Search flights" not in " ".join(snapshot.texts):
            raise WizzAirAutomationError(
                "Wizz Air search form is not visible; open Wizz Air on the Flights tab first"
            )
        return snapshot

    def _departure_field_detection(self, snapshot: ScreenSnapshot) -> Detection | None:
        height = snapshot.view.height
        header_y: float | None = None
        for det in snapshot.detections:
            if det.text and "departure" in det.text.casefold():
                header_y = detection_center_y(det)
                break
        candidates: list[Detection] = []
        for det in snapshot.detections:
            text = (det.text or "").strip()
            if not text:
                continue
            is_date = _DATE_FIELD_RE.search(text) is not None
            if not is_date and text.casefold() != "select date":
                continue
            cy = detection_center_y(det)
            if header_y is not None and not (header_y < cy < header_y + 120):
                continue
            if cy > 0.70 * height:
                continue
            candidates.append(det)
        if not candidates:
            return None
        return min(candidates, key=lambda det: float(det.box[0]))

    def pick_place(
        self, field_label: str, *, search_text: str, display_text: str
    ) -> None:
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
        self._session.type_text(search_text, settle_s=0.5)
        self._session.tap_text(
            display_text,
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
        limit_y = min(next_y, header_y + 0.40 * height, 0.86 * height)
        candidates = [
            det
            for det in snapshot.detections
            if det.text
            and det.text.strip() == str(day.day)
            and header_y < detection_center_y(det) < limit_y
        ]
        if not candidates:
            return None
        return min(candidates, key=detection_center_y)

    def _pick_calendar_day(self, day: date) -> None:
        target_key = (day.year, day.month)
        for _ in range(20):
            snapshot = self._session.snapshot()
            detections = [det for det in snapshot.detections if det.text]
            headers: list[tuple[int, int, float]] = []
            for det in detections:
                key = _month_key(det.text or "")
                if key is not None:
                    headers.append((key[0], key[1], detection_center_y(det)))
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
                    self._scroll_calendar("up")
        raise WizzAirAutomationError(
            f"date {day.isoformat()} is not visible in the Wizz Air date picker"
        )

    def select_date(self, day: date) -> None:
        snapshot = self._ensure_form()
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
            and detection_center_y(det) > 0.75 * height
        ]
        if bottom_one_way:
            self._session.tap_detection(
                min(bottom_one_way, key=detection_center_y), snapshot, settle_s=1.0
            )
            try:
                self._session.wait_for("Search flights", timeout_s=5.0)
                return
            except ScreenTimeoutError:
                try:
                    self._ensure_form()
                    return
                except WizzAirAutomationError:
                    pass
        self._session.tap_text("OK", exact=True, timeout_s=_WAIT_S)
        self._session.wait_for("Search flights", timeout_s=_WAIT_S)
