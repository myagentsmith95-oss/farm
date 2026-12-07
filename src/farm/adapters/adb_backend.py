"""ADB input backend: the same Actions, delivered as `adb shell input ...`.

Mode ADB. Every sample action is supported — notably APP_SWITCH
(keyevent 187), which the HID backend deliberately refuses (D-7): the
router picks ADB exactly for that key. Coordinates arrive normalized and
leave as display pixels; Text keeps the HID charset/length rulebook so both
backends validate identically.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from farm.adapters.adb_transport import AdbTransport, SubprocessAdbTransport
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

_KEYEVENT = {"HOME": 3, "BACK": 4, "ENTER": 66, "DEL": 67, "APP_SWITCH": 187}


def _to_px(normalized: float, size: int) -> int:
    """Normalized 0..1 to on-screen pixel 0..size-1 (half-up, clamped)."""
    return max(0, min(size - 1, int(normalized * size + 0.5)))


class AdbBackend:
    """InputBackend over ADB. One backend per phone; `adb -s` selects it."""

    mode = InputMode.ADB

    def __init__(
        self,
        serial: str,
        display_w: int,
        display_h: int,
        transport: AdbTransport | None = None,
        timeout_s: float = 15.0,
        adb_bin: str = "adb",
    ) -> None:
        if display_w < 1 or display_h < 1:
            raise ValueError("display size must be positive")
        self.serial = serial
        self.display_w = display_w
        self.display_h = display_h
        self.timeout_s = timeout_s
        self.closed = False
        self._transport: AdbTransport = transport or SubprocessAdbTransport(
            serial, adb_bin
        )

    def supports(self, action: object) -> bool:
        if self.closed:
            return False
        return isinstance(action, (Tap, Swipe, Key, Text))

    def perform(self, action: object) -> None:
        """Carry out the action. Blocks until it is fully injected; for Swipe,
        until the gesture completes (`input swipe` runs server-side)."""
        if self.closed:
            raise InputError("backend is closed")
        for argv in self._argvs(action):
            code, _, err = self._transport.run(argv, self.timeout_s)
            if code != 0:
                raise InputError(
                    f"adb {' '.join(argv)} failed: {err.decode(errors='ignore')[:120]}"
                )

    def _argvs(self, action: object) -> list[list[str]]:
        if isinstance(action, Pinch):
            raise UnsupportedAction("ADB has no multi-touch verb; use the HID backend")
        if isinstance(action, Tap):
            x = _to_px(action.x, self.display_w)
            y = _to_px(action.y, self.display_h)
            return [["shell", "input", "tap", str(x), str(y)]]
        if isinstance(action, Swipe):
            if not 16 <= action.duration_ms <= 10000:
                raise ValueError("swipe duration must be 16..10000 ms")
            return [
                [
                    "shell",
                    "input",
                    "swipe",
                    str(_to_px(action.x1, self.display_w)),
                    str(_to_px(action.y1, self.display_h)),
                    str(_to_px(action.x2, self.display_w)),
                    str(_to_px(action.y2, self.display_h)),
                    str(action.duration_ms),
                ]
            ]
        if isinstance(action, Key):
            code = _KEYEVENT.get(str(action.code))
            if code is None:
                raise UnsupportedAction(f"ADB cannot map key {action.code!r}")
            count = int(action.count)
            if not 1 <= count <= 32:
                raise ValueError(f"KEY count must be 1..32, got {count}")
            return [["shell", "input", "keyevent", str(code)] for _ in range(count)]
        if isinstance(action, Text):
            return [["shell", "input", "text", _encode_text(action.value)]]
        raise UnsupportedAction("action not supported by this ADB backend")

    def close(self) -> None:
        self.closed = True


def _encode_text(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError("protocol line must not contain CR/LF")
    if len(value) > TEXT_MAX_CHARS:
        raise ValueError(f"TEXT payload exceeds {TEXT_MAX_CHARS} characters")
    unsupported = set(value) - TEXT_CHARSET
    if unsupported:
        raise ValueError(
            f"TEXT charset only; unsupported: {''.join(sorted(unsupported))!r}"
        )
    return value.replace(" ", "%s")


def backend_for_profile(
    profile_modes: Sequence[object],
    hid: Any | None,
    adb: Any | None,
) -> Any | None:
    """First usable backend in profile order (pure fallback rule for the router)."""
    from farm.contracts.models import InputMode as Mode

    for mode in profile_modes:
        if mode == Mode.HID and hid is not None:
            return hid
        if mode == Mode.ADB and adb is not None:
            return adb
    return None
