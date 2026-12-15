"""Repin: deterministic rewrite of stale video_dev pins, never a guess.

`plan_repin` is pure: exactly one missing pin plus exactly one unmatched
card maps the seat across, anything else is ambiguity for a human (who
identifies seats by wallpaper). `apply_repin` performs byte-preserving
line surgery and refuses stale plans.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from farm.diag.verdicts import Card


@dataclass(frozen=True)
class RepinPlan:
    action: str  # "noop" | "apply" | "ambiguous"
    changes: dict[str, str]  # seat -> new pin, only for "apply"
    previous: dict[str, str]  # seat -> old pin, only for "apply"
    detail: str


def plan_repin(seat_pins: dict[str, str], cards: list[Card]) -> RepinPlan:
    """Map seats across moved cards. One-to-one or nothing."""
    live = {card.pin for card in cards}
    missing = {seat: pin for seat, pin in seat_pins.items() if pin not in live}
    if not missing:
        return RepinPlan(
            action="noop",
            changes={},
            previous={},
            detail="all pins resolve to live cards",
        )
    unmatched = sorted({card.pin for card in cards} - set(seat_pins.values()))
    if len(missing) == 1 and len(unmatched) == 1:
        seat, old = next(iter(missing.items()))
        new = unmatched[0]
        return RepinPlan(
            action="apply",
            changes={seat: new},
            previous={seat: old},
            detail=f"seat {seat}: {old} -> {new}",
        )
    return RepinPlan(
        action="ambiguous",
        changes={},
        previous={},
        detail=(
            f"cannot map: stale {sorted(missing.values())} vs "
            f"unmatched {unmatched}; identify seats by wallpaper"
        ),
    )


def apply_repin(path: str | Path, plan: RepinPlan) -> None:
    """Byte-preserving rewrite of the plan's video_dev lines.

    Refuses anything but an "apply" plan, and refuses a plan whose old
    pins no longer match the file (someone else moved things since).
    """
    if plan.action != "apply":
        raise ValueError(f"cannot apply plan with action {plan.action!r}")
    lines = Path(path).read_text().splitlines(keepends=True)
    targets = dict(plan.changes)
    previous = dict(plan.previous)
    seat: str | None = None
    for index, line in enumerate(lines):
        seat_match = re.match(r"^\s*- device_id:\s*(\S+)\s*$", line)
        if seat_match:
            seat = seat_match.group(1)
            continue
        if seat in targets:
            value_match = re.match(r"^(\s*video_dev:\s*)(\S+)(\s*)$", line)
            if value_match:
                current = value_match.group(2)
                if current != previous[seat]:
                    raise ValueError(
                        f"seat {seat}: file has {current!r}, "
                        f"plan expected {previous[seat]!r}"
                    )
                lines[index] = (
                    f"{value_match.group(1)}{targets[seat]}{value_match.group(3)}"
                )
                del targets[seat]
                seat = None
    if targets:
        raise ValueError(f"seat block not found for: {sorted(targets)}")
    Path(path).write_text("".join(lines))
