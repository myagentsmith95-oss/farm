"""Live Tutu quote tool: bounded flow, receipts, always parks Home."""

from __future__ import annotations

import argparse
import json

import cv2
import numpy as np

from farm.apps.session import ForbiddenScreenError
from farm.contracts.actions import Key, Swipe, Tap
from farm.travel.model import Coverage, LegQuery, QuoteBatch
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection
from tests.travel.helpers import now, offer
from tools import tutu_quote

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()


def _view() -> FrameView:
    return FrameView(
        jpeg=_JPEG,
        width=1920,
        height=1080,
        area=(713, 0, 1206, 1079),
        source="TEST",
        captured_ns=1,
    )


def _det(text: str) -> Detection:
    return Detection(
        box=(900, 500, 80, 30),
        score=0.99,
        text=text,
        label=text,
        engine="fake",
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
    def __init__(self, texts: tuple[str, ...] = ()) -> None:
        self.texts = texts
        self.closed = False

    def resolve(self, target: object, frame: object) -> list[Detection]:
        return [_det(text) for text in self.texts]

    def close(self) -> None:
        self.closed = True


class FakeSource:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.queries: list[LegQuery] = []

    def quotes(self, query: LegQuery) -> QuoteBatch:
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        offer_obj = offer(day=query.dates.start)
        return QuoteBatch(
            source="tutu",
            query=query,
            offers=(offer_obj,),
            coverage=Coverage(
                requested_dates=(offer_obj.depart_date,),
                searched_dates=(offer_obj.depart_date,),
                notes=("fixture",),
            ),
            retrieved_at=now(),
        )


def _seat():
    from tools.seat_ctl import _load_seat

    return _load_seat("seats/rig.yaml", "seat2")


def test_build_query_parses_date_window_and_direct():
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin")
    parser.add_argument("--destination")
    parser.add_argument("--date")
    parser.add_argument("--direct", action="store_true")
    parser.add_argument("--depart-after")
    parser.add_argument("--depart-before")
    args = parser.parse_args(
        [
            "--origin", "mow",
            "--destination", "ayt",
            "--date", "2027-03-11",
            "--direct",
            "--depart-after", "09:00",
            "--depart-before", "14:00",
        ]
    )
    query = tutu_quote.build_query(args)
    assert (query.origin, query.destination) == ("MOW", "AYT")
    assert query.direct_only is True
    assert query.departure_window is not None
    assert query.departure_window.start.isoformat() == "09:00:00"
    assert query.departure_window.end.isoformat() == "14:00:00"

    args.depart_before = None
    try:
        tutu_quote.build_query(args)
    except ValueError as exc:
        assert "together" in str(exc)
    else:
        raise AssertionError("one-sided window should fail")


def test_already_open_quotes_logs_receipt_and_parks_home(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    log = tmp_path / "quote.jsonl"
    session_log = tmp_path / "session.jsonl"

    code = tutu_quote.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--date", "2027-01-09",
            "--already-open",
            "--log", str(log),
            "--session-log", str(session_log),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.queries and source.queries[0].dates.start.isoformat() == "2027-01-09"
    assert [type(a) for a in backend.actions] == [Key, Key]
    assert [a.code.value for a in backend.actions] == ["HOME", "HOME"]
    assert backend.closed is True
    assert recognition.closed is True
    summary = json.loads(log.read_text().splitlines()[0])
    assert summary["ok"] is True
    assert summary["offers"][0]["carrier"] == "Pobeda"
    assert summary["offers"][0]["price_minor"] == 653500
    assert summary["coverage"]["notes"] == ["fixture"]
    assert '"ok": true' in capsys.readouterr().out


def test_launch_flow_opens_drawer_taps_tutu_and_parks(tmp_path):
    backend = FakeBackend()
    recognition = FakeRecognition(("tutu", "Найти авиабилеты"))
    source = FakeSource()
    log = tmp_path / "quote.jsonl"

    code = tutu_quote.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--date", "2027-01-09",
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 0
    kinds = [type(a) for a in backend.actions]
    assert kinds == [Key, Key, Swipe, Tap, Key, Key]
    assert isinstance(backend.actions[2], Swipe)
    assert isinstance(backend.actions[3], Tap)
    assert [a.code.value for a in backend.actions if isinstance(a, Key)] == [
        "HOME",
        "HOME",
        "HOME",
        "HOME",
    ]


def test_forbidden_screen_error_fails_closed_but_parks_home(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource(error=ForbiddenScreenError("forbidden screen matched 'Выберите тариф'"))
    log = tmp_path / "quote.jsonl"

    code = tutu_quote.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--date", "2027-01-09",
            "--already-open",
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 1
    assert [a.code.value for a in backend.actions if isinstance(a, Key)] == [
        "HOME",
        "HOME",
    ]
    summary = json.loads(log.read_text().splitlines()[0])
    assert summary["ok"] is False
    assert "Выберите тариф" in summary["error"]
    assert "quote failed" in capsys.readouterr().err
