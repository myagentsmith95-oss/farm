"""Eval runner: score templates against labeled frames, one number per case.

The harness turns today's 1.0s into a gate: every template × frame pair
gets (score, predicted center, hit). A new phone model enrolls only when
its seed hits at threshold. Pure functions; corpus loading stays in
vision/corpus, matching in vision/match.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from farm.vision.match import center_in_region, match_template


@dataclass(frozen=True)
class EvalCase:
    name: str
    frame_gray: np.ndarray
    template_gray: np.ndarray
    region: tuple[float, float, float, float] | None  # None = must-absent
    threshold: float = 0.9


@dataclass(frozen=True)
class EvalResult:
    name: str
    score: float
    cx: float
    cy: float
    hit: bool


def score_case(case: EvalCase) -> EvalResult:
    """Run one case. Present hits when center lands inside at threshold;
    absent hits when nothing reaches threshold inside (no false enroll).
    An oversized template cannot match anything: absent by construction,
    a loud miss for present."""
    try:
        match = match_template(case.frame_gray, case.template_gray)
    except ValueError:
        return EvalResult(name=case.name, score=0.0, cx=-1.0, cy=-1.0,
                          hit=case.region is None)
    h, w = case.frame_gray.shape[:2]
    cx, cy = match.x + match.w / 2.0, match.y + match.h / 2.0
    if case.region is None:
        hit = match.score < case.threshold
    else:
        hit = match.score >= case.threshold and center_in_region(
            cx, cy, case.region, w, h
        )
    return EvalResult(name=case.name, score=match.score, cx=cx, cy=cy, hit=hit)


def summarize(results: list[EvalResult]) -> dict[str, float]:
    """Accuracy over cases (1.0 = every template decision correct)."""
    if not results:
        return {"accuracy": 0.0, "hits": 0.0, "total": 0.0}
    hits = sum(1 for r in results if r.hit)
    return {
        "accuracy": hits / len(results),
        "hits": float(hits),
        "total": float(len(results)),
    }
