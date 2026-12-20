"""Closed-loop tap: find -> tap -> verify the screen moved (C154).

`find_then_tap` (find_tap.py) taps blind after matching; this closes the
loop for supervised live work: after the tap it re-reads the screen and
only reports ok when pixels actually changed, retrying a bounded number
of times and tapping nothing when the button is absent or weak. Callables
are injected (fetch/tap/sleep) so tests drive it with scene fixtures and
live rigs wire real backends — no devices in here.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from pathlib import Path

import numpy as np

from farm.vision.frames import FrameView
from farm.vision.recognition import (
    FrameImage,
    Recognition,
    Target,
    TemplateTarget,
)

Fetch = Callable[[], tuple[np.ndarray, FrameView]]
Tap = Callable[[float, float], None]
Sleep = Callable[[float], None]

_DEFAULT_MIN_CHANGE = 8.0
_RECOGNITION = Recognition()


def images_differ(
    before: np.ndarray, after: np.ndarray, min_change: float = _DEFAULT_MIN_CHANGE
) -> bool:
    """Mean absolute per-pixel difference above floor.

    Same-screen re-reads (JPEG shimmer, clock) meter low single digits;
    any real navigation meters far above. Same shapes required.
    """
    if before.shape != after.shape:
        return True
    return (
        float(np.abs(before.astype(np.int32) - after.astype(np.int32)).mean())
        >= min_change
    )


def expect_present(
    frame_gray: np.ndarray,
    name: str,
    library: str = "buttons",
    threshold: float | None = None,
    region: tuple[float, float, float, float] | None = None,
    library_dir: Path | None = None,
) -> dict[str, float | bool]:
    """Is the enrolled template on screen? {present, score}.

    The expectation half of a navigator step: callers assert on `present`
    instead of squinting. Below threshold (or variance floor) reports a
    clean miss with score 0.0 — never a guess.
    """
    return expect_target(
        frame_gray,
        TemplateTarget(
            name=name,
            library=library,
            threshold=threshold,
            region=region,
            library_dir=library_dir,
        ),
    )


def expect_target(
    frame_gray: np.ndarray,
    target: Target,
    view: FrameView | None = None,
    recognition: Recognition | None = None,
) -> dict[str, float | bool]:
    """Any Recognition target present? {present, score}; clean miss score 0."""
    rec = recognition or _RECOGNITION
    hits = rec.resolve(
        target, FrameImage.from_gray_or_view(frame_gray, view)
    )
    if not hits:
        return {"present": False, "score": 0.0}
    return {"present": True, "score": float(hits[0].score)}


def expect_absent(
    frame_gray: np.ndarray,
    name: str,
    library: str = "buttons",
    threshold: float | None = None,
    region: tuple[float, float, float, float] | None = None,
    library_dir: Path | None = None,
) -> dict[str, bool]:
    """The inverse gate: {absent}. A flow proceeds past a dialog only here."""
    present = expect_present(
        frame_gray,
        name,
        library=library,
        threshold=threshold,
        region=region,
        library_dir=library_dir,
    )
    return {"absent": not present["present"]}


def expect_target_absent(
    frame_gray: np.ndarray,
    target: Target,
    view: FrameView | None = None,
    recognition: Recognition | None = None,
) -> dict[str, bool]:
    present = expect_target(frame_gray, target, view, recognition)
    return {"absent": not present["present"]}


def append_receipt(path: str | Path, receipt: Mapping[str, object]) -> None:
    """One JSON line of step proof: find score, tap point, change verdict.

    The trace is the evidence (proven-actuator rule as a file); a later
    reader replays what the loop saw without trusting its memory.
    """
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(receipt)) + "\n")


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
        hits = _RECOGNITION.resolve(
            TemplateTarget(
                name=button,
                library="buttons",
                threshold=threshold,
                region=region,
                library_dir=library_dir,
            ),
            FrameImage.from_gray_or_view(gray, view),
        )
        if not hits:
            return {
                "ok": False,
                "tries": attempts,
                "score": last_score,
                "dx": last_dx,
                "dy": last_dy,
                "changed": False,
            }
        attempts += 1
        hit = hits[0]
        last_score = float(hit.score)
        last_dx, last_dy = hit.center_display(view)
        tap_display(last_dx, last_dy)
        wait(settle_s)
        gray2, _ = fetch()
        changed = images_differ(gray, gray2)
        if changed:
            return {
                "ok": True,
                "tries": attempts,
                "score": last_score,
                "dx": last_dx,
                "dy": last_dy,
                "changed": True,
            }
    return {
        "ok": False,
        "tries": attempts,
        "score": last_score,
        "dx": last_dx,
        "dy": last_dy,
        "changed": False,
    }
