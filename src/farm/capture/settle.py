"""Wait until the screen stops changing, instead of sleeping blindly.

Fixed sleeps encode a guess about the phone; this polls the capture source and
returns as soon as the picture is stable — or raises with the last frame
attached so the caller can see what the screen looked like when the wait gave
up. Refresh errors (e.g. `StaleFrame` on signal loss) propagate: a dead card
must fail fast, not burn the whole budget.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Annotated

import cv2
import numpy as np
from pydantic import Field

from farm.contracts.errors import SettleTimeoutError
from farm.contracts.frame import Frame
from farm.contracts.matching import SettleChecker

Unit = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]

# Recognition works on a thumbnail; full frames only cost time here.
_THUMBNAIL_WIDTH = 160
_THUMBNAIL_HEIGHT = 90


def _check_unit(value: float, name: str) -> None:
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} must be 0..1, got {value}")


class MeanDiffSettleChecker:
    """Production `SettleChecker`: mean absolute grey difference of thumbnails.

    Decoded pixels, not encoded bytes — re-encoded JPEGs of a static screen
    differ at the byte level while the picture is identical. Different sizes
    are never settled; undecodable payloads fall back to byte equality.
    """

    def settled(self, previous: Frame, current: Frame, *, tolerance: float = 0.05) -> bool:
        _check_unit(tolerance, "tolerance")
        if (previous.width, previous.height) != (current.width, current.height):
            return False
        a = _thumbnail(previous.data)
        b = _thumbnail(current.data)
        if a is None or b is None:
            return previous.data == current.data
        return float(np.mean(cv2.absdiff(a, b))) / 255.0 <= tolerance


def _thumbnail(data: bytes) -> np.ndarray | None:
    img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    return cv2.resize(img, (_THUMBNAIL_WIDTH, _THUMBNAIL_HEIGHT))


def wait_until_settled(
    refresh: Callable[[], Frame],
    *,
    checker: SettleChecker | None = None,
    timeout_s: float = 10.0,
    poll_s: float = 0.2,
    tolerance: float = 0.05,
    stable_for: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> Frame:
    """Poll `refresh()` until `stable_for` consecutive frames are settled.

    Returns the latest frame. Raises `SettleTimeoutError` (with `last_frame`)
    when the budget runs out, `ValueError` for a non-positive budget, and
    propagates whatever `refresh()` raises. `stable_for` counts settled
    *pairs*: 1 needs two matching frames, 3 needs four.
    """
    if timeout_s <= 0:
        raise ValueError(f"timeout_s must be positive, got {timeout_s}")
    if poll_s < 0:
        raise ValueError(f"poll_s must not be negative, got {poll_s}")
    if stable_for < 1:
        raise ValueError(f"stable_for must be at least 1, got {stable_for}")
    check = checker or MeanDiffSettleChecker()
    deadline = time.monotonic() + timeout_s
    previous = refresh()
    stable = 0
    while True:
        sleep(poll_s)
        current = refresh()
        if check.settled(previous, current, tolerance=tolerance):
            stable += 1
            if stable >= stable_for:
                return current
        else:
            stable = 0
        if time.monotonic() >= deadline:
            raise SettleTimeoutError(
                f"screen did not settle within {timeout_s} s", last_frame=current
            )
        previous = current
