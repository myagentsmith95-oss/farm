"""Two-seat isolation preflight: topology, console/frames and live checks."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

import cv2
import numpy as np

from farm.adapters.udev import CaptureDevice, Esp32Device
from farm.contracts.actions import Key
from farm.contracts.frame import Frame, FrameSource
from farm.diag import visual_id
from farm.registry.seat_config import SeatConfig
from tools import check_seat_isolation

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
_IMG = np.zeros((1080, 1920, 3), dtype=np.uint8)
_IMG[:, 713:1207] = (0, 120, 255)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()


def _seat(
    seat_id: str,
    *,
    video: str,
    board: str,
    visual_hue: float | None = None,
) -> SeatConfig:
    data: dict[str, object] = {
        "device_id": seat_id,
        "input_modes": ["hid"],
        "video_dev": video,
        "board_serial": board,
        "res_w": 494,
        "res_h": 1080,
        "display_w": 1080,
        "display_h": 2220,
    }
    if visual_hue is not None:
        data["visual_id"] = {"hue": visual_hue, "hue_tolerance": 15.0, "sat_min": 0.1}
    return SeatConfig.model_validate(data)


def _topology():
    seats = [
        _seat("seat1", video="pci-1", board="BOARD-A"),
        _seat("seat2", video="pci-2", board="BOARD-B"),
    ]
    boards = [
        Esp32Device(by_id="id-a", port="/dev/ttyACM1", serial="BOARD-A"),
        Esp32Device(by_id="id-b", port="/dev/ttyACM2", serial="BOARD-B"),
    ]
    cards = [
        CaptureDevice(
            by_id="card-a",
            by_path="pci-1",
            video_dev="/dev/video0",
            vendor_id="1",
            product_id="2",
        ),
        CaptureDevice(
            by_id="card-b",
            by_path="pci-2",
            video_dev="/dev/video1",
            vendor_id="1",
            product_id="2",
        ),
    ]
    return seats, boards, cards


def _frame() -> Frame:
    return Frame(
        width=1920,
        height=1080,
        captured_ns=1,
        source=FrameSource.UVC,
        data=_JPEG,
        area=(713, 0, 1206, 1079),
    )


def test_validate_topology_accepts_distinct_seats():
    seats, boards, cards = _topology()
    errors, warnings, details = check_seat_isolation.validate_topology(
        seats, boards, cards
    )
    assert errors == []
    assert warnings == []
    assert [item["device_id"] for item in details] == ["seat1", "seat2"]
    assert details[0]["board"]["serial"] == "BOARD-A"  # type: ignore[index]
    assert details[1]["card"]["video_dev"] == "/dev/video1"  # type: ignore[index]


def test_validate_topology_rejects_duplicates_and_missing_devices():
    seats, boards, cards = _topology()
    duplicate_board = [
        _seat("seat1", video="pci-1", board="BOARD-A"),
        _seat("seat2", video="pci-2", board="BOARD-A"),
    ]
    errors, _, _ = check_seat_isolation.validate_topology(
        duplicate_board, boards, cards
    )
    assert any("board_serial" in error and "also used" in error for error in errors)
    errors, _, _ = check_seat_isolation.validate_topology(
        [
            _seat("seat1", video="pci-missing", board="BOARD-A"),
            _seat("seat2", video="pci-2", board="BOARD-B"),
        ],
        boards,
        cards,
    )
    assert any("capture device" in error and "not found" in error for error in errors)
    errors, _, _ = check_seat_isolation.validate_topology(
        [
            _seat("seat1", video="pci-1", board="BOARD-A"),
            _seat("seat2", video="pci-2", board="BOARD-B"),
        ],
        [boards[0]],
        cards,
    )
    assert any("seat2" in error and "board" in error for error in errors)


def test_check_console_and_frames_checks_freshness_and_visual_identity():
    observed = visual_id.measure_visual_id(_JPEG, (713, 0, 1206, 1079))
    assert observed is not None
    seats = [
        _seat(
            "seat1",
            video="pci-1",
            board="BOARD-A",
            visual_hue=observed.hue,
        ),
        _seat(
            "seat2",
            video="pci-2",
            board="BOARD-B",
            visual_hue=(observed.hue + 90) % 180,
        ),
    ]
    status = {
        "seats": [
            {"id": "seat1", "status": "IDLE", "last_frame_age_s": 0.2},
            {"id": "seat2", "status": "IDLE", "last_frame_age_s": 0.2},
        ]
    }
    errors, warnings, details = check_seat_isolation.check_console_and_frames(
        seats,
        status,
        {"seat1": _frame(), "seat2": _frame()},
    )
    assert warnings == []
    assert len(errors) == 1
    assert "seat2: visual identity mismatch" in errors[0]
    assert details["seat1"]["visual"]["result"] == "ok"  # type: ignore[index]
    assert details["seat2"]["visual"]["result"] == "mismatch"  # type: ignore[index]

    missing_errors, _, _ = check_seat_isolation.check_console_and_frames(
        seats[:1],
        {"seats": []},
        {},
    )
    assert len(missing_errors) == 2


class FakeBackend:
    records: list[tuple[str, str]] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def __init__(self, seat_id: str) -> None:
        self.seat_id = seat_id
        self.closed = False

    def handshake(self) -> None:
        self.barrier.wait(timeout=3.0)
        with self.lock:
            self.records.append((self.seat_id, "handshake"))

    def sync_resolution(self) -> None:
        with self.lock:
            self.records.append((self.seat_id, "sync"))

    def perform(self, action: object) -> None:
        assert isinstance(action, Key)
        with self.lock:
            self.records.append((self.seat_id, f"key:{action.code}"))

    def close(self) -> None:
        self.closed = True
        with self.lock:
            self.records.append((self.seat_id, "close"))


def test_cli_live_handshake_and_home_test_runs_opened_seats_concurrently(
    capsys,
):
    seats, boards, cards = _topology()
    FakeBackend.records = []
    FakeBackend.barrier = threading.Barrier(2)
    status = {
        "seats": [
            {"id": "seat1", "status": "IDLE", "last_frame_age_s": 0.2},
            {"id": "seat2", "status": "IDLE", "last_frame_age_s": 0.2},
        ]
    }
    code = check_seat_isolation.main(
        ["--live-handshake", "--live-home"],
        load_seats=lambda path: seats,
        boards_fn=lambda: boards,
        cards_fn=lambda: cards,
        console_status_fn=lambda url: status,
        fetch_fn=lambda url, seat: _frame(),
        open_backend=lambda seat: FakeBackend(seat.device_id),
        sleep=lambda seconds: None,
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is True
    assert summary["seats"] == ["seat1", "seat2"]
    assert summary["live"]["seat1"]["home_sent"] is True
    assert summary["live"]["seat2"]["home_sent"] is True
    assert ("seat1", "key:HOME") in FakeBackend.records
    assert ("seat2", "key:HOME") in FakeBackend.records
    assert ("seat1", "close") in FakeBackend.records
    assert ("seat2", "close") in FakeBackend.records


def test_cli_fails_closed_on_duplicate_hardware(capsys):
    seats, boards, cards = _topology()
    bad_seats = [
        _seat("seat1", video="pci-1", board="BOARD-A"),
        _seat("seat2", video="pci-1", board="BOARD-B"),
    ]
    code = check_seat_isolation.main(
        [],
        load_seats=lambda path: bad_seats,
        boards_fn=lambda: boards,
        cards_fn=lambda: cards,
        console_status_fn=lambda url: {
            "seats": [
                {"id": "seat1", "status": "IDLE", "last_frame_age_s": 0.2},
                {"id": "seat2", "status": "IDLE", "last_frame_age_s": 0.2},
            ]
        },
        fetch_fn=lambda url, seat: _frame(),
    )
    assert code == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is False
    assert any("video_dev" in error for error in summary["errors"])
