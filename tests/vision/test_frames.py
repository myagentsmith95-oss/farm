"""FrameView: one tested home for snapshot pixels + their geometry (C152)."""

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

JPEG = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xd9"
)


def test_parse_area_ok():
    from farm.vision.frames import parse_area

    assert parse_area("713,0,1206,1079") == (713, 0, 1206, 1079)


@pytest.mark.parametrize(
    "bad", ["", "1,2,3", "1,2,3,4,5", "a,b,c,d", "10,0,5,9", "0,9,9,5", "-1,0,9,9"]
)
def test_parse_area_rejects(bad):
    from farm.vision.frames import FrameFetchError, parse_area

    with pytest.raises((ValueError, FrameFetchError)):
        parse_area(bad)


def test_mapping_uses_canonical_seat2_numbers():
    from farm.vision.frames import FrameView

    view = FrameView(
        jpeg=JPEG, width=1920, height=1080, area=(713, 0, 1206, 1079),
        source="UVC", captured_ns=1,
    )
    assert view.crop_size() == (494, 1080)
    # full-frame phone center -> display center
    assert view.full_to_display(960, 540) == (540, 1110)
    # display origin -> area origin
    assert view.display_to_full(0, 0) == (713, 0)


def test_mapping_round_trips():
    from farm.vision.frames import FrameView

    view = FrameView(
        jpeg=JPEG, width=1920, height=1080, area=(713, 0, 1206, 1079),
        source="UVC", captured_ns=1,
    )
    for dx, dy in [(0, 0), (540, 1110), (1079, 2219), (914, 1442)]:
        fx, fy = view.display_to_full(dx, dy)
        back = view.full_to_display(fx, fy)
        assert abs(back[0] - dx) <= 1 and abs(back[1] - dy) <= 1


def test_mapping_without_area_fails_closed():
    from farm.vision.frames import FrameView, NoAreaError

    view = FrameView(
        jpeg=JPEG, width=1920, height=1080, area=None,
        source="UVC", captured_ns=1,
    )
    with pytest.raises(NoAreaError):
        view.full_to_display(960, 540)
    with pytest.raises(NoAreaError):
        view.display_to_full(540, 1110)


class _Handler(BaseHTTPRequestHandler):
    mode = "ok"

    def do_GET(self):
        if self.path == "/frame/seat9":
            if _Handler.mode == "missing":
                self.send_response(404)
                self.end_headers()
                return
            if _Handler.mode == "empty":
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"detail": "no frame yet"}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("X-Frame-Width", "1920")
            self.send_header("X-Frame-Height", "1080")
            self.send_header("X-Frame-Captured-Ns", "123")
            self.send_header("X-Frame-Source", "UVC")
            self.send_header("X-Frame-Area", "713,0,1206,1079")
            self.send_header("Content-Length", str(len(JPEG)))
            self.end_headers()
            self.wfile.write(JPEG)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture()
def server():
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def test_fetch_parses_pixels_and_geometry(server):
    from farm.vision.frames import fetch_frame

    view = fetch_frame(server, "seat9")
    assert view.jpeg == JPEG
    assert (view.width, view.height) == (1920, 1080)
    assert view.area == (713, 0, 1206, 1079)
    assert view.crop_size() == (494, 1080)


def test_fetch_unknown_seat_raises(server):
    from farm.vision.frames import FrameFetchError, fetch_frame

    _Handler.mode = "ok"
    with pytest.raises(FrameFetchError):
        fetch_frame(server, "nope")


def test_fetch_no_frame_raises(server):
    from farm.vision.frames import FrameFetchError, fetch_frame

    _Handler.mode = "empty"
    try:
        with pytest.raises(FrameFetchError):
            fetch_frame(server, "seat9")
    finally:
        _Handler.mode = "ok"


def test_fetch_missing_seat_path_raises(server):
    from farm.vision.frames import FrameFetchError, fetch_frame

    _Handler.mode = "missing"
    try:
        with pytest.raises(FrameFetchError):
            fetch_frame(server, "seat9")
    finally:
        _Handler.mode = "ok"
