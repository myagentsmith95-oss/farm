"""Source-agnostic day-calendar verifier for Pegasus/Wizz-style sources."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

import cv2
import numpy as np

from farm.apps.pegasus_calendar import CalendarDayKind
from farm.apps.pegasus_errors import PegasusNoFlightDate
from farm.contracts.actions import Key
from farm.travel.calendar import VerificationStatus
from farm.travel.model import Coverage, QuoteBatch
from farm.travel.store import TravelStore
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection
from tests.travel.helpers import offer
from tools import source_calendar_verify

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def _view() -> FrameView:
    return FrameView(
        jpeg=_BUF.tobytes(),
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
    def __init__(self) -> None:
        self.calls: list[date] = []
        self.returns = 0
        self.preferences = 0

    def ensure_preferences(self) -> None:
        self.preferences += 1

    def return_to_search_form(self) -> None:
        self.returns += 1

    def quotes(self, query):
        day = query.dates.start
        self.calls.append(day)
        return QuoteBatch(
            source="pegasus",
            query=query,
            offers=(offer(day=day, price_minor=100000),),
            coverage=Coverage(requested_dates=(day,), searched_dates=(day,)),
            retrieved_at=_NOW,
        )


def _seat():
    from tools.seat_ctl import _load_seat

    return _load_seat("seats/rig.yaml", "seat2")


def test_source_calendar_verify_writes_standalone_verifications(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    prepares: list[None] = []
    db = tmp_path / "travel.db"
    out_dir = tmp_path / "calendars"
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "MOW",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        prepare=lambda session: prepares.append(None),
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calls == [date(2027, 1, 1), date(2027, 1, 2)]
    assert len(prepares) == 1
    assert source.preferences == 1
    assert source.returns == 1
    assert [type(action) for action in backend.actions] == [Key, Key]
    assert backend.closed and recognition.closed
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["ok"] is True
    assert summary["statuses"] == {
        "verified": 2,
        "no_direct_offer": 0,
        "no_flight": 0,
        "failed": 0,
    }
    with TravelStore(db) as store:
        verifications = store.load_calendar_verifications(source="pegasus")
    assert len(verifications) == 2
    assert all(item.observation_id is None for item in verifications)
    csv_path = out_dir / "pegasus_AYT_MOW_2027-01-01_2027-01-02.csv"
    md_path = out_dir / "pegasus_AYT_MOW_2027-01-01_2027-01-02.md"
    assert csv_path.exists() and md_path.exists()
    markdown = md_path.read_text(encoding="utf-8")
    assert "## January 2027" in markdown
    assert "✓ 1 000 ₽" in markdown
    assert '"ok": true' in capsys.readouterr().out


class NoFlightSource(FakeSource):
    def quotes(self, query):
        day = query.dates.start
        if day == date(2027, 1, 2):
            self.calls.append(day)
            raise PegasusNoFlightDate(f"Pegasus calendar shows no price for {day}")
        return super().quotes(query)


def test_source_calendar_verify_records_calendar_no_flight_without_search_run(
    tmp_path, capsys
):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = NoFlightSource()
    prepares: list[None] = []
    db = tmp_path / "travel.db"
    out_dir = tmp_path / "calendars"
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        prepare=lambda session: prepares.append(None),
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calls == [date(2027, 1, 1), date(2027, 1, 2)]
    assert len(prepares) == 1
    assert source.preferences == 1
    assert source.returns == 1
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["statuses"] == {
        "verified": 1,
        "no_direct_offer": 0,
        "no_flight": 1,
        "failed": 0,
    }
    with TravelStore(db) as store:
        verifications = store.load_calendar_verifications(
            source="pegasus", latest_only=True
        )
    by_date = {item.travel_date: item for item in verifications}
    assert by_date[date(2027, 1, 1)].status is VerificationStatus.VERIFIED
    no_flight = by_date[date(2027, 1, 2)]
    assert no_flight.status is VerificationStatus.NO_FLIGHT
    assert no_flight.search_run_id is None
    assert "no price" in " ".join(no_flight.notes)
    markdown = (
        out_dir / "pegasus_AYT_TLL_2027-01-01_2027-01-02.md"
    ).read_text(encoding="utf-8")
    assert "∅" in markdown
    assert "no_flight" in markdown
    assert '"ok": true' in capsys.readouterr().out


class MonthSource(FakeSource):
    def __init__(self) -> None:
        super().__init__()
        self.calendar_calls: list[tuple[str, str, tuple[date, ...]]] = []

    def calendar_day_kinds(self, origin, destination, days):
        self.calendar_calls.append((origin, destination, tuple(days)))
        return {
            date(2027, 1, 1): CalendarDayKind.FLIGHT,
            date(2027, 1, 2): CalendarDayKind.NO_FLIGHT,
            date(2027, 1, 3): CalendarDayKind.AMBIGUOUS,
        }


def test_source_calendar_verify_skips_searches_for_month_scan_no_flight(
    tmp_path, capsys
):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = MonthSource()
    prepares: list[None] = []
    db = tmp_path / "travel.db"
    out_dir = tmp_path / "calendars"
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        prepare=lambda session: prepares.append(None),
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calendar_calls == [
        (
            "AYT",
            "TLL",
            (
                date(2027, 1, 1),
                date(2027, 1, 2),
                date(2027, 1, 3),
            ),
        )
    ]
    # Flight and ambiguous dates go through a real search; no-flight is skipped.
    assert source.calls == [date(2027, 1, 1), date(2027, 1, 3)]
    assert len(prepares) == 1
    assert source.preferences == 1
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["calendar_scan"] == "month-level"
    assert summary["statuses"] == {
        "verified": 2,
        "no_direct_offer": 0,
        "no_flight": 1,
        "failed": 0,
    }
    with TravelStore(db) as store:
        verifications = store.load_calendar_verifications(
            source="pegasus", latest_only=True
        )
    by_date = {item.travel_date: item for item in verifications}
    assert by_date[date(2027, 1, 2)].status is VerificationStatus.NO_FLIGHT
    assert by_date[date(2027, 1, 2)].search_run_id is None
    assert "month-level" in " ".join(by_date[date(2027, 1, 2)].notes)
    assert '"ok": true' in capsys.readouterr().out


class FailingMonthSource(FakeSource):
    def calendar_day_kinds(self, origin, destination, days):
        raise RuntimeError("calendar month unavailable")


def test_source_calendar_verify_falls_back_to_per_day_if_month_scan_fails(
    tmp_path, capsys
):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FailingMonthSource()
    db = tmp_path / "travel.db"
    out_dir = tmp_path / "calendars"
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        prepare=lambda session: None,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calls == [date(2027, 1, 1), date(2027, 1, 2)]
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["calendar_scan"] == "per-day fallback"
    assert "RuntimeError: calendar month unavailable" in summary["calendar_scan_error"]
    assert summary["statuses"]["verified"] == 2
    assert '"ok": true' in capsys.readouterr().out


def test_source_calendar_verify_calendar_only_phase_does_no_quotes(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = MonthSource()
    prepares: list[None] = []
    db = tmp_path / "travel.db"
    out_dir = tmp_path / "calendars"
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--calendar-only",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        prepare=lambda session: prepares.append(None),
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calls == []
    assert source.calendar_calls == [
        (
            "AYT",
            "TLL",
            (date(2027, 1, 1), date(2027, 1, 2), date(2027, 1, 3)),
        )
    ]
    assert len(prepares) == 1
    assert source.preferences == 1
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["ok"] is True
    assert summary["phase"] == "calendar-only"
    assert summary["calendar_scan"] == "month-level"
    assert summary["search_dates"] == 0
    assert summary["quote_calls"] == 0
    assert summary["calendar_days"] == {
        "flight": ["2027-01-01"],
        "no_flight": ["2027-01-02"],
        "ambiguous": ["2027-01-03"],
    }
    assert summary["statuses"] == {
        "verified": 0,
        "no_direct_offer": 0,
        "no_flight": 1,
        "failed": 0,
    }
    with TravelStore(db) as store:
        verifications = store.load_calendar_verifications(source="pegasus")
    assert len(verifications) == 1
    assert verifications[0].travel_date == date(2027, 1, 2)
    assert verifications[0].status is VerificationStatus.NO_FLIGHT
    markdown = (
        out_dir / "pegasus_AYT_TLL_2027-01-01_2027-01-03.md"
    ).read_text(encoding="utf-8")
    assert "∅" in markdown
    assert backend.closed and recognition.closed
    assert '"ok": true' in capsys.readouterr().out


def test_source_calendar_verify_explicit_dates_skips_calendar_scan(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = MonthSource()
    prepares: list[None] = []
    db = tmp_path / "travel.db"
    out_dir = tmp_path / "calendars"
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--dates", "2027-01-03,2027-01-01",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        prepare=lambda session: prepares.append(None),
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calendar_calls == []
    assert source.calls == [date(2027, 1, 1), date(2027, 1, 3)]
    assert len(prepares) == 1
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["ok"] is True
    assert summary["phase"] == "search-only"
    assert summary["calendar_scan"] == "skipped (explicit --dates)"
    assert summary["dates"] == 3
    assert summary["search_dates"] == 2
    assert summary["quote_calls"] == 2
    assert summary["statuses"] == {
        "verified": 2,
        "no_direct_offer": 0,
        "no_flight": 0,
        "failed": 0,
    }
    with TravelStore(db) as store:
        verifications = store.load_calendar_verifications(
            source="pegasus", latest_only=True
        )
    assert [item.travel_date for item in verifications] == [
        date(2027, 1, 1),
        date(2027, 1, 3),
    ]


def test_source_calendar_verify_rejects_bad_phase_arguments(tmp_path, capsys):
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--calendar-only",
            "--dates", "2027-01-01",
            "--db", str(tmp_path / "travel.db"),
        ],
        load_seat=lambda path, sid: _seat(),
    )
    assert code == 2
    assert "cannot be combined" in capsys.readouterr().err

    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--dates", "2027-01-04",
            "--db", str(tmp_path / "travel.db"),
        ],
        load_seat=lambda path, sid: _seat(),
    )
    assert code == 2
    assert "outside --start/--end" in capsys.readouterr().err


def test_source_calendar_verify_calendar_only_requires_calendar_capability(
    tmp_path, capsys
):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "wizzair",
            "--origin", "WAW",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--calendar-only",
            "--db", str(tmp_path / "travel.db"),
            "--out-dir", str(tmp_path / "calendars"),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        prepare=lambda session: None,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 1
    assert source.calls == []
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["ok"] is False
    assert "does not support calendar-only" in summary["error"]
    assert summary["quote_calls"] == 0


class AllNoFlightMonthSource(FakeSource):
    def __init__(self) -> None:
        super().__init__()
        self.calendar_calls: list[tuple[str, str, tuple[date, ...]]] = []

    def calendar_day_kinds(self, origin, destination, days):
        self.calendar_calls.append((origin, destination, tuple(days)))
        return {day: CalendarDayKind.NO_FLIGHT for day in days}


def test_source_calendar_verify_guards_all_no_flight_month_in_calendar_only(
    tmp_path, capsys
):
    source = AllNoFlightMonthSource()
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--calendar-only",
            "--db", str(tmp_path / "travel.db"),
            "--out-dir", str(tmp_path / "calendars"),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: FakeBackend(),
        recognition_factory=lambda: FakeRecognition(),
        source_factory=lambda session: source,
        prepare=lambda session: None,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["calendar_days"] == {
        "flight": [],
        "no_flight": [],
        "ambiguous": ["2027-01-01", "2027-01-02", "2027-01-03"],
    }
    assert summary["calendar_scan_guard"] == (
        "all-no-flight month downgraded to ambiguous"
    )
    assert summary["quote_calls"] == 0
    assert summary["statuses"]["no_flight"] == 0
    with TravelStore(tmp_path / "travel.db") as store:
        assert store.load_calendar_verifications(source="pegasus") == []
    capsys.readouterr()


def test_source_calendar_verify_guards_all_no_flight_month_in_full_mode(
    tmp_path, capsys
):
    source = AllNoFlightMonthSource()
    code = source_calendar_verify.main(
        [
            "--seat", "seat2",
            "--source", "pegasus",
            "--origin", "AYT",
            "--destination", "TLL",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--db", str(tmp_path / "travel.db"),
            "--out-dir", str(tmp_path / "calendars"),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: FakeBackend(),
        recognition_factory=lambda: FakeRecognition(),
        source_factory=lambda session: source,
        prepare=lambda session: None,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW,
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calls == [date(2027, 1, 1), date(2027, 1, 2)]
    summary = json.loads((tmp_path / "verify.jsonl").read_text().splitlines()[0])
    assert summary["quote_calls"] == 2
    assert summary["statuses"]["verified"] == 2
    assert summary["statuses"]["no_flight"] == 0
    assert summary["calendar_scan_guard"] == (
        "all-no-flight month downgraded to ambiguous"
    )
    capsys.readouterr()
