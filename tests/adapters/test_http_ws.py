"""HTTP + WebSocket console: seat grid, focus view, live frames."""
import pytest
from fastapi.testclient import TestClient

from farm.console.stream import SeatStream
from farm.contracts.actions import Tap
from farm.control.input_router import ActionObserver
from farm.runner.event_log import InMemoryEventLog
from farm.testing.input import FakeInputBackend
from tests.console.test_stream import cycling


def make_client(log=None) -> TestClient:
    from farm.adapters.http_ws import create_app

    streams = {"s1": SeatStream("s1", cycling(9), fps=50.0)}
    return TestClient(create_app(streams, event_log=log))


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
