"""Diagnostic helpers: classify failures, enforce topology, recover a hung board."""

from collections import deque

from tools.diagnose_topology import (
    check_hid_attach,
    classify_capture_problem,
    classify_tap,
    force_reset,
    missing_expected,
)


def test_capture_problem_classification():
    assert classify_capture_problem("CaptureError: cannot open /dev/video0") == "BUSY"
    assert classify_capture_problem("StaleFrame: no HDMI signal") == "NO_SIGNAL"
    assert classify_capture_problem("StaleFrame: no active area") == "BLACK"
    assert classify_capture_problem("CaptureError: capture read failed") == "ERROR"


class FakeSerial:
    def __init__(self, lines):
        self.lines = deque(lines)
        self.written = []
        self.rts = None
        self.dtr = None

    def write(self, data):
        self.written.append(data)

    def readline(self):
        return self.lines.popleft() if self.lines else b""


def test_force_reset_watches_for_boot_and_ready():
    serial = FakeSerial([b"BOOT touch-fw-2\n", b"READY\n"])
    boot, ready, pings, res_ok = force_reset(serial, wait_s=0.15)
    assert boot is True and ready is True and pings >= 1
    assert serial.written[0] == b"PING\n"
    assert serial.dtr is False and serial.rts is False
    assert res_ok is False


def test_force_reset_resends_res_when_resolution_known():
    serial = FakeSerial([b"BOOT touch-fw-2\n", b"READY\n", b"OK\n"])
    boot, ready, pings, res_ok = force_reset(serial, wait_s=0.2, resolution=(494, 1019))
    assert boot and ready and res_ok
    assert b"RES 494 1019\n" in serial.written
    assert serial.written.index(b"RES 494 1019\n") > serial.written.index(b"PING\n")


def test_missing_expected_reports_vanished_devices():
    expected = {"esp32": ["board-a", "board-b"], "cards": ["card-a", "card-b"]}
    current = {"esp32": ["board-a"], "cards": ["card-a"]}
    assert missing_expected(expected, current) == ["board-b", "card-b"]


def test_missing_expected_is_empty_when_all_present():
    expected = {"esp32": ["board-a"], "cards": ["card-a"]}
    current = {"esp32": ["board-a", "board-b"], "cards": ["card-a"]}
    assert missing_expected(expected, current) == []


def test_classify_tap():
    assert classify_tap("DONE") == "DONE"
    assert classify_tap("ERR usb send failed") == "ERR"
    assert classify_tap("") == "OTHER"


def test_hid_attach_check_swipes_up_then_down():
    serial = FakeSerial([b"DONE\n", b"DONE\n"])
    assert check_hid_attach(serial, 494, 1019, wait_s=0.2) is True
    up, down = serial.written
    assert up.decode().startswith("SWIPE 247 ")
    assert down.decode().startswith("SWIPE 247 ")
    # up goes from the lower part of the screen to the upper part; down reverses
    y_up1, y_up2 = int(up.decode().split()[2]), int(up.decode().split()[4])
    y_down1, y_down2 = int(down.decode().split()[2]), int(down.decode().split()[4])
    assert y_up1 > y_up2
    assert y_down1 < y_down2


def test_hid_attach_check_reports_missing_gadget_on_first_swipe():
    serial = FakeSerial([b"ERR usb send failed\n"])
    assert check_hid_attach(serial, 494, 1019, wait_s=0.2) is False
    assert len(serial.written) == 1


def test_hid_attach_check_reports_missing_gadget_on_second_swipe():
    serial = FakeSerial([b"DONE\n", b"ERR usb send failed\n"])
    assert check_hid_attach(serial, 494, 1019, wait_s=0.2) is False
    assert len(serial.written) == 2


def _frame_with_area(area):
    import cv2
    import numpy as np

    from farm.contracts.frame import Frame, FrameSource

    img = np.full((8, 8, 3), 9, dtype=np.uint8)
    return Frame(
        width=64,
        height=64,
        captured_ns=1,
        source=FrameSource.UVC,
        data=cv2.imencode(".jpg", img)[1].tobytes(),
        area=area,
    )


def test_probe_card_via_console_reports_active_on_stable_crop():
    from tools.diagnose_topology import probe_card_via_console

    calls = []

    def fetch(base_url, seat):
        calls.append(seat)
        return _frame_with_area((713, 0, 1206, 1079))

    state, area, detail = probe_card_via_console("http://x", "s1", 3, 0.0, fetch=fetch)
    assert state == "ACTIVE"
    assert area == (713, 0, 1206, 1079)
    assert detail == ""
    assert calls == ["s1", "s1", "s1"]


def test_probe_card_via_console_reports_unstable_on_jitter():
    from tools.diagnose_topology import probe_card_via_console

    areas = [(713, 0, 1206, 1079), (800, 100, 1100, 900), (0, 0, 100, 100)]

    def fetch(base_url, seat):
        return _frame_with_area(areas.pop(0))

    state, area, detail = probe_card_via_console("http://x", "s1", 3, 0.0, fetch=fetch)
    assert state == "UNSTABLE"
    assert detail == "crop did not stabilise"


def test_probe_card_via_console_maps_server_reason_to_state():
    from farm.contracts.errors import StaleFrame
    from tools.diagnose_topology import probe_card_via_console

    def dark(reason):
        def fetch(base_url, seat):
            raise StaleFrame(reason)

        return fetch

    state, area, detail = probe_card_via_console(
        "http://x", "s1", 3, 0.0, fetch=dark("no HDMI signal")
    )
    assert (state, area) == ("NO_SIGNAL", None)
    assert "HDMI" in detail
    state, area, detail = probe_card_via_console(
        "http://x", "s1", 3, 0.0, fetch=dark("no active area")
    )
    assert state == "BLACK"


def test_probe_card_via_console_swallows_mid_sample_gaps():
    from farm.contracts.errors import StaleFrame
    from tools.diagnose_topology import probe_card_via_console

    calls = []

    def fetch(base_url, seat):
        calls.append(1)
        if len(calls) == 2:
            raise StaleFrame("no HDMI signal")
        return _frame_with_area((713, 0, 1206, 1079))

    state, area, detail = probe_card_via_console("http://x", "s1", 3, 0.0, fetch=fetch)
    assert state == "ACTIVE"
    assert area == (713, 0, 1206, 1079)


def test_handshake_and_res_syncs_coordinate_space():
    from tools.diagnose_topology import handshake_and_res

    serial = FakeSerial([b"READY\n", b"OK\n"])
    assert handshake_and_res(serial, 494, 1019) is True
    assert serial.written == [b"PING\n", b"RES 494 1019\n"]


def test_handshake_and_res_refuses_on_boot():
    from tools.diagnose_topology import handshake_and_res

    serial = FakeSerial([b"BOOT touch-fw-3.4-pinch\n", b"READY\n", b"OK\n"])
    assert handshake_and_res(serial, 494, 1019) is False


def test_handshake_and_res_times_out_without_ready():
    from tools.diagnose_topology import handshake_and_res

    serial = FakeSerial([])
    assert handshake_and_res(serial, 494, 1019, wait_s=0.05) is False


def test_tap_then_type_waits_for_focus_before_typing():
    import time

    from tools.diagnose_topology import tap_then_type

    serial = FakeSerial([b"DONE\n", b"DONE\n"])
    started = time.monotonic()
    assert tap_then_type(serial, 100, 200, "hi", settle_s=0.15) is True
    elapsed = time.monotonic() - started
    assert serial.written == [b"TAP 100 200\n", b"TEXT hi\n"]
    assert elapsed >= 0.15
