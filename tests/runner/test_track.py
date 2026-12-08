"""Tracks: readable lines, JSONL round-trip, replayable order."""

from farm.contracts.actions import Key, Swipe, Tap, Text
from farm.contracts.event_log import Event
from farm.runner.track import dump_jsonl, load_jsonl, render_event, replay_actions


def _ev(seq, kind, device="seat2", data=None, ts=1_000_000_000):
    return Event(seq=seq, ts_ns=ts, kind=kind, device_id=device, data=data or {})


def _performed(seq, action, mode="hid"):
    return _ev(
        seq,
        "action.performed",
        data={"action": action.model_dump(mode="json"), "mode": mode},
    )


def test_render_shows_seat_at_serial_when_known():
    from farm.contracts.event_log import Event

    event = Event(
        seq=1,
        ts_ns=1_000_000_000,
        kind="action.performed",
        device_id="seat2",
        data={
            "action": Tap(x=0.5, y=0.5).model_dump(mode="json"),
            "mode": "hid",
            "device_serial": "S1",
        },
    )
    line = render_event(event)
    assert "seat2@S1" in line and "TAP" in line


def test_render_without_serial_stays_plain():
    line = render_event(_performed(12, Tap(x=60 / 494, y=1040 / 1080)))
    assert line.startswith("#12 ")
    assert "seat2" in line and "@" not in line.split("TAP")[0]


def test_render_covers_every_action_kind():
    kinds = [
        Swipe(x1=0, y1=1, x2=1, y2=0, duration_ms=250),
        Key(code="HOME", count=2),
        Text(value="hello"),
    ]
    for action in kinds:
        line = render_event(_performed(1, action, mode="adb"))
        assert "[adb]" in line and "seat2" in line


def test_jsonl_round_trip_preserves_order():
    import tempfile

    events = [
        _performed(1, Tap(x=0.5, y=0.5)),
        _ev(2, "wake.check"),
        _performed(3, Key(code="HOME")),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/track.jsonl"
        assert dump_jsonl(path, events) == 3
        back = load_jsonl(path)
    assert [e.seq for e in back] == [1, 2, 3]
    assert back[0].device_id == "seat2"


def test_replay_returns_only_performed_actions_in_order():
    events = [
        _performed(1, Tap(x=0.5, y=0.5)),
        _ev(2, "wake.check"),
        _performed(3, Text(value="hi")),
    ]
    actions = replay_actions(events)
    assert [a.kind for a in actions] == ["tap", "text"]
    assert actions[0] == Tap(x=0.5, y=0.5)
