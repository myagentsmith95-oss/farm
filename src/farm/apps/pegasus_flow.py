"""Pegasus navigation flow: route picker and date picker only."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import date

from farm.apps.calendar_viewport import center_calendar_viewport
from farm.apps.geometry import detection_center_y, relative_center
from farm.apps.pegasus_calendar import (
    CalendarDayAssessment,
    CalendarDayKind,
    PegasusCalendarSnapshot,
)
from farm.apps.pegasus_errors import PegasusAutomationError, PegasusNoFlightDate
from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.vision.recognition import Detection, TextTarget

_WAIT_S = 20.0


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
                if last.matching_text("SEARCH CHEAP", mode="contains"):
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
        if snapshot.matching_text("SEARCH CHEAP", mode="contains") and (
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
            "SEARCH CHEAP", timeout_s=_WAIT_S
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

    def _settle_calendar(self) -> None:
        settle = getattr(self._session, "wait_settled", None)
        if callable(settle):
            try:
                settle(timeout_s=2.0, poll_s=0.15, stable_reads=2)
            except ScreenTimeoutError:
                pass

    def _confirm_ambiguous_calendar_day(
        self, day: date, initial: CalendarDayAssessment
    ) -> tuple[ScreenSnapshot, CalendarDayAssessment]:
        self._settle_calendar()
        fresh = self._session.snapshot()
        fresh_calendar = PegasusCalendarSnapshot(fresh)
        fresh_assessment = fresh_calendar.assess_day(day)
        if fresh_assessment is not None and fresh_assessment.kind in (
            CalendarDayKind.FLIGHT,
            CalendarDayKind.NO_FLIGHT,
        ):
            return fresh, fresh_assessment
        day_det = (
            fresh_assessment.detection
            if fresh_assessment is not None
            else initial.detection
        )
        region = fresh_calendar.price_region(day_det)
        roi = self._session.snapshot(region=region)
        roi_price = PegasusCalendarSnapshot(roi).find_price(day_det)
        if roi_price is not None:
            latest = self._session.snapshot()
            latest_calendar = PegasusCalendarSnapshot(latest)
            latest_assessment = latest_calendar.assess_day(day) or initial
            return latest, replace(
                latest_assessment,
                price_detection=roi_price,
                kind=CalendarDayKind.FLIGHT,
            )
        raise PegasusAutomationError(
            f"Pegasus calendar day {day.isoformat()} is visually ambiguous"
        )

    def _nudge_calendar_to_month(
        self, snapshot: ScreenSnapshot, day: date
    ) -> None:
        calendar = PegasusCalendarSnapshot(snapshot)
        target_key = (day.year, day.month)
        visible_keys = list(calendar.visible_month_keys)
        if not visible_keys:
            self._scroll_calendar("up", distance="small")
            return
        target_index = target_key[0] * 12 + target_key[1]
        nearest = min(
            visible_keys,
            key=lambda key: abs(key[0] * 12 + key[1] - target_index),
        )
        nearest_index = nearest[0] * 12 + nearest[1]
        gap = abs(target_index - nearest_index)
        direction = "up" if target_key > nearest else "down"
        distance = "large" if gap >= 3 else "small"
        self._scroll_calendar(direction, distance=distance)

    def _center_calendar_month(self, day: date) -> ScreenSnapshot:
        result = center_calendar_viewport(
            self._session,
            lambda snapshot: PegasusCalendarSnapshot(
                snapshot
            ).month_viewport_content(day),
            nudge_missing=lambda snapshot: self._nudge_calendar_to_month(
                snapshot, day
            ),
            tolerance_px=42.0,
            margin_px=10.0,
            max_attempts=14,
        )
        currency = PegasusCalendarSnapshot(result.snapshot).currency_label
        if currency is not None and currency not in ("EUR", "€"):
            raise PegasusAutomationError(
                f"Pegasus calendar currency is {currency}; expected EUR"
            )
        return result.snapshot

    def classify_calendar_days(
        self, days: Sequence[date]
    ) -> dict[date, CalendarDayKind]:
        """Classify requested dates from one date-picker session per month.

        The picker is opened once and each month is centered once. Every
        requested day is assessed from that settled month snapshot; only
        visually ambiguous days trigger an extra confirmation snapshot. This
        keeps no-flight classification cheap and avoids reopening the picker
        for every calendar date.
        """
        requested = tuple(dict.fromkeys(days))
        if not requested:
            return {}
        self._session.tap_text(
            "Departure date",
            exact=True,
            timeout_s=_WAIT_S,
        )
        self._session.wait_for("Date Selection", timeout_s=_WAIT_S)
        self._settle_calendar()
        by_month: dict[tuple[int, int], list[date]] = {}
        for day in requested:
            by_month.setdefault((day.year, day.month), []).append(day)
        kinds: dict[date, CalendarDayKind] = {}
        try:
            for month_days in by_month.values():
                snapshot = self._center_calendar_month(month_days[0])
                calendar = PegasusCalendarSnapshot(snapshot)
                for day in month_days:
                    assessment = calendar.assess_day(day)
                    if assessment is None:
                        kinds[day] = CalendarDayKind.AMBIGUOUS
                        continue
                    if assessment.kind is CalendarDayKind.AMBIGUOUS:
                        _, assessment = self._confirm_ambiguous_calendar_day(
                            day, assessment
                        )
                    kinds[day] = assessment.kind
        except BaseException:
            try:
                self._close_date_picker()
            except Exception:  # noqa: BLE001 - preserve the original failure
                pass
            raise
        self._close_date_picker()
        return kinds

    def _close_date_picker(self) -> None:
        snapshot = self._session.snapshot()
        if snapshot.matching_text("Date Selection", mode="contains") is None:
            return
        self.tap_top_exact("X")
        self._session.wait_for("SEARCH CHEAP", timeout_s=_WAIT_S)

    def _pick_calendar_day(
        self, day: date
    ) -> tuple[ScreenSnapshot, CalendarDayAssessment]:
        snapshot = self._center_calendar_month(day)
        calendar = PegasusCalendarSnapshot(snapshot)
        assessment = calendar.assess_day(day)
        if assessment is None:
            raise PegasusAutomationError(
                f"date {day.isoformat()} is not visible after centering "
                "the Pegasus calendar month"
            )
        if assessment.kind is CalendarDayKind.AMBIGUOUS:
            return self._confirm_ambiguous_calendar_day(day, assessment)
        return snapshot, assessment

    def select_date(self, day: date) -> None:
        self._session.tap_text(
            "Departure date",
            exact=True,
            timeout_s=_WAIT_S,
        )
        self._session.wait_for("Date Selection", timeout_s=_WAIT_S)
        self._settle_calendar()
        snapshot, assessment = self._pick_calendar_day(day)
        if assessment.kind is CalendarDayKind.NO_FLIGHT:
            self.tap_top_exact("X")
            self._session.wait_for("SEARCH CHEAP", timeout_s=_WAIT_S)
            raise PegasusNoFlightDate(
                f"Pegasus calendar shows no flight (no price marker) "
                f"for {day.isoformat()}"
            )
        if assessment.kind is not CalendarDayKind.FLIGHT:
            raise PegasusAutomationError(
                f"Pegasus calendar day {day.isoformat()} is not a confirmed "
                "flight day"
            )
        date_target = TextTarget(
            rf"\b0?{day.day}\s*[.,]\s*{day.month:02d}\s*[.,]\s*{day.year}\b",
            mode="regex",
        )
        for tap_attempt in range(2):
            if tap_attempt > 0:
                self._settle_calendar()
                fresh = self._session.snapshot()
                fresh_calendar = PegasusCalendarSnapshot(fresh)
                fresh_assessment = fresh_calendar.assess_day(day)
                if (
                    fresh_assessment is not None
                    and fresh_assessment.kind is CalendarDayKind.FLIGHT
                ):
                    snapshot, assessment = fresh, fresh_assessment
                else:
                    snapshot, assessment = self._pick_calendar_day(day)
                if assessment.kind is not CalendarDayKind.FLIGHT:
                    raise PegasusAutomationError(
                        f"Pegasus calendar day {day.isoformat()} stopped "
                        "being a confirmed flight day"
                    )
            self._session.tap_detection(assessment.detection, snapshot)
            try:
                self._session.wait_for(date_target, timeout_s=_WAIT_S)
                break
            except ScreenTimeoutError:
                if tap_attempt == 1:
                    raise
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
                    "SEARCH CHEAP",
                    timeout_s=8.0 if attempt == 0 else _WAIT_S,
                )
            except ScreenTimeoutError:
                if attempt == 1:
                    raise
                continue
            break
        self._session.wait_for(date_target, timeout_s=_WAIT_S)
