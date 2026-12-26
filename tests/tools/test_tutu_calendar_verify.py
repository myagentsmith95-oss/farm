"""Tutu calendar verifier CLI: append-only links, retries and enriched export."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta, timezone

import cv2
import numpy as np

from farm.apps.tutu import TutuAutomationError
from farm.contracts.actions import Key
from farm.travel.calendar import (
    CalendarPriceObservation,
    CalendarVerification,
    ObservationStatus,
    ScanRun,
    VerificationStatus,
)
from farm.travel.model import Coverage, LegQuery, Money, QuoteBatch
from farm.travel.store import TravelStore
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection
from tests.travel.helpers import offer
from tools import tutu_calendar_verify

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
    def __init__(self) -> None:
        self.queries: list[LegQuery] = []
        self.calls: dict[date, int] = {}
        self.returns = 0

    def return_to_search_form(self) -> None:
        self.returns += 1

    def quotes_from_form(self, query: LegQuery) -> QuoteBatch:
        self.queries.append(query)
        day = query.dates.start
        self.calls[day] = self.calls.get(day, 0) + 1
        retrieved = _NOW + timedelta(minutes=len(self.queries))
        if day == date(2027, 1, 2):
            offers = (
                offer(day=day, stops=1, price_minor=100000),
                offer(
                    day=day,
                    stops=0,
                    fare_key="tutu_separate_tickets",
                    price_minor=110000,
                ),
            )
        elif day == date(2027, 1, 3) and self.calls[day] == 1:
            raise TutuAutomationError("simulated transient failure")
        elif day == date(2027, 1, 3):
            offers = (offer(day=day, price_minor=2000000),)
        else:
            offers = (
                offer(day=day, stops=2, price_minor=120000),
                offer(day=day, price_minor=1800000),
                offer(
                    day=day,
                    stops=0,
                    fare_key="tutu_separate_tickets",
                    price_minor=1600000,
                ),
            )
        return QuoteBatch(
            source="tutu",
            query=query,
            offers=offers,
            coverage=Coverage(requested_dates=(day,), searched_dates=(day,)),
            retrieved_at=retrieved,
        )


def _seat():
    from tools.seat_ctl import _load_seat

    return _load_seat("seats/rig.yaml", "seat2")


def _seed_calendar(db) -> None:
    start = date(2027, 1, 1)
    observations = (
        CalendarPriceObservation(
            source="tutu",
            origin_city="MOW",
            destination_city="AYT",
            travel_date=start,
            status=ObservationStatus.OBSERVED,
            observed_at=_NOW,
            price=Money(1999000, "RUB"),
        ),
        CalendarPriceObservation(
            source="tutu",
            origin_city="MOW",
            destination_city="AYT",
            travel_date=date(2027, 1, 2),
            status=ObservationStatus.OBSERVED,
            observed_at=_NOW,
            price=Money(1800000, "RUB"),
        ),
        CalendarPriceObservation(
            source="tutu",
            origin_city="MOW",
            destination_city="AYT",
            travel_date=date(2027, 1, 3),
            status=ObservationStatus.OBSERVED,
            observed_at=_NOW,
            price=Money(2500000, "RUB"),
        ),
        CalendarPriceObservation(
            source="tutu",
            origin_city="MOW",
            destination_city="AYT",
            travel_date=date(2027, 1, 4),
            status=ObservationStatus.UNAVAILABLE,
            observed_at=_NOW,
        ),
    )
    with TravelStore(db) as store:
        store.save_calendar_scan(
            ScanRun(
                source="tutu",
                origin_city="MOW",
                destination_city="AYT",
                date_start=date(2027, 1, 1),
                date_end=date(2027, 1, 4),
                seat="seat2",
                retrieved_at=_NOW,
                observations=observations,
            )
        )


def test_verifier_links_offers_retries_and_exports(tmp_path, capsys):
    db = tmp_path / "travel.db"
    _seed_calendar(db)
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    log = tmp_path / "verify.jsonl"
    out_dir = tmp_path / "calendars"
    ticks = [_NOW + timedelta(minutes=i) for i in range(10)]
    tick_iter = iter(ticks)
    code = tutu_calendar_verify.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--start", "2027-01-01",
            "--end", "2027-01-04",
            "--retries", "1",
            "--already-open",
            "--db", str(db),
            "--out-dir", str(out_dir),
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: next(tick_iter),
        sleep=lambda s: None,
    )
    assert code == 0
    assert [type(a) for a in backend.actions] == [Key, Key]
    assert [a.code.value for a in backend.actions] == ["HOME", "HOME"]
    assert backend.closed and recognition.closed
    assert source.calls == {
        date(2027, 1, 1): 1,
        date(2027, 1, 2): 1,
        date(2027, 1, 3): 2,
    }
    assert source.returns >= 2
    summary = json.loads(log.read_text().splitlines()[0])
    assert summary["ok"] is True
    assert summary["dates"] == 3
    assert summary["attempts"] == {
        "verified": 2,
        "no_direct_offer": 1,
        "no_flight": 0,
        "failed": 1,
    }
    assert summary["statuses"] == {
        "verified": 2,
        "no_direct_offer": 1,
        "no_flight": 0,
        "failed": 0,
    }
    assert '"ok": true' in capsys.readouterr().out

    with TravelStore(db) as store:
        all_verifications = store.load_calendar_verifications(origin="MOW", destination="AYT")
        latest = store.load_calendar_verifications(
            origin="MOW", destination="AYT", latest_only=True
        )
    assert [item.status for item in all_verifications] == [
        VerificationStatus.VERIFIED,
        VerificationStatus.NO_DIRECT_OFFER,
        VerificationStatus.FAILED,
        VerificationStatus.VERIFIED,
    ]
    by_date = {item.travel_date: item for item in latest}
    assert by_date[date(2027, 1, 1)].status is VerificationStatus.VERIFIED
    assert by_date[date(2027, 1, 2)].status is VerificationStatus.NO_DIRECT_OFFER
    assert by_date[date(2027, 1, 3)].status is VerificationStatus.VERIFIED
    assert by_date[date(2027, 1, 3)].search_run_id is not None
    assert by_date[date(2027, 1, 3)].offer_id is not None
    failed = [item for item in all_verifications if item.status is VerificationStatus.FAILED][0]
    assert "simulated transient failure" in " ".join(failed.notes)

    csv_path = out_dir / "tutu_MOW_AYT_2027-01-01_2027-01-04.csv"
    md_path = out_dir / "tutu_MOW_AYT_2027-01-01_2027-01-04.md"
    with csv_path.open(encoding="utf-8") as handle:
        rows = {row["travel_date"]: row for row in csv.DictReader(handle)}
    assert rows["2027-01-01"]["verified_status"] == "verified"
    assert rows["2027-01-01"]["verified_price_minor"] == "1800000"
    assert rows["2027-01-01"]["verified_carrier"] == "Pobeda"
    assert rows["2027-01-02"]["verified_status"] == "no_direct_offer"
    assert rows["2027-01-03"]["verified_status"] == "verified"
    assert rows["2027-01-03"]["verified_price_minor"] == "2000000"
    assert rows["2027-01-04"]["status"] == "unavailable"
    assert rows["2027-01-04"]["verified_status"] == ""
    markdown = md_path.read_text(encoding="utf-8")
    assert "1: 19 990 ₽ / ✓ 18 000 ₽" in markdown
    assert "2: 18 000 ₽ / ✗" in markdown
    assert "3: 25 000 ₽ / ✓ 20 000 ₽" in markdown
    assert "### Verified search results" in markdown
    assert "Pobeda VKO→AYT" in markdown
    assert "_Verified at:" in markdown


def test_verifier_failed_only_retries_only_failed_dates(tmp_path):
    db = tmp_path / "travel.db"
    _seed_calendar(db)
    with TravelStore(db) as store:
        refs = store.load_calendar_observation_refs(
            origin="MOW", destination="AYT", latest_only=True
        )
        first_ref = refs[0]
        store.save_calendar_verification(
            CalendarVerification(
                observation_id=first_ref.id,
                source="tutu",
                origin_city="MOW",
                destination_city="AYT",
                travel_date=first_ref.observation.travel_date,
                status=VerificationStatus.FAILED,
                verified_at=_NOW,
                notes=("transient",),
            )
        )
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    code = tutu_calendar_verify.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--start", "2027-01-01",
            "--end", "2027-01-04",
            "--failed-only",
            "--already-open",
            "--db", str(db),
            "--out-dir", str(tmp_path / "calendars"),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW + timedelta(minutes=5),
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calls == {date(2027, 1, 1): 1}
    with TravelStore(db) as store:
        latest = {
            item.travel_date: item
            for item in store.load_calendar_verifications(
                origin="MOW", destination="AYT", latest_only=True
            )
        }
    assert latest[date(2027, 1, 1)].status is VerificationStatus.VERIFIED


def test_verifier_rejects_out_of_scope_market(tmp_path, capsys):
    code = tutu_calendar_verify.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "HEL",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--db", str(tmp_path / "travel.db"),
        ],
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 2
    assert "scope" in capsys.readouterr().err


def test_verifier_requires_existing_calendar_scan(tmp_path, capsys):
    code = tutu_calendar_verify.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--already-open",
            "--db", str(tmp_path / "travel.db"),
            "--out-dir", str(tmp_path / "calendars"),
            "--log", str(tmp_path / "verify.jsonl"),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 1
    assert "run tools/tutu_calendar.py first" in capsys.readouterr().err


def test_verifier_explicit_dates_searches_exact_candidate_list(tmp_path, capsys):
    db = tmp_path / "travel.db"
    _seed_calendar(db)
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    log = tmp_path / "verify.jsonl"
    code = tutu_calendar_verify.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--start", "2027-01-01",
            "--end", "2027-01-04",
            "--dates", "2027-01-04,2027-01-02",
            "--already-open",
            "--db", str(db),
            "--out-dir", str(tmp_path / "calendars"),
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW + timedelta(minutes=5),
        sleep=lambda s: None,
    )
    assert code == 0
    # Jan 4 is calendar-unavailable but explicitly requested; Jan 1/3 not searched.
    assert source.calls == {date(2027, 1, 2): 1, date(2027, 1, 4): 1}
    summary = json.loads(log.read_text().splitlines()[0])
    assert summary["ok"] is True
    assert summary["dates"] == 2
    assert summary["selected_dates"] == ["2027-01-02", "2027-01-04"]
    assert summary["statuses"]["verified"] == 1
    assert summary["statuses"]["no_direct_offer"] == 1
    with TravelStore(db) as store:
        latest = {
            item.travel_date: item
            for item in store.load_calendar_verifications(
                origin="MOW", destination="AYT", latest_only=True
            )
        }
    assert date(2027, 1, 1) not in latest
    assert date(2027, 1, 3) not in latest
    assert latest[date(2027, 1, 4)].status is VerificationStatus.VERIFIED


def test_verifier_explicit_dates_works_without_calendar_observation(tmp_path):
    db = tmp_path / "travel.db"
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    log = tmp_path / "verify.jsonl"
    code = tutu_calendar_verify.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--start", "2027-01-01",
            "--end", "2027-01-02",
            "--dates", "2027-01-02",
            "--already-open",
            "--db", str(db),
            "--out-dir", str(tmp_path / "calendars"),
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        clock=lambda: _NOW + timedelta(minutes=5),
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.calls == {date(2027, 1, 2): 1}
    with TravelStore(db) as store:
        verifications = store.load_calendar_verifications(
            origin="MOW", destination="AYT"
        )
    assert len(verifications) == 1
    assert verifications[0].observation_id is None
    assert verifications[0].status is VerificationStatus.NO_DIRECT_OFFER


def test_verifier_rejects_bad_explicit_date_arguments(tmp_path, capsys):
    for extra in (
        ["--dates", "2027-01-03"],
        ["--dates", "2027-01-03", "--all"],
        ["--dates", "not-a-date"],
    ):
        code = tutu_calendar_verify.main(
            [
                "--seat", "seat2",
                "--origin", "MOW",
                "--destination", "AYT",
                "--start", "2027-01-01",
                "--end", "2027-01-02",
                *extra,
                "--db", str(tmp_path / "travel.db"),
            ],
            load_seat=lambda path, sid: _seat(),
            sleep=lambda s: None,
        )
        assert code == 2
        assert capsys.readouterr().err
