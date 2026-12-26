"""Generic calendar viewport centering geometry and loop tests."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from farm.apps.calendar_viewport import (
    CalendarContent,
    CalendarViewport,
    center_calendar_viewport,
    plan_calendar_centering,
    scroll_calendar_content,
)
from farm.apps.session import ScreenSnapshot
from farm.vision.frames import FrameView
from farm.vision.recognition import FrameImage


def _content(
    *,
    safe_top=200.0,
    safe_bottom=800.0,
    content_top=300.0,
    content_bottom=600.0,
) -> CalendarContent:
    return CalendarContent(
        viewport=CalendarViewport(safe_top=safe_top, safe_bottom=safe_bottom),
        content_top=content_top,
        content_bottom=content_bottom,
    )


def test_plan_calendar_centering_complete_when_centered_and_fits():
    plan = plan_calendar_centering(
        _content(content_top=350.0, content_bottom=650.0)
    )
    assert plan.fits is True
    assert plan.margins_ok is True
    assert plan.within_tolerance is True
    assert plan.complete is True
    assert plan.delta_px == 0.0


def test_plan_calendar_centering_delta_sign_and_margin_checks():
    below = plan_calendar_centering(
        _content(
            safe_top=200.0,
            safe_bottom=800.0,
            content_top=500.0,
            content_bottom=795.0,
        )
    )
    assert below.delta_px > 0
    assert below.margins_ok is False
    assert below.complete is False

    above = plan_calendar_centering(
        _content(
            safe_top=200.0,
            safe_bottom=800.0,
            content_top=205.0,
            content_bottom=405.0,
        )
    )
    assert above.delta_px < 0
    assert above.margins_ok is False
    assert above.complete is False


def test_plan_calendar_centering_rejects_content_taller_than_safe_area():
    plan = plan_calendar_centering(
        _content(
            safe_top=200.0,
            safe_bottom=800.0,
            content_top=220.0,
            content_bottom=790.0,
        ),
        margin_px=20.0,
    )
    assert plan.fits is False
    assert plan.complete is False


class _FakeSession:
    def snapshot(self):
        return object()


def test_center_calendar_viewport_scrolls_until_complete():
    session = _FakeSession()
    states = [
        _content(content_top=500.0, content_bottom=750.0),
        _content(content_top=300.0, content_bottom=600.0),
        _content(content_top=350.0, content_bottom=650.0),
    ]
    index = {"i": 0}
    deltas: list[float] = []

    def observe(_snapshot):
        return states[min(index["i"], len(states) - 1)]

    def scroll(_session, _snapshot, _content, plan):
        deltas.append(plan.delta_px)
        index["i"] += 1

    result = center_calendar_viewport(
        session, observe, scroll=scroll, max_attempts=4
    )
    assert result.attempts == 3
    assert result.plan.complete is True
    assert len(deltas) == 2
    assert deltas[0] > 0
    assert deltas[1] < 0


def test_center_calendar_viewport_nudges_when_target_not_visible():
    session = _FakeSession()
    states: list[CalendarContent | None] = [
        None,
        _content(content_top=350.0, content_bottom=650.0),
    ]
    index = {"i": 0}
    nudges: list[int] = []

    def observe(_snapshot):
        return states[index["i"]]

    def nudge(_snapshot):
        nudges.append(index["i"])
        index["i"] += 1

    result = center_calendar_viewport(
        session, observe, nudge_missing=nudge, max_attempts=3
    )
    assert result.attempts == 2
    assert nudges == [0]


class _ScrollRetrySession:
    display_w = 1080
    display_h = 2220

    def __init__(self, levels: list[int]) -> None:
        self.views = [self._view(level, index) for index, level in enumerate(levels)]
        self.index = 0
        self.swipes: list[tuple[float, float, float, float]] = []

    @staticmethod
    def _view(level: int, captured_ns: int) -> FrameView:
        img = np.full((120, 60, 3), level, dtype=np.uint8)
        if level > 100:
            img[20:60, 10:50] = 20
        ok, buf = cv2.imencode(".jpg", img)
        assert ok
        return FrameView(
            jpeg=buf.tobytes(),
            width=1920,
            height=1080,
            area=(713, 0, 1206, 1079),
            source="TEST",
            captured_ns=captured_ns,
        )

    def capture_view(self) -> FrameView:
        return self.views[min(self.index, len(self.views) - 1)]

    def snapshot(self) -> ScreenSnapshot:
        view = self.capture_view()
        return ScreenSnapshot(
            view=view,
            frame=FrameImage.from_view(view),
            detections=(),
        )

    def swipe_display(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        duration_ms: int = 300,
        settle_s: float = 0.3,
        guard_snapshot: object | None = None,
    ) -> None:
        del duration_ms, settle_s, guard_snapshot
        self.swipes.append((x1, y1, x2, y2))
        self.index += 1

    def wait_settled(self, **kwargs: object) -> None:
        del kwargs


def test_scroll_calendar_content_retries_lost_swipe_with_alternate_anchor():
    session = _ScrollRetrySession([20, 20, 220])
    snapshot = session.snapshot()
    content = _content(
        safe_top=274.0,
        safe_bottom=893.0,
        content_top=734.0,
        content_bottom=1194.0,
    )
    plan = plan_calendar_centering(content, tolerance_px=42.0, margin_px=10.0)
    assert plan.complete is False
    scroll_calendar_content(
        session,  # type: ignore[arg-type]
        snapshot,
        content,
        plan,
        duration_ms=500,
    )
    assert len(session.swipes) == 2
    assert session.swipes[0][0] == 540.0
    assert session.swipes[1][0] == pytest.approx(378.0)

