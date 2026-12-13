"""Composition root tests: seat parsing and sim wiring (no hardware)."""

import argparse
import time

import pytest

from farm.app import (
    build_rig,
    demo_actions,
    health_check,
    parse_mapping,
    parse_seats,
    resolve_seat_video,
)
from farm.console.stream import SeatStream
from farm.contracts.errors import StaleFrame
from tests.console.test_stream import jpeg_frame


def make_args(**overrides):
    base = dict(
        host="127.0.0.1",
        port=8123,
        fps=10.0,
        idle_fps=20.0,
        seat=[],
        sim=False,
        serial=[],
        resolution=[494, 1019],
        demo=None,
        raw=False,
        wake_grace=30.0,
        wake_cooldown=300.0,
        strict_version=False,
        resync=False,
        touch_comp=[],
        seats_file=None,
        adb_bin="adb",
        event_log=None,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def test_parse_seats_accepts_mapping():
    assert parse_seats(["s1=/dev/video0"]) == {"s1": "/dev/video0"}


def test_parse_seats_rejects_malformed_entry():
    with pytest.raises(ValueError, match="ID=VIDEO_DEV"):
        parse_seats(["s1"])


def test_resolve_seat_video_matches_stable_identity(monkeypatch):
    from types import SimpleNamespace

    live = SimpleNamespace(
        by_id="usb-534d:2109-pci-0000:00:1d.0-usb-0:1.2:1.0",
        by_path="pci-0000:00:1d.0-usb-0:1.2:1.0",
        video_dev="/dev/video7",
    )
    monkeypatch.setattr("farm.app.enumerate_capture_cards", lambda: (live,))
    assert resolve_seat_video("pci-0000:00:1d.0-usb-0:1.2:1.0")() == "/dev/video7"
    assert resolve_seat_video(live.by_id)() == "/dev/video7"
    assert resolve_seat_video("pci-0000:00:1d.0-usb-0:9.9:9.0")() is None


def test_resolve_seat_video_never_claims_bare_node(monkeypatch):
    from types import SimpleNamespace

    live = SimpleNamespace(
        by_id="usb-534d:2109-pci-0000:00:1d.0-usb-0:1.2:1.0",
        by_path="pci-0000:00:1d.0-usb-0:1.2:1.0",
        video_dev="/dev/video7",
    )
    monkeypatch.setattr("farm.app.enumerate_capture_cards", lambda: (live,))
    # A stale /dev/videoN may belong to another card after renumbering:
    # never adopt a neighbor, fail loudly instead.
    assert resolve_seat_video("/dev/video7")() is None


@pytest.mark.parametrize("entry", ["=foo", "s1="])
def test_parse_seats_rejects_empty_side(entry):
    with pytest.raises(ValueError, match="empty"):
        parse_seats([entry])


def test_parse_mapping_labels_the_value_kind():
    with pytest.raises(ValueError, match="ID=PORT"):
        parse_mapping(["s1"], "PORT")


def test_parse_touch_comp_accepts_seat_mapping():
    from farm.app import parse_touch_comp

    got = parse_touch_comp(["seat2=1080,2220,-1563,0.128448,0,0.067749"])
    assert got["seat2"]["display_w"] == 1080.0
    assert got["seat2"]["x_translate"] == -1563.0
    assert parse_touch_comp([]) == {}


@pytest.mark.parametrize(
    "entry", ["seat2", "seat2=1,2,3", "seat2=a,b,c,d,e,f", "seat2=1080,2220,0,0,0,1"]
)
def test_parse_touch_comp_rejects_bad_spec(entry):
    from farm.app import parse_touch_comp

    with pytest.raises(ValueError, match="touch-comp|ID="):
        parse_touch_comp([entry])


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
    live = scripted_stream("s1", [jpeg_frame(9, ns) for ns in range(1, 1000)])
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


class StubStream:
    def __init__(self, frame=None):
        self._frame = frame

    @property
    def latest(self):
        return self._frame


class StubBackend:
    def __init__(self, width=494, height=1019):
        self.width = width
        self.height = height
        self.synced = []
        self.firmware_version = "touch-fw-3.4-pinch"
        self.protocol_version = "serial_v1"
        self.version_mismatch = None

    def sync_resolution(self, w, h):
        self.synced.append((w, h))
        self.width, self.height = w, h


def _area_frame(x0, y0, x1, y1):
    import cv2
    import numpy as np

    from farm.contracts.frame import Frame, FrameSource

    img = np.full((8, 8, 3), 9, dtype=np.uint8)
    return Frame(
        width=x1 - x0 + 1,
        height=y1 - y0 + 1,
        captured_ns=1,
        source=FrameSource.UVC,
        data=cv2.imencode(".jpg", img)[1].tobytes(),
        area=(x0, y0, x1, y1),
    )


def test_sync_seat_geometry_updates_stale_res():
    from farm.app import sync_seat_geometry

    streams = {"s1": StubStream(_area_frame(0, 0, 509, 1079))}
    backends = {"s1": StubBackend(494, 1019)}
    notes = sync_seat_geometry(streams, backends, timeout_s=0.2)
    assert backends["s1"].synced == [(510, 1080)]
    assert any("510x1080" in note for note in notes)


def test_sync_seat_geometry_skips_matching_and_dark_seats():
    from farm.app import sync_seat_geometry

    streams = {"s1": StubStream(_area_frame(0, 0, 493, 1018)), "s2": StubStream(None)}
    backends = {"s1": StubBackend(494, 1019), "s2": StubBackend(494, 1019)}
    notes = sync_seat_geometry(streams, backends, timeout_s=0.05)
    assert backends["s1"].synced == []
    assert backends["s2"].synced == []
    assert any("already" in note for note in notes)
    assert any("no frame" in note for note in notes)


def test_report_versions_flags_mismatch():
    from farm.app import report_versions

    ok, bad = StubBackend(), StubBackend()
    bad.version_mismatch = "version mismatch: got X, expected Y"
    lines = report_versions({"s1": ok, "s2": bad})
    assert lines[0] == "s1: firmware touch-fw-3.4-pinch serial_v1"
    assert lines[1].startswith("s2: WARNING")


def test_parse_mapping_rejects_duplicates():
    import pytest

    from farm.app import parse_mapping

    with pytest.raises(ValueError, match="duplicate"):
        parse_mapping(["s1=/dev/video0", "s1=/dev/video2"], "VIDEO_DEV")


def test_main_rejects_non_positive_demo():
    import pytest

    from farm.app import main

    with pytest.raises(SystemExit):
        main(["--sim", "--demo", "0"])
    with pytest.raises(SystemExit):
        main(["--sim", "--demo", "-4"])


def test_health_check_prefers_current_error_over_stale_frame():
    live = scripted_stream("s1", [jpeg_frame(9, 1)])
    live.start()
    try:
        # Let the pump store one frame, then fail: latest is stale, error is new.
        deadline = time.monotonic() + 2.0
        while live.latest is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert live.latest is not None
        deadline = time.monotonic() + 2.0
        while live.last_error is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert live.last_error is not None
        assert health_check({"s1": live}, timeout_s=2.0) == {"s1": "DARK"}
    finally:
        live.close()
