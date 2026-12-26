"""Motion helpers for scrolling through long lists and pickers.

Uses the generic OCR-free frame signature from `farm.vision.settle` to prove
that a swipe actually moved the screen. A lost swipe is retried with a caller
provided alternate gesture instead of being counted as a new page or causing
silent no-progress loops.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.vision.settle import frame_difference, frame_signature

SwipePoints = tuple[float, float, float, float]


@dataclass(frozen=True)
class SwipeProgress:
    moved: bool
    before: np.ndarray | None
    after: np.ndarray | None
    difference: float
    attempts: int
    gesture: SwipePoints | None = None


def _current_signature(session: AppSession) -> np.ndarray | None:
    capture = getattr(session, "capture_view", None)
    if not callable(capture):
        return None
    try:
        return frame_signature(capture())
    except Exception:  # noqa: BLE001 - tests/fakes may not expose frames
        return None


def swipe_with_progress(
    session: AppSession,
    gestures: Sequence[SwipePoints],
    *,
    duration_ms: int = 500,
    settle_s: float = 0.5,
    movement_threshold: float = 0.6,
    guard_snapshot: ScreenSnapshot | None = None,
) -> SwipeProgress:
    """Perform the first gesture that produces a visible frame change.

    `guard_snapshot` may be the just-parsed full-frame snapshot to avoid a
    duplicate OCR guard on the first attempt. Retries use a fresh guard
    because the screen may have moved slightly.
    """
    if not gestures:
        raise ValueError("at least one swipe gesture is required")
    before = _current_signature(session)
    last_gesture: SwipePoints | None = None
    for attempt, gesture in enumerate(gestures, start=1):
        last_gesture = gesture
        x1, y1, x2, y2 = gesture
        if attempt == 1 and guard_snapshot is not None:
            session.swipe_display(
                x1,
                y1,
                x2,
                y2,
                duration_ms=duration_ms,
                settle_s=settle_s,
                guard_snapshot=guard_snapshot,
            )
        else:
            session.swipe_display(
                x1,
                y1,
                x2,
                y2,
                duration_ms=duration_ms,
                settle_s=settle_s,
            )
        settle = getattr(session, "wait_settled", None)
        if callable(settle):
            try:
                settle(timeout_s=1.5, poll_s=0.15, stable_reads=2)
            except ScreenTimeoutError:
                pass
        if before is None:
            return SwipeProgress(
                moved=True,
                before=None,
                after=None,
                difference=0.0,
                attempts=attempt,
                gesture=gesture,
            )
        after = _current_signature(session)
        if after is None:
            return SwipeProgress(
                moved=True,
                before=before,
                after=None,
                difference=0.0,
                attempts=attempt,
                gesture=gesture,
            )
        difference = frame_difference(before, after)
        if difference >= movement_threshold:
            return SwipeProgress(
                moved=True,
                before=before,
                after=after,
                difference=difference,
                attempts=attempt,
                gesture=gesture,
            )
        before = after
    return SwipeProgress(
        moved=False,
        before=before,
        after=before,
        difference=0.0,
        attempts=len(gestures),
        gesture=last_gesture,
    )
