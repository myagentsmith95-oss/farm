"""Overlay tests: action events become browser draw commands."""
import time

from farm.console.overlay import action_to_draw, recent_actions, remap_to_full_frame
from farm.contracts.event_log import Event
from farm.runner.event_log import InMemoryEventLog
from farm.testing.clock import FakeClock


def tap(seq=1, ns=1_000):
    return Event(seq=seq, kind="action.performed", ts_ns=ns, device_id="s1",
                 data={"action": {"kind": "tap", "x": 0.5, "y": 0.25}, "mode": "hid"})


def swipe(seq=1, ns=1_000):
    return Event(seq=seq, kind="action.performed", ts_ns=ns, device_id="s1",
                 data={"action": {"kind": "swipe", "x1": 0.1, "y1": 0.9,
                                  "x2": 0.1, "y2": 0.1, "duration_ms": 500},
                       "mode": "hid"})


def key(seq=1, ns=1_000):
    return Event(seq=seq, kind="action.performed", ts_ns=ns, device_id="s1",
                 data={"action": {"kind": "key", "code": "HOME", "count": 1},
                       "mode": "hid"})


def test_tap_maps_to_point_command():
    cmd = action_to_draw(tap())
    assert cmd == {"kind": "tap", "x": 0.5, "y": 0.25, "mode": "hid"}


def test_swipe_maps_to_arrow_command():
    cmd = action_to_draw(swipe())
    assert cmd == {"kind": "swipe", "x1": 0.1, "y1": 0.9,
                   "x2": 0.1, "y2": 0.1, "duration_ms": 500, "mode": "hid"}


def test_key_and_text_map_to_badge_commands():
    assert action_to_draw(key()) == {"kind": "key", "code": "HOME", "count": 1,
                                     "mode": "hid"}
    text = Event(seq=2, kind="action.performed", ts_ns=2_000, device_id="s1",
                 data={"action": {"kind": "text", "value": "hi"}, "mode": "hid"})
    assert action_to_draw(text) == {"kind": "text", "value": "hi", "mode": "hid"}


def test_non_action_events_are_ignored():
    tick = Event(seq=1, kind="tick", ts_ns=1_000, device_id=None, data={})
    assert action_to_draw(tick) is None


def test_unknown_action_kind_is_ignored():
    weird = Event(seq=1, kind="action.performed", ts_ns=1_000, device_id="s1",
                  data={"action": {"kind": "pinch"}, "mode": "hid"})
    assert action_to_draw(weird) is None


def test_recent_actions_selects_window_by_host_time():
    clock = FakeClock()
    log = InMemoryEventLog(clock_ns=clock.now_ns)
    log.append("action.performed", device_id="s1",
               data={"action": {"kind": "tap", "x": 0, "y": 0}, "mode": "hid"})
    clock.advance_ms(500)
    log.append("action.performed", device_id="s1",
               data={"action": {"kind": "tap", "x": 1, "y": 1}, "mode": "hid"})
    clock.advance_ms(500)
    cmds, _ = recent_actions(log, since_seq=0, now_ns=clock.now_ns(), window_ms=800)
    assert [c["x"] for c in cmds] == [1]
    cmds, _ = recent_actions(log, since_seq=0, now_ns=clock.now_ns(), window_ms=1500)
    assert [c["x"] for c in cmds] == [0, 1]


def test_recent_actions_advances_sequence():
    clock = FakeClock()
    log = InMemoryEventLog(clock_ns=clock.now_ns)
    log.append("action.performed", device_id="s1",
               data={"action": {"kind": "tap", "x": 0, "y": 0}, "mode": "hid"})
    cmds, last_seq = recent_actions(log, since_seq=0, now_ns=clock.now_ns(),
                                    window_ms=60_000)
    assert last_seq == 1
    assert len(cmds) == 1
    cmds, last_seq = recent_actions(log, since_seq=last_seq,
                                    now_ns=clock.now_ns(), window_ms=60_000)
    assert cmds == [] and last_seq == 1


def test_recent_actions_filters_other_devices_and_kinds():
    log = InMemoryEventLog()
    log.append("tick")
    log.append("action.performed", device_id="s2",
               data={"action": {"kind": "tap", "x": 0, "y": 0}, "mode": "hid"})
    cmds, _ = recent_actions(log, since_seq=0, now_ns=time.monotonic_ns(),
                             window_ms=60_000, device_id="s1")
    assert cmds == []


def test_remap_tap_from_phone_to_full_frame():
    cmd = {"kind": "tap", "x": 0.5, "y": 0.5, "mode": "hid"}
    out = remap_to_full_frame(cmd, area=(0, 0, 959, 1079), full_w=1920, full_h=1080)
    assert out == {"kind": "tap", "x": 0.25, "y": 0.5, "mode": "hid"}


def test_remap_swipe_endpoints_from_phone_to_full_frame():
    cmd = {"kind": "swipe", "x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.2,
           "duration_ms": 500, "mode": "hid"}
    out = remap_to_full_frame(cmd, area=(0, 0, 959, 1079), full_w=1920, full_h=1080)
    assert out == {"kind": "swipe", "x1": 0.25, "y1": 0.8, "x2": 0.25, "y2": 0.2,
                   "duration_ms": 500, "mode": "hid"}


def test_remap_leaves_badges_untouched():
    cmd = {"kind": "key", "code": "HOME", "count": 1, "mode": "hid"}
    assert remap_to_full_frame(cmd, area=(0, 0, 959, 1079), full_w=1920, full_h=1080) == cmd
