"""Closed-loop tap: find -> tap -> verify the screen moved (C154).

`find_then_tap` (find_tap.py) taps blind after matching; this closes the
loop for supervised live work: after the tap it re-reads the screen and
only reports ok when pixels actually changed, retrying a bounded number
of times and tapping nothing when the button is absent or weak. Callables
are injected (fetch/tap/sleep) so tests drive it with scene fixtures and
live rigs wire real backends — no devices in here.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from farm.vision.find import LIBRARY_DIR, find_button
from farm.vision.frames import FrameView

Fetch = Callable[[], tuple[np.ndarray, FrameView]]
Tap = Callable[[float, float], None]
Sleep = Callable[[float], None]

_DEFAULT_MIN_CHANGE = 8.0


def images_differ(before: np.ndarray, after: np.ndarray, min_change: float = _DEFAULT_MIN_CHANGE) -> bool:
    """Mean absolute per-pixel difference above floor.

    Same-screen re-reads (JPEG shimmer, clock) meter low single digits;
    any real navigation meters far above. Same shapes required.
    """
    if before.shape != after.shape:
        return True
    return float(np.abs(before.astype(np.int32) - after.astype(np.int32)).mean()) >= min_change


def closed_tap(
    fetch: Fetch,
    tap_display: Tap,
    button: str,
    region: tuple[float, float, float, float] | None = None,
    threshold: float | None = None,
    tries: int = 2,
    settle_s: float = 6.0,
    sleep: Sleep | None = None,
    library_dir: Path | None = None,
) -> dict[str, float | str | bool]:
    """Find `button`, tap its display center, verify movement, maybe retry.

    Returns {ok, tries, score, dx, dy, changed}. Never taps below
    threshold or without a hit; ok is True only when the screen moved.
    """
    wait = sleep if sleep is not None else time.sleep
    last_score = 0.0
    last_dx = last_dy = 0.0
    attempts = 0
    for _ in range(max(1, tries)):
        gray, view = fetch()
        hit = find_button(
            gray, button, threshold=threshold, region=region,
            library_dir=library_dir or LIBRARY_DIR,
        )
        if hit is None:
            return {
                "ok": False, "tries": attempts, "score": last_score,
                "dx": last_dx, "dy": last_dy, "changed": False,
            }
        attempts += 1
        last_score = float(hit["score"])
        fx, fy = float(hit["cx"]), float(hit["cy"])
        last_dx, last_dy = view.full_to_display(fx, fy)
        tap_display(last_dx, last_dy)
        wait(settle_s)
        gray2, _ = fetch()
        changed = images_differ(gray, gray2)
        if changed:
            return {
                "ok": True, "tries": attempts, "score": last_score,
                "dx": last_dx, "dy": last_dy, "changed": True,
            }
    return {
        "ok": False, "tries": attempts, "score": last_score,
        "dx": last_dx, "dy": last_dy, "changed": False,
    }
