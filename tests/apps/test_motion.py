"""Progress-aware swipe helper using frame signatures."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from farm.apps.motion import swipe_with_progress
from farm.vision.frames import FrameView


def _jpeg(level: int, patch: bool = False) -> bytes:
    img = np.full((120, 60, 3), level, dtype=np.uint8)
    if patch:
        img[20:60, 10:50] = 240 - level
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def _view(level: int, *, patch: bool = False, captured_ns: int = 1) -> FrameView:
    return FrameView(
        jpeg=_jpeg(level, patch),
        width=1920,
        height=1080,
        area=(713, 0, 1206, 1079),
        source="TEST",
        captured_ns=captured_ns,
    )


class _FakeMotionSession:
    display_w = 1080
    display_h = 2220

    def __init__(self, views: list[FrameView]) -> None:
        self.views = views
        self.index = 0
        self.swipes: list[tuple[float, float, float, float]] = []
        self.settles = 0

    def capture_view(self) -> FrameView:
        return self.views[min(self.index, len(self.views) - 1)]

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
        self.settles += 1


def test_swipe_with_progress_reports_first_moving_gesture():
    session = _FakeMotionSession([_view(20), _view(180, patch=True)])
    progress = swipe_with_progress(
        session,  # type: ignore[arg-type]
        [(1, 2, 3, 4), (9, 8, 7, 6)],
        movement_threshold=0.5,
    )
    assert progress.moved is True
    assert progress.attempts == 1
    assert progress.gesture == (1, 2, 3, 4)
    assert progress.difference > 0.5
    assert len(session.swipes) == 1
    assert session.settles == 1


def test_swipe_with_progress_retries_lost_swipe_with_alternate():
    session = _FakeMotionSession(
        [_view(20), _view(20), _view(190, patch=True), _view(190, patch=True)]
    )
    primary = (540, 1750, 540, 550)
    alternate = (200, 1650, 200, 500)
    progress = swipe_with_progress(
        session,  # type: ignore[arg-type]
        [primary, alternate],
        movement_threshold=0.5,
    )
    assert progress.moved is True
    assert progress.attempts == 2
    assert progress.gesture == alternate
    assert session.swipes == [primary, alternate]


def test_swipe_with_progress_reports_no_movement_after_retries():
    session = _FakeMotionSession([_view(40), _view(40), _view(40)])
    progress = swipe_with_progress(
        session,  # type: ignore[arg-type]
        [(540, 1750, 540, 550), (200, 1650, 200, 500)],
        movement_threshold=0.5,
    )
    assert progress.moved is False
    assert progress.attempts == 2
    assert progress.difference == 0.0
    assert len(session.swipes) == 2


def test_swipe_with_progress_requires_gestures():
    with pytest.raises(ValueError, match="at least one"):
        swipe_with_progress(_FakeMotionSession([_view(10)]), [])  # type: ignore[arg-type]


def test_swipe_with_progress_without_capture_falls_back_to_first_gesture():
    class _NoCapture:
        def __init__(self) -> None:
            self.swipes = 0

        def swipe_display(self, *args: object, **kwargs: object) -> None:
            del args, kwargs
            self.swipes += 1

    session = _NoCapture()
    progress = swipe_with_progress(
        session,  # type: ignore[arg-type]
        [(1, 2, 3, 4)],
    )
    assert progress.moved is True
    assert session.swipes == 1
