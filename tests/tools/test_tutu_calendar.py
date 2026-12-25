"""Tutu calendar CLI: directed scan, SQLite append, exports and Home parking."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timezone

import cv2
import numpy as np

from farm.contracts.actions import Key
from farm.travel.calendar import (
    CalendarPriceObservation,
    ObservationStatus,
    ScanRun,
)
from farm.travel.model import Money
from farm.travel.store import TravelStore
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection
from tools import tutu_calendar

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()
_NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def _view() -> FrameView:
    return FrameView(
        jpeg=_JPEG,
        width=1920,
        height=1080,
        area=(713, 0, 1206, 1079),
        source="TEST",
        captured_ns=1,
    )


class FakeBackend:
    def __init__(self) -> None:
        self.actions: list[object] = []
        self.closed = False

    def handshake(self) -> None:
        pass

    def sync_resolution(self) -> None:
        pass

    def perform(self, action: object) -> None:
        self.actions.append(action)

    def close(self) -> None:
        self.closed = True


class FakeRecognition:
    def __init__(self) -> None:
        self.closed = False

    def resolve(self, target: object, frame: object) -> list[Detection]:
        return []

    def close(self) -> None:
        self.closed = True


class FakeSource:
    def scan(
        self, origin: str, destination: str, start: date, end: date
    ) -> ScanRun:
        return ScanRun(
            source="tutu",
            origin_city=origin,
            destination_city=destination,
            date_start=start,
            date_end=end,
            seat="seat2",
            retrieved_at=_NOW,
            observations=(
                CalendarPriceObservation(
                    source="tutu",
                    origin_city=origin,
                    destination_city=destination,
                    travel_date=start,
                    status=ObservationStatus.OBSERVED,
                    observed_at=_NOW,
                    price=Money(1999000, "RUB"),
                ),
                CalendarPriceObservation(
                    source="tutu",
                    origin_city=origin,
                    destination_city=destination,
                    travel_date=date(2027, 1, 2),
                    status=ObservationStatus.UNAVAILABLE,
                    observed_at=_NOW,
                ),
            ),
            notes=("fixture",),
        )


def _seat():
    from tools.seat_ctl import _load_seat

    return _load_seat("seats/rig.yaml", "seat2")


def test_tutu_calendar_cli_saves_scan_exports_and_parks_home(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    log = tmp_path / "calendar.jsonl"
    db = tmp_path / "travel.db"
    out_dir = tmp_path / "calendars"
    code = tutu_calendar.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--already-open",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: FakeSource(),
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 0
    assert [type(action) for action in backend.actions] == [Key, Key]
    assert [action.code.value for action in backend.actions] == ["HOME", "HOME"]
    assert backend.closed and recognition.closed
    summary = json.loads(log.read_text().splitlines()[0])
    assert summary["ok"] is True
    assert summary["counts"] == {"observed": 1, "unavailable": 1}
    assert '"ok": true' in capsys.readouterr().out

    with TravelStore(db) as store:
        observations = store.load_calendar_observations(
            origin="MOW", destination="AYT", latest_only=True
        )
    assert [obs.status for obs in observations] == [
        ObservationStatus.OBSERVED,
        ObservationStatus.UNAVAILABLE,
    ]

    csv_path = out_dir / "tutu_MOW_AYT_2027-01-01_2027-01-02.csv"
    md_path = out_dir / "tutu_MOW_AYT_2027-01-01_2027-01-02.md"
    assert md_path.exists()
    assert "# MOW → AYT" in md_path.read_text()
    with csv_path.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["status"] == "observed"
    assert rows[0]["price_minor"] == "1999000"


def test_tutu_calendar_cli_rejects_reversed_date_range(tmp_path, capsys):
    code = tutu_calendar.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--start", "2027-02-01",
            "--end", "2027-01-01",
            "--db", str(tmp_path / "travel.db"),
            "--out-dir", str(tmp_path / "calendars"),
        ],
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 2
    assert "bad query" in capsys.readouterr().err
