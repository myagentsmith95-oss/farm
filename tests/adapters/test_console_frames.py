"""Snapshot client tests: canned HTTP, no farm server needed."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np
import pytest

from farm.adapters.console_frames import fetch_frame
from farm.contracts.errors import CaptureError, StaleFrame


def jpeg_bytes(value: int = 9) -> bytes:
    img = np.full((8, 8, 3), value, dtype=np.uint8)
    return cv2.imencode(".jpg", img)[1].tobytes()


class CannedHandler(BaseHTTPRequestHandler):
    mode = "frame"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/frame/s1" and CannedHandler.mode == "frame":
            body = jpeg_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("X-Frame-Width", "1920")
            self.send_header("X-Frame-Height", "1080")
            self.send_header("X-Frame-Captured-Ns", "123")
            self.send_header("X-Frame-Source", "uvc")
            self.send_header("X-Frame-Area", "0,0,959,1079")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/frame/noarea" and CannedHandler.mode == "frame":
            body = jpeg_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("X-Frame-Width", "64")
            self.send_header("X-Frame-Height", "64")
            self.send_header("X-Frame-Captured-Ns", "7")
            self.send_header("X-Frame-Source", "uvc")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif CannedHandler.mode == "gone":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/frame/badct":
            payload = b"not an image"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path == "/frame/badarea":
            body = jpeg_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("X-Frame-Width", "64")
            self.send_header("X-Frame-Height", "64")
            self.send_header("X-Frame-Captured-Ns", "7")
            self.send_header("X-Frame-Source", "uvc")
            self.send_header("X-Frame-Area", "1,2,3")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            payload = b'{"detail": "StaleFrame: no HDMI signal"}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)


@pytest.fixture()
def base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), CannedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join(timeout=2.0)


def test_fetch_frame_returns_geometry_and_bytes(base_url):
    CannedHandler.mode = "frame"
    frame = fetch_frame(base_url, "s1")
    assert (frame.width, frame.height) == (1920, 1080)
    assert frame.area == (0, 0, 959, 1079)
    assert frame.captured_ns == 123
    assert frame.data[:2] == b"\xff\xd8"


def test_fetch_frame_without_area_header_gives_none(base_url):
    CannedHandler.mode = "frame"
    frame = fetch_frame(base_url, "noarea")
    assert frame.area is None
    assert (frame.width, frame.height) == (64, 64)


def test_fetch_frame_unknown_seat_raises_capture_error(base_url):
    CannedHandler.mode = "gone"
    with pytest.raises(CaptureError):
        fetch_frame(base_url, "nope")


def test_fetch_frame_no_frame_yet_raises_stale_frame(base_url):
    CannedHandler.mode = "dark"
    with pytest.raises(StaleFrame, match="HDMI"):
        fetch_frame(base_url, "s1")


def test_fetch_frame_unreachable_console_raises_capture_error():
    with pytest.raises(CaptureError):
        fetch_frame("http://127.0.0.1:1", "s1", timeout_s=0.2)


def test_fetch_frame_rejects_non_image_payload(base_url):
    CannedHandler.mode = "frame"
    with pytest.raises(CaptureError, match="not an image"):
        fetch_frame(base_url, "badct")


def test_fetch_frame_rejects_malformed_area(base_url):
    CannedHandler.mode = "frame"
    with pytest.raises(CaptureError, match="X-Frame-Area"):
        fetch_frame(base_url, "badarea")
