"""Seat action tool: normalization, full-frame mapping, dry-run, verify-change."""

import pytest

from farm.contracts.actions import Key, KeyCode, Swipe, Tap
from farm.registry.seat_config import SeatConfig
from tools import seat_ctl


def _seat(**overrides) -> SeatConfig:
    base = dict(
        device_id="seat1",
        input_modes=["hid"],
        video_dev="pci-0000:00:1d.0-usb-0:1.2:1.0",
        board_serial="usb-1a86_USB_Single_Serial_5C63001367-if00",
        res_w=494,
        res_h=1080,
        display_w=1080,
        display_h=2220,
    )
    base.update(overrides)
    return SeatConfig.model_validate(base)


class FakeBackend:
    def __init__(self, fail: bool = False) -> None:
        self.actions: list[object] = []
        self.closed = False
        self.fail = fail

    def handshake(self) -> None:
        pass

    def sync_resolution(self) -> None:
        pass

    def perform(self, action) -> None:
        if self.fail:
            raise RuntimeError("board failed")
        self.actions.append(action)

    def close(self) -> None:
        self.closed = True


class FakeFrame:
    def __init__(self, area=(713, 0, 1206, 1079), jpeg: bytes = b"a") -> None:
        self.area = area
        self.jpeg = jpeg
        self.width = 1920
        self.height = 1080

    def full_to_display(self, fx, fy, display_w=1080, display_h=2220):
        x0, y0, x1, y1 = self.area
        cw = x1 - x0 + 1
        ch = y1 - y0 + 1
        return (
            int((fx - x0) / cw * display_w + 0.5),
            int((fy - y0) / ch * display_h + 0.5),
        )


def test_tap_normalizes_display_coords():
    action = seat_ctl.build_tap(_seat(), 540, 1110)
    assert isinstance(action, Tap)
    assert action.x == pytest.approx(0.5)
    assert action.y == pytest.approx(0.5)


def test_swipe_normalizes_both_points():
    action = seat_ctl.build_swipe(_seat(), 100, 2000, 900, 200, 300)
    assert isinstance(action, Swipe)
    assert action.duration_ms == 300
    assert action.x1 == pytest.approx(100 / 1080)
    assert action.y2 == pytest.approx(200 / 2220)


def test_key_builds_counted_key():
    action = seat_ctl.build_key("del", 3)
    assert action == Key(code=KeyCode.DEL, count=3)


def test_tap_full_maps_through_own_area():
    action = seat_ctl.build_tap_full(_seat(), FakeFrame(), 960, 540)
    assert isinstance(action, Tap)
    assert action.x == pytest.approx(0.5, abs=0.002)
    assert action.y == pytest.approx(0.5, abs=0.002)


def test_tap_full_refuses_missing_area():
    with pytest.raises(ValueError, match="area"):
        seat_ctl.build_tap_full(_seat(), FakeFrame(area=None), 960, 540)


def test_dry_run_does_not_open_backend(capsys):
    backend = FakeBackend()
    opened = []

    def fake_open(seat):
        opened.append(seat)
        return backend

    code = seat_ctl.main(
        ["--seat", "seat1", "--dry-run", "tap", "540", "1110"],
        fetch=lambda url, seat: FakeFrame(),
        open_backend=fake_open,
        load_seat=lambda path, sid: _seat(device_id=sid),
    )
    assert code == 0
    assert opened == []
    out = capsys.readouterr().out
    assert "DRY-RUN" in out
    assert "tap" in out


def test_tap_injects_action_and_closes_backend():
    backend = FakeBackend()

    code = seat_ctl.main(
        ["--seat", "seat1", "tap", "540", "1110"],
        fetch=lambda url, seat: FakeFrame(),
        open_backend=lambda seat: backend,
        load_seat=lambda path, sid: _seat(device_id=sid),
    )
    assert code == 0
    assert len(backend.actions) == 1
    assert isinstance(backend.actions[0], Tap)
    assert backend.closed is True


def test_unknown_seat_is_rejected(capsys):
    def fail_load(path, sid):
        raise KeyError(sid)

    code = seat_ctl.main(
        ["--seat", "nope", "tap", "1", "2"],
        fetch=lambda url, seat: FakeFrame(),
        open_backend=lambda seat: FakeBackend(),
        load_seat=fail_load,
    )
    assert code == 2
    assert "nope" in capsys.readouterr().err


def test_verify_change_fails_when_frame_unchanged(capsys):
    backend = FakeBackend()
    code = seat_ctl.main(
        ["--seat", "seat1", "--verify-change", "--settle", "0", "tap", "540", "1110"],
        fetch=lambda url, seat: FakeFrame(jpeg=b"same"),
        open_backend=lambda seat: backend,
        load_seat=lambda path, sid: _seat(device_id=sid),
    )
    assert code == 1
    assert "CHANGE no" in capsys.readouterr().out


def test_verify_change_passes_when_frame_changes(capsys):
    backend = FakeBackend()
    calls = {"n": 0}

    def fetch(url, seat):
        calls["n"] += 1
        return FakeFrame(jpeg=b"a" if calls["n"] == 1 else b"b")

    code = seat_ctl.main(
        ["--seat", "seat1", "--verify-change", "--settle", "0", "tap", "540", "1110"],
        fetch=fetch,
        open_backend=lambda seat: backend,
        load_seat=lambda path, sid: _seat(device_id=sid),
    )
    assert code == 0
    assert "CHANGE yes" in capsys.readouterr().out
