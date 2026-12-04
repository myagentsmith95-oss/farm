"""Draw commands for the browser overlay: action events become markers.

The browser fades markers by *arrival* time, so the server only selects which
events are fresh enough to show (a rolling window on host timestamps). No
vision, no clock sync — the overlay answers "what was just injected", not
"what is on screen".
"""
from __future__ import annotations

from farm.contracts.event_log import Event, EventLog


def action_to_draw(event: Event) -> dict[str, object] | None:
    """One draw command for an `action.performed` event, else None."""
    if event.kind != "action.performed":
        return None
    action = event.data.get("action")
    if not isinstance(action, dict):
        return None
    mode = event.data.get("mode", "hid")
    kind = action.get("kind")
    if kind == "tap":
        return {"kind": "tap", "x": action["x"], "y": action["y"], "mode": mode}
    if kind == "swipe":
        return {
            "kind": "swipe",
            "x1": action["x1"],
            "y1": action["y1"],
            "x2": action["x2"],
            "y2": action["y2"],
            "duration_ms": action["duration_ms"],
            "mode": mode,
        }
    if kind == "key":
        return {
            "kind": "key",
            "code": action["code"],
            "count": action.get("count", 1),
            "mode": mode,
        }
    if kind == "text":
        return {"kind": "text", "value": action["value"], "mode": mode}
    return None


def remap_to_full_frame(
    command: dict[str, object],
    area: tuple[int, int, int, int],
    full_w: int,
    full_h: int,
) -> dict[str, object]:
    """Map a phone-normalized draw command into full-frame normalized coords.

    Raw mode serves the whole capture (pillarboxes included) while actions
    stay phone-relative, so tap/swipe points are translated through the
    detected phone rect. Key/text badges have no position and pass through.
    """
    x0, y0, x1, y1 = area
    phone_w, phone_h = x1 - x0 + 1, y1 - y0 + 1

    def px(nx: object) -> float:
        assert isinstance(nx, (int, float))
        return (x0 + nx * phone_w) / full_w

    def py(ny: object) -> float:
        assert isinstance(ny, (int, float))
        return (y0 + ny * phone_h) / full_h

    kind = command.get("kind")
    if kind == "tap":
        return {**command, "x": px(command["x"]), "y": py(command["y"])}
    if kind == "swipe":
        return {
            **command,
            "x1": px(command["x1"]),
            "y1": py(command["y1"]),
            "x2": px(command["x2"]),
            "y2": py(command["y2"]),
        }
    return command


def recent_actions(
    log: EventLog,
    since_seq: int,
    *,
    now_ns: int,
    window_ms: float,
    device_id: str | None = None,
) -> tuple[list[dict[str, object]], int]:
    """Draw commands for fresh events of one seat, plus the new high-water seq.

    Only events newer than `window_ms` are returned; the sequence always
    advances past everything seen so a slow viewer never replays old actions.
    """
    window_ns = int(window_ms * 1_000_000)
    commands: list[dict[str, object]] = []
    last_seq = since_seq
    for event in log.since(since_seq):
        last_seq = max(last_seq, event.seq)
        if device_id is not None and event.device_id != device_id:
            continue
        if now_ns - event.ts_ns > window_ns:
            continue
        command = action_to_draw(event)
        if command is not None:
            commands.append(command)
    return commands, last_seq
