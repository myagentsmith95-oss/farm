"""ADB screencap source: on-demand frames for ADB-only seats.

No pump thread: `latest()` runs one `screencap -p` and returns it, so the
SeatStream idle rate (not this adapter) sets the frame budget. PNG bytes
are kept as the frame payload; dimensions come from decoding the shot.
"""

from __future__ import annotations

import time

import cv2
import numpy as np

from farm.adapters.adb_transport import AdbTransport, SubprocessAdbTransport
from farm.contracts.errors import CaptureError
from farm.contracts.frame import Frame, FrameSource


class AdbCaptureSource:
    """CaptureSource over `adb exec-out screencap -p`."""

    source = FrameSource.ADB_SCREENCAP

    def __init__(
        self,
        serial: str,
        transport: AdbTransport | None = None,
        timeout_s: float = 15.0,
        adb_bin: str = "adb",
    ) -> None:
        self.serial = serial
        self.timeout_s = timeout_s
        self.closed = False
        self._transport: AdbTransport = transport or SubprocessAdbTransport(
            serial, adb_bin
        )

    def start(self) -> None:
        if self.closed:
            raise CaptureError("source is closed")

    def latest(self, max_age_ms: int) -> Frame:
        if self.closed:
            raise CaptureError("source is closed")
        if max_age_ms < 0:
            raise ValueError("max_age_ms must be non-negative")
        before_ns = time.monotonic_ns()
        code, out, err = self._transport.run(
            ["exec-out", "screencap", "-p"], self.timeout_s
        )
        if code != 0 or not out.startswith(b"\x89PNG"):
            raise CaptureError(f"screencap failed: {err.decode(errors='ignore')[:120]}")
        img = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise CaptureError("screencap bytes did not decode")
        h, w = img.shape[:2]
        return Frame(
            width=w,
            height=h,
            captured_ns=before_ns,
            source=FrameSource.ADB_SCREENCAP,
            data=out,
        )

    def close(self) -> None:
        self.closed = True
