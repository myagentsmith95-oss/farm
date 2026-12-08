"""Traceable tracks: human lines, JSONL files, replayable action lists.

The EventLog stamps every injection with seq/ts/device/action, but it lives
in memory and speaks pydantic. This module makes tracks (a) understandable —
one `render_event` line per action — and (b) reproducible — JSONL on disk
plus `replay_actions` rebuilding the exact Action sequence for re-execution.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from farm.contracts.actions import Action
from farm.contracts.event_log import Event

_ACTION_ADAPTER: Any = TypeAdapter(Action)


def _wallclock(ts_ns: int) -> str:
    return datetime.datetime.fromtimestamp(ts_ns / 1e9).strftime("%H:%M:%S")


def _describe_action(action: dict[str, Any]) -> str:
    kind = action.get("kind", "?")
    if kind == "tap":
        return f"TAP x={action.get('x')} y={action.get('y')}"
    if kind == "swipe":
        return f"SWIPE ({action.get('x1')},{action.get('y1')})->({action.get('x2')},{action.get('y2')}) {action.get('duration_ms')}ms"
    if kind == "pinch":
        return f"PINCH x={action.get('x')} y={action.get('y')} spread={action.get('spread')} {action.get('duration_ms')}ms"
    if kind == "key":
        count = action.get("count", 1)
        return f"KEY {action.get('code')}" + (f" x{count}" if count != 1 else "")
    if kind == "text":
        value = str(action.get("value", ""))
        shown = value if len(value) <= 24 else value[:24] + "…"
        return f"TEXT {shown!r}"
    return f"{str(kind).upper()} {action}"


def render_event(event: Event) -> str:
    """One human line: `#12 20:41:03 seat2@SERIAL TAP x=0.12 y=0.96 [hid]`."""
    data = event.data if isinstance(event.data, dict) else {}
    action = data.get("action")
    serial = data.get("device_serial")
    seat = event.device_id or "-"
    where = f"{seat}@{serial}" if isinstance(serial, str) and serial else seat
    if event.kind == "action.performed" and isinstance(action, dict):
        what = _describe_action(action)
        mode = data.get("mode", "?")
        return f"#{event.seq} {_wallclock(event.ts_ns)} {where} {what} [{mode}]"
    return f"#{event.seq} {_wallclock(event.ts_ns)} {where} {event.kind}"


def dump_jsonl(path: str | Path, events: list[Event]) -> int:
    """Append events as JSON lines. Returns the count written."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(event.model_dump_json() + "\n")
    return len(events)


def load_jsonl(path: str | Path) -> list[Event]:
    """Read back events in file order; blank lines are skipped."""
    events: list[Event] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(Event.model_validate_json(line))
    return events


def replay_actions(events: list[Event]) -> list[Action]:
    """The executable track: every performed action, in seq order."""
    actions: list[Action] = []
    for event in events:
        if event.kind != "action.performed":
            continue
        data = event.data if isinstance(event.data, dict) else {}
        action = data.get("action")
        if isinstance(action, dict):
            actions.append(_ACTION_ADAPTER.validate_python(action))
    return actions
