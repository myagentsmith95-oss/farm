"""Serial protocol v1: golden vectors and the ESP32 adapter, without hardware."""

import json
import sys
import time
import types
from collections import deque
from pathlib import Path

import pytest

from farm.adapters import esp32_serial
from farm.adapters.esp32_serial import (
    Esp32SerialBackend,
    decode_reply,
    encode_command,
    open_esp32_no_reset,
)
from farm.contracts.actions import TEXT_CHARSET, TEXT_MAX_CHARS, Key, Swipe, Tap, Text
from farm.contracts.errors import InputError, UnsupportedAction
from farm.testing.fake_serial import FakeEsp32Serial
from tests.contracts.input_backend_suite import InputBackendContract

VECTORS = json.loads(
    (
        Path(__file__).resolve().parents[2] / "protocol" / "serial_vectors.json"
    ).read_text(encoding="utf-8")
)
CASES = VECTORS["cases"]


def make_backend():
    serial = FakeEsp32Serial()
    return serial, Esp32SerialBackend(serial, width=494, height=1019, timeout_s=0.05)


class ResponsiveSerial(FakeEsp32Serial):
    """Firmware-shaped replies; can miss the first N PINGs (cold boot)."""

    def __init__(self, pings_before_ready: int = 0) -> None:
        super().__init__()
        self.pings = 0
        self.pings_before_ready = pings_before_ready

    def write(self, data: bytes) -> int:
        result = super().write(data)
        if data == b"PING\n":
            self.pings += 1
            if self.pings > self.pings_before_ready:
                self.feed("READY")
        elif data == b"VERSION\n":
            self.feed("OK touch-fw-3.4-pinch serial_v1")
        elif data.startswith(b"RES "):
            self.feed("OK")
        elif (
            data.startswith(b"TAP")
            or data.startswith(b"SWIPE")
            or data.startswith(b"PINCH")
            or data.startswith(b"KEY ")
            or data.startswith(b"TEXT ")
        ):
            self.feed("DONE")
        return result


class VersionSerial(FakeEsp32Serial):
    """Answers PING and VERSION with a configurable identity banner."""

    def __init__(self, reply: str = "OK touch-fw-3.4-pinch serial_v1") -> None:
        super().__init__()
        self.reply = reply

    def write(self, data: bytes) -> int:
        result = super().write(data)
        if data == b"PING\n":
            self.feed("READY")
        elif data == b"VERSION\n" and self.reply:
            self.feed(self.reply)
        return result


class RebootingSerial(FakeEsp32Serial):
    def write(self, data: bytes) -> int:
        result = super().write(data)
        if data == b"PING\n":
            self.feed("BOOT touch-fw-2")
            self.feed("READY")
        elif data == b"VERSION\n":
            self.feed("OK touch-fw-3.4-pinch serial_v1")
        elif data.startswith(b"RES "):
            self.feed("OK")
        return result


class DelayedDoneSerial(FakeEsp32Serial):
    def __init__(self, delay_s: float) -> None:
        super().__init__()
        self.delay_s = delay_s
        self.wrote_at: float | None = None
        self.delivered = False

    def write(self, data: bytes) -> int:
        result = super().write(data)
        self.wrote_at = time.monotonic()
        return result

    def readline(self) -> bytes:
        if (
            not self.delivered
            and self.wrote_at is not None
            and time.monotonic() - self.wrote_at >= self.delay_s
        ):
            self.delivered = True
            return b"DONE\n"
        return b""


class ChoppedSerial(FakeEsp32Serial):
    """Returns partial lines, like a pyserial read that hits its own timeout."""

    def __init__(self, chunks: list[bytes]) -> None:
        super().__init__()
        self.chunks = deque(chunks)

    def readline(self) -> bytes:
        return self.chunks.popleft() if self.chunks else b""


def test_vectors_are_well_formed():
    assert VECTORS["protocol"] == "serial_v1"
    ids = [case["id"] for case in CASES]
    assert len(ids) == len(set(ids)) == 58
    for case in CASES:
        assert {"id", "res", "command", "host", "board"} <= set(case)
        if case["host"] is None:
            assert case["id"] == "boot_banner"
        else:
            assert case["host"] == case["command"].get("line", case["host"])


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["host"] is not None], ids=lambda c: c["id"]
)
def test_encoder_matches_every_host_vector(case):
    assert encode_command(case["command"]) == case["host"]


@pytest.mark.parametrize(
    "line, kind",
    [
        ("READY", "READY"),
        ("OK", "OK"),
        ("DONE", "DONE"),
        ("ERR bad resolution", "ERR"),
        ("ERR out of range", "ERR"),
        ("ERR unknown command", "ERR"),
        ("ERR line too long", "ERR"),
        ("ERR", "ERR"),
        ("BOOT touch-fw-2", "BOOT"),
        ("# RECV: PING", "LOG"),
        ("", None),
    ],
)
def test_decode_reply(line, kind):
    assert decode_reply(line) == kind


def test_handshake_and_resolution_use_lockstep_replies():
    serial = VersionSerial()
    backend = Esp32SerialBackend(serial, width=494, height=1019, timeout_s=0.05)
    backend.handshake()
    assert serial.sent == [b"PING\n", b"VERSION\n"]
    assert backend.firmware_version == "touch-fw-3.4-pinch"
    assert backend.protocol_version == "serial_v1"
    assert backend.version_mismatch is None

    serial.feed("OK")
    backend.sync_resolution()
    assert serial.sent[-1] == b"RES 494 1019\n"


def test_handshake_records_version_mismatch_without_failing_by_default():
    serial = VersionSerial("OK touch-fw-2 serial_v1")
    backend = Esp32SerialBackend(serial, width=494, height=1019, timeout_s=0.05)
    backend.handshake()
    assert "touch-fw-2" in backend.version_mismatch


def test_handshake_strict_version_rejects_mismatch():
    serial = VersionSerial("OK touch-fw-2 serial_v1")
    backend = Esp32SerialBackend(
        serial, width=494, height=1019, timeout_s=0.05, strict_version=True
    )
    with pytest.raises(InputError, match="version"):
        backend.handshake()


def test_handshake_records_missing_version_reply():
    serial = VersionSerial("")
    backend = Esp32SerialBackend(serial, width=494, height=1019, timeout_s=0.02)
    backend.handshake()
    assert "no VERSION reply" in backend.version_mismatch


def test_perform_tap_converts_normalized_coordinates_and_blocks_until_done():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.perform(Tap(x=0.5, y=0.5))
    assert serial.sent == [b"TAP 247 510\n"]


def test_perform_swipe_converts_all_four_coordinates():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.perform(Swipe(x1=0, y1=1, x2=1, y2=0, duration_ms=250))
    assert serial.sent == [b"SWIPE 0 1019 494 0 250\n"]


def test_touch_compensation_maps_edge_into_alive_band():
    from farm.adapters.esp32_serial import Esp32SerialBackend
    from farm.contracts.actions import Tap
    from farm.testing.fake_serial import FakeEsp32Serial

    comp = {
        "display_w": 1080.0,
        "display_h": 2220.0,
        "x_translate": -1563.0,
        "x_scale": 0.128448,
        "y_translate": 0.0,
        "y_scale": 0.067749,
    }
    serial = FakeEsp32Serial()
    backend = Esp32SerialBackend(
        serial, width=494, height=1080, timeout_s=0.05, touch_comp=comp
    )
    serial.feed("DONE")
    # Crop x=60/494 (norm 0.1215) is dead uncompensated; compensated -> 199.
    backend.perform(Tap(x=60 / 494, y=1040 / 1080))
    assert serial.sent == [b"TAP 199 1040\n"]


def test_pinch_encodes_center_spread_duration():

    assert (
        encode_command({"name": "pinch", "x": 199, "y": 105, "spread": 80, "ms": 500})
        == "PINCH 199 105 80 500"
    )


def test_pinch_performs_compensated_center_with_raw_spread():
    from farm.adapters.esp32_serial import Esp32SerialBackend
    from farm.contracts.actions import Pinch
    from farm.testing.fake_serial import FakeEsp32Serial

    comp = {
        "display_w": 1080.0,
        "display_h": 2220.0,
        "x_translate": -1563.0,
        "x_scale": 0.128448,
        "y_translate": 0.0,
        "y_scale": 0.067749,
    }
    serial = FakeEsp32Serial()
    backend = Esp32SerialBackend(
        serial, width=494, height=1080, timeout_s=0.05, touch_comp=comp
    )
    serial.feed("DONE")
    backend.perform(Pinch(x=0.5, y=0.5, spread=80 / 494, duration_ms=600))
    assert serial.sent == [b"PINCH 247 540 80 600\n"]


def test_pinch_rejects_off_screen_fingers_before_sending():
    from farm.contracts.actions import Pinch

    serial, plain = make_backend()
    with pytest.raises(ValueError, match="on screen"):
        plain.perform(Pinch(x=0.02, y=0.5, spread=80 / 494, duration_ms=600))
    with pytest.raises(ValueError, match="spread"):
        plain.perform(Pinch(x=0.5, y=0.5, spread=2 / 494, duration_ms=600))
    assert serial.sent == []


def test_swipe_below_firmware_minimum_is_rejected_before_sending():
    serial, backend = make_backend()
    with pytest.raises(ValueError):
        backend.perform(Swipe(x1=0, y1=0, x2=1, y2=1, duration_ms=15))
    assert serial.sent == []


def test_supports_covers_keys_and_text_except_app_switch():
    _, backend = make_backend()
    assert backend.supports(Tap(x=0.5, y=0.5)) is True
    assert backend.supports(Swipe(x1=0, y1=0, x2=1, y2=1, duration_ms=250)) is True
    for code in ("HOME", "BACK", "ENTER", "DEL"):
        assert backend.supports(Key(code=code)) is True
    assert backend.supports(Key(code="APP_SWITCH")) is False
    assert backend.supports(Text(value="hi")) is True


def test_unsupported_action_raises_without_sending():
    serial, backend = make_backend()
    with pytest.raises(UnsupportedAction):
        backend.perform(Key(code="APP_SWITCH"))
    assert serial.sent == []


def test_perform_key_sends_exact_key_line():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.perform(Key(code="HOME"))
    assert serial.sent == [b"KEY HOME\n"]


def test_key_count_defaults_to_one_and_validates_range():
    assert Key(code="DEL").count == 1
    with pytest.raises(Exception):
        Key(code="DEL", count=0)
    with pytest.raises(Exception):
        Key(code="DEL", count=33)


def test_perform_key_with_count_sends_counted_line():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.perform(Key(code="DEL", count=5))
    assert serial.sent == [b"KEY DEL 5\n"]


def test_encoder_omits_count_one_but_includes_count_five():
    assert encode_command({"name": "key", "code": "DEL"}) == "KEY DEL"
    assert encode_command({"name": "key", "code": "DEL", "count": 1}) == "KEY DEL"
    assert encode_command({"name": "key", "code": "DEL", "count": 5}) == "KEY DEL 5"


def test_perform_text_sends_exact_text_line():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.perform(Text(value="hello"))
    assert serial.sent == [b"TEXT hello\n"]


def test_perform_text_allows_spaces_and_supported_punctuation():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.perform(Text(value="hello world, ok."))
    assert serial.sent == [b"TEXT hello world, ok.\n"]


def test_perform_text_rejects_unsupported_characters():
    serial, backend = make_backend()
    with pytest.raises(ValueError, match="charset"):
        backend.perform(Text(value="bad@char"))
    assert serial.sent == []


@pytest.mark.parametrize("value", ["a\nb", "a\rb"])
def test_perform_text_rejects_newlines(value):
    serial, backend = make_backend()
    with pytest.raises(ValueError, match="CR/LF"):
        backend.perform(Text(value=value))
    assert serial.sent == []


def test_perform_text_rejects_overlong_payload():
    serial, backend = make_backend()
    with pytest.raises(ValueError, match="91"):
        backend.perform(Text(value="a" * 92))
    assert serial.sent == []


def test_encode_command_rejects_newline_at_protocol_boundary():
    with pytest.raises(ValueError, match="CR/LF"):
        encode_command({"name": "raw", "line": "PING\nREADY"})


@pytest.mark.parametrize("count", [None, "abc", 0, 33])
def test_encode_key_rejects_bad_count(count):
    with pytest.raises(ValueError, match="count"):
        encode_command({"name": "key", "code": "DEL", "count": count})


def test_text_constants_match_firmware_charset_and_line_budget():
    assert set("abcXYZ019 -=,.") <= TEXT_CHARSET
    assert "@" not in TEXT_CHARSET
    assert TEXT_MAX_CHARS == 91  # "TEXT " + 91 = MAX_LINE 96


def test_firmware_text_parser_accepts_the_rest_of_the_line():
    source = (
        Path(__file__).resolve().parents[2]
        / "firmware"
        / "esp32_seat"
        / "hil_touch_updated.ino"
    ).read_text(encoding="utf-8")
    assert 'sscanf(c, "TEXT %95s"' not in source
    assert 'strncmp(c, "TEXT ", 5) == 0' in source


def test_line_buffer_is_capped_and_flags_rehandshake():
    serial, backend = make_backend()
    serial.feed("X" * 200)
    with pytest.raises(InputError, match="160"):
        backend.perform(Tap(x=0, y=0))
    assert backend.needs_rehandshake is True


def test_error_reply_becomes_input_error():
    serial, backend = make_backend()
    serial.feed("ERR out of range")
    with pytest.raises(InputError, match="out of range"):
        backend.perform(Tap(x=0, y=0))


def test_unexpected_boot_is_reported_and_flagged():
    serial, backend = make_backend()
    serial.feed("BOOT touch-fw-2")
    with pytest.raises(InputError, match="reset"):
        backend.perform(Tap(x=0, y=0))
    assert backend.needs_rehandshake is True


def test_missing_reply_times_out_as_input_error():
    _, backend = make_backend()
    with pytest.raises(InputError, match="timeout"):
        backend.perform(Tap(x=0, y=0))


def test_perform_after_close_raises_input_error():
    serial, backend = make_backend()
    backend.close()
    with pytest.raises(InputError):
        backend.perform(Tap(x=0, y=0))
    assert serial.sent == []


def test_open_sequence_preconfigures_then_opens_with_rts_first(monkeypatch):
    calls = []
    monkeypatch.setattr(
        esp32_serial,
        "_preconfigure_port",
        lambda port: calls.append(("preconfigure", port)),
    )

    def fake_open(port, baud, timeout):
        calls.append(("open", port, baud, timeout))
        return object()

    monkeypatch.setattr(esp32_serial, "_open_pyserial", fake_open)
    result = open_esp32_no_reset("/dev/serial/by-id/x", baud=115200, timeout=1)
    assert result is not None
    assert calls[0][0] == "preconfigure"
    assert calls[1] == ("open", "/dev/serial/by-id/x", 115200, 1)


def test_pyserial_open_drops_rts_before_dtr_and_drains_stale_input(monkeypatch):
    class FakeHandle:
        port = baudrate = timeout = dsrdtr = None

        def __init__(self):
            self.order = []

        @property
        def rts(self):
            return self._rts

        @rts.setter
        def rts(self, value):
            self.order.append("rts")
            self._rts = value

        @property
        def dtr(self):
            return self._dtr

        @dtr.setter
        def dtr(self, value):
            self.order.append("dtr")
            self._dtr = value

        def open(self):
            self.order.append("open")

        def reset_input_buffer(self):
            self.order.append("drain")

    handle = FakeHandle()
    monkeypatch.setitem(
        sys.modules, "serial", types.SimpleNamespace(Serial=lambda: handle)
    )
    result = esp32_serial._open_pyserial("/dev/x", 115200, 1.0)
    assert result is handle
    assert handle.dsrdtr is False
    assert handle.order == ["open", "rts", "dtr", "drain"]


class TestEsp32SerialContract(InputBackendContract):
    def make_backend(self):
        return Esp32SerialBackend(
            ResponsiveSerial(), width=494, height=1019, timeout_s=0.05
        )


def test_sync_resolution_updates_the_coordinate_space():
    serial, backend = make_backend()
    serial.feed("OK")
    backend.sync_resolution(800, 600)
    serial.feed("DONE")
    backend.perform(Tap(x=1, y=1))
    assert serial.sent == [b"RES 800 600\n", b"TAP 800 600\n"]


def test_handshake_repings_until_ready():
    serial = ResponsiveSerial(pings_before_ready=2)
    backend = Esp32SerialBackend(serial, 494, 1019, timeout_s=1.5)
    backend.handshake()
    assert serial.pings == 3


def test_handshake_after_boot_restores_the_coordinate_space():
    serial = RebootingSerial()
    backend = Esp32SerialBackend(serial, 494, 1019, timeout_s=0.2)
    backend.handshake()
    assert backend.needs_rehandshake is False
    assert serial.sent == [b"PING\n", b"RES 494 1019\n", b"VERSION\n"]


def test_long_swipe_gets_an_extended_deadline():
    serial = DelayedDoneSerial(0.2)
    backend = Esp32SerialBackend(serial, 494, 1019, timeout_s=0.05)
    backend.perform(Swipe(x1=0, y1=0, x2=1, y2=1, duration_ms=500))


def test_swipe_duration_bounds_are_enforced_host_side():
    serial, backend = make_backend()
    swipe = Swipe(x1=0, y1=0, x2=1, y2=1, duration_ms=250)
    with pytest.raises(ValueError):
        backend.perform(swipe.model_copy(update={"duration_ms": 15}))
    with pytest.raises(ValueError):
        backend.perform(swipe.model_copy(update={"duration_ms": 10001}))
    assert serial.sent == []


def test_timeout_flags_rehandshake_and_refuses_next_send():
    serial, backend = make_backend()
    with pytest.raises(InputError, match="timeout"):
        backend.perform(Tap(x=0, y=0))
    assert backend.needs_rehandshake is True
    with pytest.raises(InputError, match="rehandshake"):
        backend.perform(Tap(x=0, y=0))
    assert len(serial.sent) == 1


def test_recover_rehandshakes_and_resyncs():
    serial = ResponsiveSerial()
    backend = Esp32SerialBackend(serial, 494, 1019, timeout_s=0.05)
    backend.needs_rehandshake = True
    backend.recover()
    assert backend.needs_rehandshake is False
    assert serial.sent == [b"PING\n", b"VERSION\n", b"RES 494 1019\n"]


def test_partial_lines_are_assembled_until_lf():
    serial = ChoppedSerial([b"DO", b"NE\n"])
    backend = Esp32SerialBackend(serial, 494, 1019, timeout_s=0.05)
    backend.perform(Tap(x=0, y=0))


def test_bare_err_is_an_error_reply():
    assert decode_reply("ERR") == "ERR"


def test_encoder_covers_heartbeat_stop_and_path():
    assert encode_command({"name": "hb"}) == "HB"
    assert encode_command({"name": "stop"}) == "STOP"
    assert (
        encode_command(
            {
                "name": "path",
                "x1": 247,
                "y1": 950,
                "x2": 247,
                "y2": 400,
                "ms": 400,
                "hold": 600,
            }
        )
        == "PATH 247 950 247 400 400 600"
    )


def test_heartbeat_expects_ok():
    serial, backend = make_backend()
    serial.feed("OK")
    backend.heartbeat()
    assert serial.sent == [b"HB\n"]


def test_stop_releases_contacts_and_blocks_until_done():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.stop()
    assert serial.sent == [b"STOP\n"]


def test_run_path_converts_coordinates_and_holds_at_end():
    serial, backend = make_backend()
    serial.feed("DONE")
    backend.run_path(x1=0.5, y1=0.9, x2=0.5, y2=0.4, duration_ms=400, hold_ms=600)
    assert serial.sent == [b"PATH 247 917 247 408 400 600\n"]


def test_run_path_applies_touch_comp_like_swipe():
    from farm.adapters.esp32_serial import Esp32SerialBackend
    from farm.testing.fake_serial import FakeEsp32Serial

    comp = {
        "display_w": 1080.0,
        "display_h": 2220.0,
        "x_translate": -1563.0,
        "x_scale": 0.128448,
        "y_translate": 0.0,
        "y_scale": 0.067749,
    }
    serial = FakeEsp32Serial()
    backend = Esp32SerialBackend(
        serial, width=494, height=1080, timeout_s=0.05, touch_comp=comp
    )
    serial.feed("DONE")
    backend.run_path(x1=0.12, y1=0.96, x2=0.12, y2=0.5, duration_ms=400, hold_ms=600)
    serial2 = FakeEsp32Serial()
    backend2 = Esp32SerialBackend(
        serial2, width=494, height=1080, timeout_s=0.05, touch_comp=comp
    )
    serial2.feed("DONE")
    backend2.perform(Swipe(x1=0.12, y1=0.96, x2=0.12, y2=0.5, duration_ms=400))
    path_coords = serial.sent[0].decode().split()[1:5]
    swipe_coords = serial2.sent[0].decode().split()[1:5]
    assert path_coords == swipe_coords


def test_run_path_rejects_bad_gesture_bounds():
    serial, backend = make_backend()
    with pytest.raises(ValueError):
        backend.run_path(x1=0, y1=0, x2=1, y2=1, duration_ms=5, hold_ms=100)
    with pytest.raises(ValueError):
        backend.run_path(x1=0, y1=0, x2=1, y2=1, duration_ms=400, hold_ms=6000)
    with pytest.raises(ValueError):
        backend.run_path(x1=0, y1=0, x2=1, y2=1, duration_ms=400, hold_ms=-1)
    assert serial.sent == []


def test_stop_after_close_raises_input_error():
    serial, backend = make_backend()
    backend.close()
    with pytest.raises(InputError):
        backend.stop()
    assert serial.sent == []


class EchoSerial(FakeEsp32Serial):
    """Mirrors the firmware's `# RECV:` echo before answering, like hardware."""

    def write(self, data: bytes) -> int:
        result = super().write(data)
        line = data.decode("ascii").rstrip("\n")
        self.feed(f"# RECV: {line}")
        if line.startswith("TEXT "):
            self.feed("DONE")
        return result


@pytest.mark.parametrize("size", [82, 83, 91])
def test_long_text_survives_the_boards_recv_echo(size):
    serial, backend = EchoSerial(), None
    backend = Esp32SerialBackend(serial, width=494, height=1019, timeout_s=0.5)
    backend.perform(Text(value="a" * size))
    assert serial.sent == [f"TEXT {'a' * size}\n".encode("ascii")]
    assert backend.needs_rehandshake is False


def test_split_line_arrival_still_assembles_before_cap_check():
    serial = FakeEsp32Serial()
    backend = Esp32SerialBackend(serial, width=494, height=1019, timeout_s=0.5)
    line = b"# RECV: TEXT " + b"a" * 91 + b"\n"
    serial._inbound = deque([line[:60], line[60:]])
    assert backend._next_line() == f"# RECV: TEXT {'a' * 91}"
