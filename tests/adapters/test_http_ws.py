"""HTTP + WebSocket console: seat grid, focus view, live frames."""

import pytest
from fastapi.testclient import TestClient

from farm.console.stream import SeatStream
from farm.contracts.actions import Tap
from farm.control.input_router import ActionObserver
from farm.runner.event_log import InMemoryEventLog
from farm.testing.input import FakeInputBackend
from tests.console.test_stream import cycling


def make_client(log=None, raw=False, frame=None) -> TestClient:
    from farm.adapters.http_ws import create_app

    refresh = cycling(9) if frame is None else scripted_frames(frame)
    streams = {"s1": SeatStream("s1", refresh, fps=50.0)}
    streams["s1"].start()
    _STARTED.append(streams["s1"])
    return TestClient(create_app(streams, event_log=log, raw=raw))


_STARTED: list = []


@pytest.fixture(autouse=True)
def _stop_pumps():
    yield
    for stream in _STARTED:
        stream.close()
    _STARTED.clear()


def scripted_frames(frame):
    def _refresh():
        return frame

    return _refresh


def test_grid_lists_seats():
    with make_client() as client:
        response = client.get("/")
        assert response.status_code == 200
        assert "s1" in response.text
        assert "video-s1" in response.text
        assert "/ws/s1" in response.text or "SEATS" in response.text


def test_focus_view_known_and_unknown_seat():
    with make_client() as client:
        assert client.get("/seat/s1").status_code == 200
        assert client.get("/seat/nope").status_code == 404


def test_websocket_streams_jpeg_frames():
    with make_client() as client:
        with client.websocket_connect("/ws/s1") as ws:
            data = ws.receive_bytes()
            assert data[:2] == b"\xff\xd8"
            data2 = ws.receive_bytes()
            assert data2[:2] == b"\xff\xd8"


def test_websocket_unknown_seat_is_refused():
    from starlette.websockets import WebSocketDisconnect

    with make_client() as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/nope"):
                pass


def test_websocket_forwards_action_events_as_json():
    import json

    # Real clock: the handler filters by host time, so the event must be fresh.
    log = InMemoryEventLog()
    observer = ActionObserver(FakeInputBackend(), log, device_id="s1")
    with make_client(log) as client:
        with client.websocket_connect("/ws/s1") as ws:
            observer.perform(Tap(x=0.5, y=0.25))
            message = None
            for _ in range(50):
                raw = ws.receive()
                if "text" in raw:
                    message = json.loads(raw["text"])
                    break
            assert message is not None
            assert message["kind"] == "tap"
            assert message["x"] == 0.5 and message["y"] == 0.25
            assert message["mode"] == "hid"


def test_api_seats_reports_status():
    with make_client() as client:
        response = client.get("/api/seats")
        assert response.status_code == 200
        body = response.json()
        assert body["seats"][0]["id"] == "s1"
        assert "last_error" in body["seats"][0]


def test_api_seats_reports_last_frame_age():
    import time

    import cv2
    import numpy as np

    from farm.contracts.frame import Frame, FrameSource

    img = np.full((8, 8, 3), 9, dtype=np.uint8)
    frame = Frame(
        width=8,
        height=8,
        captured_ns=time.monotonic_ns(),
        source=FrameSource.UVC,
        data=cv2.imencode(".jpg", img)[1].tobytes(),
    )
    with make_client(frame=frame) as client:
        age = None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            body = client.get("/api/seats").json()
            age = body["seats"][0].get("last_frame_age_s")
            if age is not None:
                break
            time.sleep(0.02)
        assert age is not None
        assert 0.0 <= age < 5.0


def test_snapshot_serves_latest_frame_with_geometry():
    import cv2
    import numpy as np

    from farm.contracts.frame import Frame, FrameSource

    img = np.full((8, 8, 3), 9, dtype=np.uint8)
    frame = Frame(
        width=1920,
        height=1080,
        captured_ns=1,
        source=FrameSource.UVC,
        data=cv2.imencode(".jpg", img)[1].tobytes(),
        area=(0, 0, 959, 1079),
    )
    with make_client(frame=frame) as client:
        response = client.get("/frame/s1")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/jpeg"
        assert response.headers["cache-control"] == "no-store"
        assert response.content[:2] == b"\xff\xd8"
        assert response.headers["x-frame-width"] == "1920"
        assert response.headers["x-frame-height"] == "1080"
        assert response.headers["x-frame-area"] == "0,0,959,1079"


def test_snapshot_unknown_seat_is_404():
    with make_client() as client:
        assert client.get("/frame/nope").status_code == 404


def test_seat_id_is_html_escaped():
    from farm.adapters.http_ws import create_app
    from farm.console.stream import SeatStream

    streams = {"<b>x</b>": SeatStream("<b>x</b>", cycling(9), fps=50.0)}
    streams["<b>x</b>"].start()
    try:
        with TestClient(create_app(streams)) as client:
            html = client.get("/").text
            assert "<b>x</b>" not in html
            assert "&lt;b&gt;x&lt;/b&gt;" in html
            focus = client.get("/seat/%3Cb%3Ex%3C/b%3E")
            assert focus.status_code in (200, 404)
            if focus.status_code == 200:
                assert "<b>x</b>" not in focus.text
    finally:
        streams["<b>x</b>"].close()


def test_snapshot_without_frame_is_503():
    from farm.adapters.http_ws import create_app
    from farm.console.stream import SeatStream

    streams = {"s1": SeatStream("s1", cycling(9), fps=50.0)}
    with TestClient(create_app(streams)) as client:
        response = client.get("/frame/s1")
        assert response.status_code == 503
        assert "detail" in response.json()


def test_snapshot_reports_why_there_is_no_frame():
    import time

    from farm.adapters.http_ws import create_app
    from farm.console.stream import SeatStream
    from farm.contracts.errors import StaleFrame

    def _dark():
        raise StaleFrame("no HDMI signal")

    stream = SeatStream("s1", _dark, fps=50.0)
    stream.start()
    try:
        with TestClient(create_app({"s1": stream})) as client:
            deadline = time.monotonic() + 2.0
            body = {}
            while time.monotonic() < deadline:
                response = client.get("/frame/s1")
                assert response.status_code == 503
                body = response.json()
                if "HDMI" in body.get("detail", ""):
                    break
                time.sleep(0.02)
            assert "HDMI" in body.get("detail", "")
    finally:
        stream.close()


def test_websocket_raw_mode_maps_markers_to_full_frame():
    import json

    import cv2
    import numpy as np

    from farm.contracts.frame import Frame, FrameSource

    img = np.full((8, 8, 3), 9, dtype=np.uint8)
    frame = Frame(
        width=1920,
        height=1080,
        captured_ns=1,
        source=FrameSource.UVC,
        data=cv2.imencode(".jpg", img)[1].tobytes(),
        area=(0, 0, 959, 1079),
    )
    log = InMemoryEventLog()
    observer = ActionObserver(FakeInputBackend(), log, device_id="s1")
    with make_client(log, raw=True, frame=frame) as client:
        with client.websocket_connect("/ws/s1") as ws:
            # Wait for the first full frame so the handler has an area to map
            # through; only then inject the action.
            for _ in range(50):
                raw = ws.receive()
                if "bytes" in raw:
                    break
            observer.perform(Tap(x=0.5, y=0.5))
            message = None
            for _ in range(50):
                raw = ws.receive()
                if "text" in raw:
                    message = json.loads(raw["text"])
                    break
            assert message is not None
            assert message["kind"] == "tap"
            assert message["x"] == 0.25 and message["y"] == 0.5
