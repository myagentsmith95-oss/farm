"""ESP32-S3 serial adapter: protocol v1 over the UART0 USB-serial bridge.

The real transport is pyserial; pyserial is imported lazily so this module can
be tested without the library or hardware. Third-party I/O stays in adapters.
See protocol/serial_v1.md and protocol/serial_vectors.json.
"""

import os
import termios
import time
from collections.abc import Mapping
from typing import Any, NoReturn, Protocol, cast, runtime_checkable

from farm.contracts.actions import (
    TEXT_CHARSET,
    TEXT_MAX_CHARS,
    Key,
    Pinch,
    Swipe,
    Tap,
    Text,
)
from farm.contracts.errors import InputError, UnsupportedAction
from farm.contracts.models import InputMode

_BAUD = 115200
_MIN_SWIPE_MS = 16
_MAX_SWIPE_MS = 10000
_MAX_LINE_CHARS = 96  # host→board command budget; the send side enforces it
# Longest legitimate board→host line: the `# RECV: ` echo of a max-length
# command (8 + 96). Inbound lines are capped here, not at 96: a TEXT payload
# of 83..91 chars is valid, but its echo would trip a 96-char receive cap.
_MAX_REPLY_CHARS = 160
_EXPECTED_FW = "touch-fw-3.4-pinch"
_EXPECTED_PROTO = "serial_v1"
_PING_INTERVAL_S = 0.5
_POLL_S = 0.002
_KEY_CODES = frozenset({"HOME", "BACK", "ENTER", "DEL"})


def _supported_action(action: object) -> bool:
    """Key/Text need composite firmware; APP_SWITCH stays a touch macro (D-7)."""
    if isinstance(action, (Tap, Swipe, Pinch, Text)):
        return True
    if isinstance(action, Key):
        return str(action.code) in _KEY_CODES
    return False


@runtime_checkable
class SerialLike(Protocol):
    def write(self, data: bytes) -> int: ...

    def readline(self) -> bytes: ...

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None: ...


def encode_command(command: Mapping[str, Any]) -> str:
    """Encode one command as exactly one protocol line, rejecting CR/LF."""
    line = _encode_unchecked(command)
    # A CR/LF in a payload would inject a second command and desynchronise
    # every later reply (F2 of review v5). This is the protocol boundary.
    if "\n" in line or "\r" in line:
        raise ValueError("protocol line must not contain CR/LF")
    return line


def _encode_unchecked(command: Mapping[str, Any]) -> str:
    """Encode one structured command without the one-line invariant."""
    name = command["name"]
    if name == "ping":
        return "PING"
    if name == "res":
        return f"RES {int(command['w'])} {int(command['h'])}"
    if name == "tap":
        parts = ["TAP", str(int(command["x"])), str(int(command["y"]))]
        hold = command.get("hold_ms")
        if hold is not None:
            parts.append(str(int(hold)))
        return " ".join(parts)
    if name == "swipe":
        return "SWIPE " + " ".join(
            str(int(command[key])) for key in ("x1", "y1", "x2", "y2", "ms")
        )
    if name == "key":
        raw_count = command.get("count", 1)
        if (
            isinstance(raw_count, bool)
            or (isinstance(raw_count, float))
            or (isinstance(raw_count, str) and not raw_count.isdigit())
        ):
            raise ValueError(f"KEY count must be an integer 1..32, got {raw_count!r}")
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            raise ValueError(f"KEY count must be an integer 1..32, got {raw_count!r}")
        if not 1 <= count <= 32:
            raise ValueError(f"KEY count must be 1..32, got {count}")
        if count == 1:
            return f"KEY {command['code']}"
        return f"KEY {command['code']} {count}"
    if name == "text":
        return f"TEXT {command['value']}"
    if name == "hb":
        return "HB"
    if name == "stop":
        return "STOP"
    if name == "path":
        return "PATH " + " ".join(
            str(int(command[key])) for key in ("x1", "y1", "x2", "y2", "ms", "hold")
        )
    if name == "pinch":
        return "PINCH " + " ".join(
            str(int(command[key])) for key in ("x", "y", "spread", "ms")
        )
    if name == "raw":
        return str(command["line"])
    if name == "boot":
        raise ValueError("BOOT is board-initiated, not a host command")
    raise ValueError(f"unknown command name: {name!r}")


def parse_version_reply(line: str) -> tuple[str, str] | None:
    """Parse `OK <firmware> <protocol>`. Kept separate from decode_reply kinds."""
    parts = line.split()
    if len(parts) == 3 and parts[0] == "OK":
        return parts[1], parts[2]
    return None


def decode_reply(line: str) -> str | None:
    """Classify one board line: READY, OK, DONE, ERR, BOOT, LOG or OTHER."""
    if not line:
        return None
    if line in ("READY", "OK", "DONE"):
        return line
    if line == "ERR" or line.startswith("ERR "):
        return "ERR"
    if line.startswith("BOOT "):
        return "BOOT"
    if line.startswith("#"):
        return "LOG"
    return "OTHER"


def _to_pixels(normalized: float, size: int) -> int:
    """Normalized 0..1 to crop pixels 0..size (half-up, clamped).

    Normalized 1.0 maps to `size`, one past the last pixel index; the
    firmware clamps it into the digitizer range, so this is harmless.
    """
    return max(0, min(size, int(normalized * size + 0.5)))


class Esp32SerialBackend:
    """InputBackend for one seat. One port open per session; strict lockstep.

    Single-caller assumption: no lock is taken, so the supervisor must not
    drive one backend from multiple threads. After a timeout or a BOOT banner
    the backend refuses work until `recover()` re-handshakes and re-sends RES.
    """

    mode = InputMode.HID

    def __init__(
        self,
        serial: SerialLike,
        width: int,
        height: int,
        timeout_s: float = 5.0,
        strict_version: bool = False,
        touch_comp: Mapping[str, float] | None = None,
    ) -> None:
        self._serial = serial
        self.width = width
        self.height = height
        self.timeout_s = timeout_s
        self.closed = False
        self.needs_rehandshake = False
        self._line_buffer = b""
        self.strict_version = strict_version
        self.firmware_version: str | None = None
        self.protocol_version: str | None = None
        self.version_mismatch: str | None = None
        # C124: optional per-seat external-viewport compensation. None means
        # identity (existing behavior). Keys: display_w/h, x/y_translate/scale
        # from `dumpsys input` for this seat's digitizer.
        self._touch_comp = dict(touch_comp) if touch_comp else None

    def _comp_x(self, px: int) -> int:
        if not self._touch_comp:
            return px
        from farm.calibration.geometry import compensate_board_x

        c = self._touch_comp
        return compensate_board_x(
            px,
            self.width,
            int(c["display_w"]),
            float(c["x_translate"]),
            float(c["x_scale"]),
        )

    def _comp_y(self, py: int) -> int:
        if not self._touch_comp:
            return py
        from farm.calibration.geometry import compensate_board_y

        c = self._touch_comp
        return compensate_board_y(
            py,
            self.height,
            int(c["display_h"]),
            float(c["y_translate"]),
            float(c["y_scale"]),
        )

    def supports(self, action: object) -> bool:
        return not self.closed and _supported_action(action)

    def perform(self, action: object) -> None:
        """Inject an action and block until the firmware answers DONE."""
        if self.closed:
            raise InputError("backend is closed")
        if self.needs_rehandshake:
            raise InputError("board rehandshake required before another action")
        if not self.supports(action):
            raise UnsupportedAction("action not supported by this HID backend")
        extra_s = 0.0
        if isinstance(action, Tap):
            command: dict[str, Any] = {
                "name": "tap",
                "x": self._comp_x(_to_pixels(action.x, self.width)),
                "y": self._comp_y(_to_pixels(action.y, self.height)),
            }
        elif isinstance(action, Swipe):
            if not _MIN_SWIPE_MS <= action.duration_ms <= _MAX_SWIPE_MS:
                raise ValueError(
                    f"swipe duration must be {_MIN_SWIPE_MS}..{_MAX_SWIPE_MS} ms"
                )
            # The board blocks for the whole gesture; the host deadline must
            # cover it or a late DONE would be consumed by the next command.
            extra_s = action.duration_ms / 1000.0
            command = {
                "name": "swipe",
                "x1": self._comp_x(_to_pixels(action.x1, self.width)),
                "y1": self._comp_y(_to_pixels(action.y1, self.height)),
                "x2": self._comp_x(_to_pixels(action.x2, self.width)),
                "y2": self._comp_y(_to_pixels(action.y2, self.height)),
                "ms": action.duration_ms,
            }
        elif isinstance(action, Pinch):
            if not _MIN_SWIPE_MS <= action.duration_ms <= _MAX_SWIPE_MS:
                raise ValueError(
                    f"pinch duration must be {_MIN_SWIPE_MS}..{_MAX_SWIPE_MS} ms"
                )
            # The board blocks for the whole gesture; the host deadline must
            # cover it or a late DONE would be consumed by the next command.
            extra_s = action.duration_ms / 1000.0
            cx = self._comp_x(_to_pixels(action.x, self.width))
            cy = self._comp_y(_to_pixels(action.y, self.height))
            spread_px = int(round(action.spread * self.width))
            if not 10 <= spread_px <= 1000:
                raise ValueError(
                    f"pinch spread must map to 10..1000 board px, got {spread_px}"
                )
            if not (0 <= cx - spread_px and cx + spread_px <= self.width):
                raise ValueError("pinch fingers must stay on screen")
            if not 0 <= cy <= self.height:
                raise ValueError("pinch center must stay on screen")
            command = {
                "name": "pinch",
                "x": cx,
                "y": cy,
                "spread": spread_px,
                "ms": action.duration_ms,
            }
        elif isinstance(action, Key):
            command = {"name": "key", "code": str(action.code), "count": action.count}
        elif isinstance(action, Text):
            if "\n" in action.value or "\r" in action.value:
                raise ValueError("protocol line must not contain CR/LF")
            if len(action.value) > TEXT_MAX_CHARS:
                raise ValueError(f"TEXT payload exceeds {TEXT_MAX_CHARS} characters")
            unsupported = set(action.value) - TEXT_CHARSET
            if unsupported:
                raise ValueError(
                    f"TEXT charset only; unsupported: {''.join(sorted(unsupported))!r}"
                )
            command = {"name": "text", "value": action.value}
        else:
            raise UnsupportedAction("action not supported by this HID backend")
        self._send_and_expect(encode_command(command), "DONE", extra_s=extra_s)

    def heartbeat(self) -> None:
        """Liveness check that also resets the board's contact watchdog."""
        if self.closed:
            raise InputError("backend is closed")
        if self.needs_rehandshake:
            raise InputError("board rehandshake required before another action")
        self._send_and_expect(encode_command({"name": "hb"}), "OK")

    def stop(self) -> None:
        """Release every contact now; the board answers DONE when released.

        STOP is for the stuck/idle case (e.g. after a recovery), not
        mid-gesture preemption: counted presses stay atomic by design (C74),
        and the lockstep host cannot have a second command in flight anyway.
        """
        if self.closed:
            raise InputError("backend is closed")
        if self.needs_rehandshake:
            raise InputError("board rehandshake required before another action")
        self._send_and_expect(encode_command({"name": "stop"}), "DONE")

    def run_path(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration_ms: int,
        hold_ms: int,
    ) -> None:
        """Swipe that holds the end point before lifting (e.g. recents)."""
        if self.closed:
            raise InputError("backend is closed")
        if self.needs_rehandshake:
            raise InputError("board rehandshake required before another action")
        if not _MIN_SWIPE_MS <= duration_ms <= _MAX_SWIPE_MS:
            raise ValueError(
                f"swipe duration must be {_MIN_SWIPE_MS}..{_MAX_SWIPE_MS} ms"
            )
        if not 0 <= hold_ms <= 5000:
            raise ValueError("hold must be 0..5000 ms")
        extra_s = (duration_ms + hold_ms) / 1000.0
        command = {
            "name": "path",
            "x1": self._comp_x(_to_pixels(x1, self.width)),
            "y1": self._comp_y(_to_pixels(y1, self.height)),
            "x2": self._comp_x(_to_pixels(x2, self.width)),
            "y2": self._comp_y(_to_pixels(y2, self.height)),
            "ms": duration_ms,
            "hold": hold_ms,
        }
        self._send_and_expect(encode_command(command), "DONE", extra_s=extra_s)

    def handshake(self) -> None:
        """Re-PING every 0.5 s until READY or the deadline.

        Stale input is drained once when the session opens, not here — a
        READY already queued must not be thrown away.
        """
        deadline = time.monotonic() + self.timeout_s
        next_ping = 0.0
        saw_boot = False
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_ping:
                self._serial.write(b"PING\n")
                next_ping = now + _PING_INTERVAL_S
            text = self._next_line()
            if text:
                kind = decode_reply(text)
                if kind == "READY":
                    if saw_boot:
                        # A restart resets the firmware's coordinate space to
                        # its defaults. Re-send RES before declaring the seat
                        # ready, or a direct caller gets misplaced touches.
                        self.sync_resolution()
                    self.needs_rehandshake = False
                    # Identify the firmware before trusting the seat. Default
                    # policy records a mismatch; strict mode refuses it (F3).
                    self._check_version()
                    return
                if kind == "BOOT":
                    saw_boot = True
                    self.needs_rehandshake = True
            else:
                time.sleep(_POLL_S)
        raise InputError("timeout waiting for READY")

    def _check_version(self) -> None:
        """Read the board's VERSION identity once per handshake.

        A mismatch is surfaced as `version_mismatch` for the supervisor to log;
        it raises only when this backend was constructed with strict_version.
        Strict mode is opt-in during staged rollouts, where one seat can still
        be on older firmware while another has already been flashed.
        """
        self._serial.write(b"VERSION\n")
        deadline = time.monotonic() + self.timeout_s
        reply: str | None = None
        while time.monotonic() < deadline:
            text = self._next_line()
            if text is None:
                time.sleep(_POLL_S)
                continue
            if text.startswith("BOOT "):
                self.needs_rehandshake = True
                self.version_mismatch = "board reset during VERSION check"
                if self.strict_version:
                    raise InputError(self.version_mismatch)
                return
            if text.startswith("#"):
                continue
            reply = text
            break

        if reply is None:
            self.version_mismatch = "no VERSION reply"
            if self.strict_version:
                raise InputError(self.version_mismatch)
            return

        parsed = parse_version_reply(reply)
        if parsed is None:
            self.version_mismatch = f"unexpected VERSION reply: {reply}"
            if self.strict_version:
                raise InputError(self.version_mismatch)
            return

        self.firmware_version, self.protocol_version = parsed
        expected = f"{_EXPECTED_FW} {_EXPECTED_PROTO}"
        if parsed != (_EXPECTED_FW, _EXPECTED_PROTO):
            self.version_mismatch = (
                f"version mismatch: got {parsed[0]} {parsed[1]}, expected {expected}"
            )
            if self.strict_version:
                raise InputError(self.version_mismatch)

    def sync_resolution(
        self, width: int | None = None, height: int | None = None
    ) -> None:
        w = self.width if width is None else width
        h = self.height if height is None else height
        self._send_and_expect(encode_command({"name": "res", "w": w, "h": h}), "OK")
        # The crop can change (rotation, re-detection); conversions must use
        # the size the board was last told about.
        self.width = w
        self.height = h

    def recover(self) -> None:
        """After a BOOT or timeout: drain, re-handshake and re-send RES.

        The firmware resets its coordinate space to its defaults on restart,
        so skipping the RES step would silently misplace every touch.
        """
        self._serial.reset_input_buffer()
        self._line_buffer = b""
        self.handshake()
        self.sync_resolution()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._serial.close()

    def _send_and_expect(self, line: str, expected: str, extra_s: float = 0.0) -> None:
        self._serial.write((line + "\n").encode("ascii"))
        deadline = time.monotonic() + self.timeout_s + extra_s
        while time.monotonic() < deadline:
            text = self._next_line()
            if text is None:
                time.sleep(_POLL_S)
                continue
            kind = decode_reply(text)
            if kind == expected:
                return
            if kind == "ERR":
                raise InputError(text[4:] or "unspecified error")
            if kind == "BOOT":
                self.needs_rehandshake = True
                raise InputError("board reset (BOOT banner received)")
        # A late reply must not be mistaken for the next command's answer.
        self._serial.reset_input_buffer()
        self._line_buffer = b""
        self.needs_rehandshake = True
        raise InputError(f"timeout waiting for {expected}")

    def _next_line(self) -> str | None:
        """Accumulate bytes until LF; pyserial can return partial lines.

        Complete lines are split off first; the length cap guards both a
        terminated over-long line and an unterminated remainder, sized for
        board lines (`_MAX_REPLY_CHARS`) rather than the 96-char command
        budget. A TEXT payload of 83..91 chars is valid and its `# RECV:`
        echo is longer than 96 chars, so a receive-side 96 cap would poison
        the session on legitimate input.
        """
        while True:
            raw = self._serial.readline()
            if not raw:
                return None
            self._line_buffer += raw
            if b"\n" in self._line_buffer:
                line, self._line_buffer = self._line_buffer.split(b"\n", 1)
                if len(line) > _MAX_REPLY_CHARS:
                    return self._drop_long_line()
                return line.decode("utf-8", errors="ignore").strip()
            if len(self._line_buffer) > _MAX_REPLY_CHARS:
                return self._drop_long_line()

    def _drop_long_line(self) -> "NoReturn":
        """Drop a streaming-without-LF (or absurdly long) line and stop work."""
        self._line_buffer = b""
        self.needs_rehandshake = True
        raise InputError(f"line exceeds {_MAX_REPLY_CHARS} chars")


def _preconfigure_port(port: str) -> None:
    """OS-level pre-open: set CLOCAL, clear HUPCL, so the real open cannot
    toggle the auto-reset transistors (architecture §6)."""
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[2] |= termios.CLOCAL
        attrs[2] &= ~termios.HUPCL
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
    finally:
        os.close(fd)
    time.sleep(0.05)


def _open_pyserial(port: str, baud: int, timeout: float) -> SerialLike:
    import serial  # type: ignore[import-untyped]  # lazy: runtime adapter dependency

    handle = serial.Serial()
    handle.port = port
    handle.baudrate = baud
    handle.timeout = timeout
    handle.dsrdtr = False
    handle.open()
    handle.rts = False  # RTS first, then DTR: never pull EN low
    handle.dtr = False
    # Stale boot logs must be dropped at session open, not in handshake() —
    # a READY already queued by the board must survive.
    handle.reset_input_buffer()
    return cast(SerialLike, handle)


def open_esp32_no_reset(
    port: str, baud: int = _BAUD, timeout: float = 1.0
) -> SerialLike:
    try:
        _preconfigure_port(port)
    except (OSError, termios.error):
        pass  # pre-configure is a mitigation, not a requirement
    return _open_pyserial(port, baud, timeout)
