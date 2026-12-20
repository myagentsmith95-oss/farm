"""Sequenced find-tap-verify that refuses blind steps (C164).

`closed_tap` proved one supervised tap; flows need many without chaining
blind guesses (every field miss traced back to a hardcoded literal or an
unverified hop). Each step names its target (a resolver), its proof
(`changed` screen, `visible`/`gone` template), and its retries; the first
unproven step stops the flow. Receipts append as JSONL when asked.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from farm.runner.loop import append_receipt, images_differ
from farm.vision.frames import FrameView

Fetch = Callable[[], tuple[np.ndarray, FrameView]]
Tap = Callable[[float, float], None]
Sleep = Callable[[float], None]


@dataclass(frozen=True)
class Step:
    """One verified hop: resolve, tap, prove. Defaults expect movement."""

    resolver: Any
    expect: str = "changed"
    want: Any = None
    tries: int = 2
    settle_s: float = 6.0


def _check(
    expect: str,
    want: Any,
    before: np.ndarray,
    after_gray: np.ndarray,
    after_view: FrameView,
) -> tuple[bool, dict[str, float | bool]]:
    """Evaluate the step's proof on the after-frame (changed needs both)."""
    if expect == "changed":
        changed = images_differ(before, after_gray)
        return changed, {"changed": changed}
    if want is None:
        raise ValueError(f"{expect} expectation needs a want target")
    seen = want.resolve(after_gray, after_view) is not None
    if expect == "visible":
        return seen, {"present": seen}
    if expect == "gone":
        return not seen, {"absent": not seen}
    raise ValueError(f"unknown expectation: {expect!r}")


def run_flow(
    fetch: Fetch,
    tap_display: Tap,
    steps: list[Step],
    sleep: Sleep | None = None,
    log_path: str | Path | None = None,
) -> dict[str, object]:
    """Run steps in order; the first unproven step stops the flow.

    Returns {ok, failed_step, receipts}. Nothing taps without a resolved
    target, and a tap without proof never advances. Receipts also append
    to log_path when given.
    """
    wait = sleep if sleep is not None else time.sleep
    receipts: list[dict[str, object]] = []
    for index, step in enumerate(steps):
        receipt: dict[str, object] = {
            "step": index, "expect": step.expect, "ok": False,
            "tries": 0, "score": 0.0, "dx": 0.0, "dy": 0.0,
        }
        attempts = 0
        last_score = 0.0
        last_dx = last_dy = 0.0
        for _ in range(max(1, step.tries)):
            gray, view = fetch()
            hit = step.resolver.resolve(gray, view)
            if hit is None:
                break
            attempts += 1
            last_score = float(hit["score"])
            last_dx, last_dy = float(hit["dx"]), float(hit["dy"])
            for key in ("name", "text", "label", "engine", "latency_ms"):
                if key in hit:
                    receipt[key] = hit[key]
            tap_display(last_dx, last_dy)
            wait(step.settle_s)
            gray2, view2 = fetch()
            ok, detail = _check(step.expect, step.want, gray, gray2, view2)
            receipt.update(detail)
            if ok:
                receipt.update({
                    "ok": True, "tries": attempts, "score": last_score,
                    "dx": last_dx, "dy": last_dy,
                })
                break
        if not receipt["ok"]:
            receipt.update({
                "tries": attempts, "score": last_score,
                "dx": last_dx, "dy": last_dy,
            })
        receipts.append(receipt)
        if log_path is not None:
            append_receipt(log_path, receipt)
        if not receipt["ok"]:
            return {"ok": False, "failed_step": index, "receipts": receipts}
    return {"ok": True, "failed_step": None, "receipts": receipts}
