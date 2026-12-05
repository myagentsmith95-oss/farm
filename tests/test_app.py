"""Composition root tests: seat parsing and sim wiring (no hardware)."""
import argparse
import time

import pytest

from farm.app import build_rig, demo_actions, health_check, parse_mapping, parse_seats
from farm.console.stream import SeatStream
from farm.contracts.errors import StaleFrame
from tests.console.test_stream import jpeg_frame


def make_args(**overrides):
    base = dict(host="127.0.0.1", port=8123, fps=10.0, idle_fps=20.0, seat=[], sim=False,
                serial=[], resolution=[494, 1019], demo=None, raw=False,
                wake_grace=30.0, wake_cooldown=300.0)
    base.update(overrides)
    return argparse.Namespace(**base)


def test_parse_seats_accepts_mapping():
    assert parse_seats(["s1=/dev/video0"]) == {"s1": "/dev/video0"}


def test_parse_seats_rejects_malformed_entry():
    with pytest.raises(ValueError, match="ID=VIDEO_DEV"):
        parse_seats(["s1"])


@pytest.mark.parametrize("entry", ["=foo", "s1="])
def test_parse_seats_rejects_empty_side(entry):
    with pytest.raises(ValueError, match="empty"):
        parse_seats([entry])


def test_parse_mapping_labels_the_value_kind():
    with pytest.raises(ValueError, match="ID=PORT"):
        parse_mapping(["s1"], "PORT")


def test_sim_build_returns_working_stream():
    rig = build_rig(make_args(sim=True))
    try:
        assert list(rig.streams) == ["sim-0"]
        frame = rig.streams["sim-0"]._refresh()
        assert frame.width == 640 and len(frame.data) > 100
    finally:
        rig.close()


def test_real_build_needs_explicit_seats():
    with pytest.raises(ValueError, match="--seat"):
        build_rig(make_args())


def test_sim_demo_loop_emits_action_events():
    rig = build_rig(make_args(sim=True, demo=0.05))
    try:
        deadline = time.monotonic() + 2.0
        events = []
        while time.monotonic() < deadline:
            events = rig.log.since(0)
            if events:
                break
            time.sleep(0.02)
        assert events, "demo loop produced no events"
        assert all(e.kind == "action.performed" for e in events)
        assert all(e.device_id == "sim-0" for e in events)
    finally:
        rig.close()


def test_demo_actions_are_tap_and_swipe():
    kinds = [a.kind for a in demo_actions()]
    assert kinds == ["tap", "swipe"]


def scripted_stream(seat_id, frames=None, fail=False):
    frames = list(frames or [])

    def _refresh():
        if fail or not frames:
            raise StaleFrame("no signal")
        return frames.pop(0)

    return SeatStream(seat_id, _refresh, fps=50.0)


def test_health_check_does_not_reopen_or_leave_pumps_running():
    live = scripted_stream("s1", [jpeg_frame(9, 1), jpeg_frame(9, 2)])
    dark = scripted_stream("s2", fail=True)
    live.start()
    dark.start()
    try:
        status = health_check({"s1": live, "s2": dark}, timeout_s=2.0)
        assert status == {"s1": "LIVE", "s2": "DARK"}
        assert live.subscriber_count == 0
        assert dark.subscriber_count == 0
    finally:
        live.close()
        dark.close()
