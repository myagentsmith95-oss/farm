"""ADB screencap source over a fake transport (real PNG bytes, no devices)."""

import cv2
import numpy as np
import pytest

from farm.adapters.adb_capture import AdbCaptureSource
from farm.contracts.errors import CaptureError
from farm.contracts.frame import FrameSource


def _png_bytes(w: int = 8, h: int = 6) -> bytes:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


class FakeTransport:
    def __init__(self, out: bytes | None = None, code: int = 0):
        self.out = out if out is not None else _png_bytes()
        self.code = code
        self.sent: list[list[str]] = []

    def run(self, argv, timeout_s):
        self.sent.append(list(argv))
        return self.code, self.out, b"" if self.code == 0 else b"FAIL"


def test_screencap_returns_adb_frame_with_decoded_dims():
    src = AdbCaptureSource("s", transport=FakeTransport())
    src.start()
    frame = src.latest(1000)
    assert frame.source == FrameSource.ADB_SCREENCAP
    assert (frame.width, frame.height) == (8, 6)
    assert frame.data[:8] == b"\x89PNG\r\n\x1a\n"


def test_screencap_failure_raises_capture_error():
    src = AdbCaptureSource("s", transport=FakeTransport(code=1))
    with pytest.raises(CaptureError, match="screencap"):
        src.latest(1000)


def test_garbage_bytes_raise_capture_error():
    src = AdbCaptureSource("s", transport=FakeTransport(out=b"not-a-png"))
    with pytest.raises(CaptureError):
        src.latest(1000)


def test_closed_source_refuses_work_but_close_is_idempotent():
    src = AdbCaptureSource("s", transport=FakeTransport())
    src.close()
    src.close()
    with pytest.raises(CaptureError):
        src.latest(1000)
    with pytest.raises(CaptureError):
        src.start()
    with pytest.raises(ValueError, match="non-negative"):
        AdbCaptureSource("s", transport=FakeTransport()).latest(-1)
