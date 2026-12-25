"""SQLite host store: schema, append-only batches, reconstruction, filters."""

import sqlite3
import stat
import threading
from datetime import date, datetime, timedelta, timezone

import pytest

from farm.travel.calendar import (
    CalendarPriceObservation,
    CalendarVerification,
    ObservationStatus,
    ScanRun,
    VerificationStatus,
)
from farm.travel.model import (
    BaggageRule,
    Cabin,
    Coverage,
    DateRange,
    FlightSegment,
    LegQuery,
    Money,
    QuoteBatch,
)
from farm.travel.store import SCHEMA, SCHEMA_VERSION, TravelStore
from tests.travel.helpers import AYT, VKO, WINDOW_9_14, local_dt, now, offer


def _query():
    return LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 1, 1), date(2027, 1, 31)),
        departure_window=WINDOW_9_14,
        direct_only=True,
    )


def test_store_creates_schema_indexes_owner_only_file(tmp_path):
    path = tmp_path / "travel.db"
    with TravelStore(path) as store:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert store.path == path
    db = sqlite3.connect(path)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        db.close()
    assert version == SCHEMA_VERSION == 4
    assert {
        "search_runs",
        "offers",
        "calendar_scan_runs",
        "calendar_price_observations",
        "calendar_verifications",
    } <= tables
    assert "idx_offers_route_date" in indexes
    assert "idx_offers_signature" in indexes
    assert "idx_calendar_route_date" in indexes
    assert "idx_calendar_verifications_route_date" in indexes


def test_save_and_load_round_trips_all_offer_fields(tmp_path):
    path = tmp_path / "travel.db"
    depart = local_dt(date(2027, 1, 9), 11, 20, "Europe/Moscow")
    segment = FlightSegment(
        carrier="Pobeda",
        origin=VKO,
        destination=AYT,
        depart_local=depart,
        arrive_local=depart.replace(hour=13, minute=40),
        flight_number="DP 421",
    )
    rich = offer(
        source="tutu",
        day=date(2027, 1, 9),
        depart=(11, 20),
        flight_number="dp 421",
        price_minor=653500,
        currency="RUB",
        baggage=BaggageRule(carry_on_kg=5, checked_kg=10, checked_included=True),
        fare_key="basic",
        segments=(segment,),
        retrieved_at=now(),
        confidence=0.98,
        passengers=1,
        cabin=Cabin.ECONOMY,
    )
    second = offer(day=date(2027, 1, 10), depart=(10, 0), price_minor=700000)
    batch = QuoteBatch(
        source="tutu",
        query=_query(),
        offers=(rich, second),
        coverage=Coverage(
            requested_dates=(date(2027, 1, 9), date(2027, 1, 10)),
            searched_dates=(date(2027, 1, 9), date(2027, 1, 10)),
            notes=("ok",),
            filters_approximate=True,
        ),
        retrieved_at=now(),
    )
    with TravelStore(path) as store:
        run_id = store.save_batch(batch)
        assert isinstance(run_id, str) and len(run_id) == 32
        loaded = store.load_offers()
    assert len(loaded) == 2
    by_price = {item.price.amount_minor: item for item in loaded}
    restored = by_price[653500]
    assert restored.source == "tutu"
    assert restored.origin == VKO
    assert restored.destination == AYT
    assert restored.depart_local == rich.depart_local
    assert restored.arrive_local == rich.arrive_local
    assert restored.carrier == "Pobeda"
    assert restored.flight_number == "DP 421"
    assert restored.stops == 0
    assert restored.price == rich.price
    assert restored.baggage == rich.baggage
    assert restored.fare_key == "basic"
    assert restored.segments == (segment,)
    assert restored.retrieved_at == now()
    assert restored.confidence == 0.98
    assert restored.passengers == 1
    assert restored.cabin == Cabin.ECONOMY
    assert by_price[700000].depart_date == date(2027, 1, 10)

    db = sqlite3.connect(path)
    try:
        run = db.execute(
            "SELECT source, offer_count FROM search_runs WHERE id = ?", (run_id,)
        ).fetchone()
    finally:
        db.close()
    assert run == ("tutu", 2)


def test_load_filters_by_origin_destination_dates_source_and_orders(tmp_path):
    a = offer(source="tutu", day=date(2027, 1, 9), price_minor=2000)
    b = offer(source="other", day=date(2027, 1, 10), price_minor=1000)
    c = offer(source="tutu", day=date(2027, 1, 12), origin=AYT, destination=VKO, price_minor=500)
    with TravelStore(tmp_path / "travel.db") as store:
        store.save_batch(
            QuoteBatch("tutu", _query(), (a,), Coverage(), now())
        )
        store.save_batch(
            QuoteBatch("other", _query(), (b, c), Coverage(), now())
        )
        assert len(store.load_offers()) == 3
        assert store.load_offers(origin="mow") == [a, b]
        assert store.load_offers(origin="VKO", destination="AYT") == [a, b]
        assert store.load_offers(date_start=date(2027, 1, 10)) == [b, c]
        assert store.load_offers(date_end=date(2027, 1, 10)) == [a, b]
        assert store.load_offers(source="tutu") == [a, c]
        assert store.load_offers(origin="MOW", destination="AYT", date_start=date(2027, 1, 9), date_end=date(2027, 1, 10), source="tutu") == [a]


def test_reopening_store_preserves_data(tmp_path):
    path = tmp_path / "travel.db"
    item = offer(day=date(2027, 1, 9))
    with TravelStore(path) as store:
        store.save_batch(QuoteBatch("tutu", _query(), (item,), Coverage(), now()))
    with TravelStore(path) as store:
        assert len(store.load_offers()) == 1


def test_rejects_unknown_schema_version(tmp_path):
    path = tmp_path / "bad.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    with pytest.raises(ValueError, match="schema version"):
        TravelStore(path)


def _observation(
    day: date,
    *,
    status: ObservationStatus = ObservationStatus.OBSERVED,
    price_minor: int | None = 500000,
    observed_at=None,
    origin_city: str = "MOW",
    destination_city: str = "HEL",
) -> CalendarPriceObservation:
    return CalendarPriceObservation(
        source="tutu",
        origin_city=origin_city,
        destination_city=destination_city,
        travel_date=day,
        status=status,
        observed_at=observed_at or now(),
        price=Money(price_minor, "RUB") if status is ObservationStatus.OBSERVED and price_minor is not None else None,
        confidence=0.95,
        evidence_ref="tutu-frame:1",
        notes=("test",),
    )


def test_calendar_scan_is_append_only_and_latest_view_wins(tmp_path):
    path = tmp_path / "travel.db"
    day = date(2027, 1, 1)
    first = ScanRun(
        source="tutu",
        origin_city="MOW",
        destination_city="HEL",
        date_start=day,
        date_end=day + timedelta(days=2),
        seat="seat2",
        retrieved_at=now(),
        observations=(
            _observation(day, price_minor=500000),
            _observation(day + timedelta(days=1), status=ObservationStatus.UNAVAILABLE),
            _observation(day + timedelta(days=2), status=ObservationStatus.FAILED),
        ),
        notes=("first",),
    )
    later = now() + timedelta(hours=1)
    second = ScanRun(
        source="tutu",
        origin_city="MOW",
        destination_city="HEL",
        date_start=day,
        date_end=day,
        seat="seat2",
        retrieved_at=later,
        observations=(_observation(day, price_minor=450000, observed_at=later),),
    )
    with TravelStore(path) as store:
        first_id = store.save_calendar_scan(first)
        second_id = store.save_calendar_scan(second)
        all_rows = store.load_calendar_observations(origin="MOW", destination="HEL")
        latest = store.load_calendar_observations(
            origin="MOW", destination="HEL", latest_only=True
        )
    assert len(first_id) == 32 and len(second_id) == 32
    assert len(all_rows) == 4
    assert [row.status for row in all_rows] == [
        ObservationStatus.OBSERVED,
        ObservationStatus.OBSERVED,
        ObservationStatus.UNAVAILABLE,
        ObservationStatus.FAILED,
    ]
    assert len(latest) == 3
    assert latest[0] == _observation(
        day, price_minor=450000, observed_at=later
    )
    assert latest[1].status is ObservationStatus.UNAVAILABLE
    assert latest[2].status is ObservationStatus.FAILED


def test_v1_database_upgrades_to_v2_preserving_offers(tmp_path):
    path = tmp_path / "v1.db"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE search_runs (
            id TEXT PRIMARY KEY, source TEXT NOT NULL, query_json TEXT NOT NULL,
            coverage_json TEXT NOT NULL, retrieved_at TEXT NOT NULL,
            offer_count INTEGER NOT NULL
        );
        PRAGMA user_version = 1;
        """
    )
    db.execute(
        "INSERT INTO search_runs VALUES ('old', 'tutu', '{}', '{}', '2027-01-01T00:00:00+00:00', 0)"
    )
    db.commit()
    db.close()
    with TravelStore(path) as store:
        assert store.load_offers() == []
        assert store.load_calendar_observations() == []
    db = sqlite3.connect(path)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT id FROM search_runs").fetchall() == [("old",)]
    finally:
        db.close()


def test_v2_database_upgrades_to_v3_with_verifications_table(tmp_path):
    path = tmp_path / "v2.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 2")
    db.commit()
    db.close()
    with TravelStore(path) as store:
        assert store.load_calendar_verifications() == []
    db = sqlite3.connect(path)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 4
        tables = {
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "calendar_verifications" in tables
    finally:
        db.close()


def test_calendar_verifications_append_link_and_latest_view(tmp_path):
    path = tmp_path / "travel.db"
    day = date(2027, 1, 1)
    scan = ScanRun(
        source="tutu",
        origin_city="MOW",
        destination_city="AYT",
        date_start=day,
        date_end=day,
        seat="seat2",
        retrieved_at=now(),
        observations=(_observation(day, destination_city="AYT"),),
    )
    batch = QuoteBatch(
        source="tutu",
        query=LegQuery("MOW", "AYT", DateRange(day, day), direct_only=True),
        offers=(offer(source="tutu", day=day, price_minor=1800000),),
        coverage=Coverage(),
        retrieved_at=now(),
    )
    later = datetime(2027, 1, 1, 13, 0, tzinfo=timezone.utc)
    earlier = datetime(2027, 1, 1, 12, 30, tzinfo=timezone.utc)
    with TravelStore(path) as store:
        store.save_calendar_scan(scan)
        ref = store.load_calendar_observation_refs(
            origin="MOW", destination="AYT", latest_only=True
        )[0]
        failed = CalendarVerification(
            observation_id=ref.id,
            source="tutu",
            origin_city="MOW",
            destination_city="AYT",
            travel_date=day,
            status=VerificationStatus.FAILED,
            verified_at=earlier,
            notes=("timeout",),
        )
        store.save_calendar_verification(failed)
        saved = store.save_batch_with_offer_ids(batch)
        assert len(saved.run_id) == 32
        assert len(saved.offer_ids) == 1
        verified = CalendarVerification(
            observation_id=ref.id,
            source="tutu",
            origin_city="MOW",
            destination_city="AYT",
            travel_date=day,
            status=VerificationStatus.VERIFIED,
            verified_at=later,
            search_run_id=saved.run_id,
            offer_id=saved.offer_ids[0],
        )
        store.save_calendar_verification(verified)
        all_rows = store.load_calendar_verifications(
            origin="MOW", destination="AYT"
        )
        latest = store.load_calendar_verifications(
            origin="MOW", destination="AYT", latest_only=True
        )
        loaded_offer = store.load_offer_by_id(saved.offer_ids[0])
    assert [row.status for row in all_rows] == [
        VerificationStatus.FAILED,
        VerificationStatus.VERIFIED,
    ]
    assert latest == [verified]
    assert loaded_offer is not None and loaded_offer.price.amount_minor == 1800000


def test_concurrent_writers_serialize_with_wal(tmp_path):
    path = tmp_path / "travel.db"

    def write_batch(offset: int) -> None:
        with TravelStore(path) as store:
            for index in range(10):
                batch = QuoteBatch(
                    "tutu",
                    _query(),
                    (
                        offer(
                            day=date(2027, 1, 1) + timedelta(days=offset + index),
                            price_minor=1000 + offset * 100 + index,
                        ),
                    ),
                    Coverage(),
                    now(),
                )
                store.save_batch(batch)

    threads = [threading.Thread(target=write_batch, args=(offset,)) for offset in (0, 10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with TravelStore(path) as store:
        assert len(store.load_offers()) == 20


def test_v3_migration_preserves_linked_verifications(tmp_path):
    path = tmp_path / "v3.db"
    v3_schema = SCHEMA.replace(
        "observation_id TEXT REFERENCES calendar_price_observations(id) ON DELETE CASCADE,",
        "observation_id TEXT NOT NULL REFERENCES calendar_price_observations(id) ON DELETE CASCADE,",
    )
    db = sqlite3.connect(path)
    db.executescript(v3_schema)
    db.execute("PRAGMA user_version = 3")
    db.execute(
        "INSERT INTO calendar_scan_runs (id, source, origin_city, destination_city,"
        " date_start, date_end, seat, retrieved_at, notes_json)"
        " VALUES ('run', 'tutu', 'MOW', 'EVN', '2027-01-01', '2027-01-01',"
        " 'seat1', '2027-01-01T00:00:00+00:00', '[]')"
    )
    db.execute(
        "INSERT INTO calendar_price_observations (id, run_id, source,"
        " origin_city, destination_city, travel_date, status, price_minor,"
        " currency, observed_at, confidence, evidence_ref, notes_json)"
        " VALUES ('obs', 'run', 'tutu', 'MOW', 'EVN', '2027-01-01',"
        " 'observed', 1000, 'RUB', '2027-01-01T00:00:00+00:00', 1.0,"
        " 'frame', '[]')"
    )
    db.execute(
        "INSERT INTO calendar_verifications (id, observation_id, source,"
        " origin_city, destination_city, travel_date, status, verified_at,"
        " search_run_id, offer_id, notes_json)"
        " VALUES ('ver', 'obs', 'tutu', 'MOW', 'EVN', '2027-01-01',"
        " 'failed', '2027-01-01T01:00:00+00:00', NULL, NULL, '[]')"
    )
    db.commit()
    db.close()
    with TravelStore(path) as store:
        migrated = store.load_calendar_verifications(source="tutu")
        standalone = CalendarVerification(
            observation_id=None,
            source="pegasus",
            origin_city="AYT",
            destination_city="MOW",
            travel_date=date(2027, 1, 15),
            status=VerificationStatus.FAILED,
            verified_at=datetime(2027, 1, 1, 13, 0, tzinfo=timezone.utc),
        )
        store.save_calendar_verification(standalone)
        all_rows = store.load_calendar_verifications()
    assert migrated[0].observation_id == "obs"
    assert len(all_rows) == 2


def test_calendar_verification_can_be_standalone_for_gridless_source(tmp_path):
    with TravelStore(tmp_path / "travel.db") as store:
        verification = CalendarVerification(
            observation_id=None,
            source="pegasus",
            origin_city="AYT",
            destination_city="MOW",
            travel_date=date(2027, 1, 15),
            status=VerificationStatus.FAILED,
            verified_at=datetime(2027, 1, 1, 13, 0, tzinfo=timezone.utc),
            notes=("no price calendar",),
        )
        store.save_calendar_verification(verification)
        loaded = store.load_calendar_verifications(source="pegasus")
    assert loaded == [verification]
    assert loaded[0].observation_id is None


def test_calendar_verification_rejects_mismatched_links(tmp_path):
    path = tmp_path / "travel.db"
    day = date(2027, 1, 1)
    scan = ScanRun(
        source="tutu",
        origin_city="MOW",
        destination_city="AYT",
        date_start=day,
        date_end=day,
        seat="seat2",
        retrieved_at=now(),
        observations=(_observation(day, destination_city="AYT"),),
    )
    other_batch = QuoteBatch(
        source="tutu",
        query=LegQuery("MOW", "AYT", DateRange(day, day), direct_only=True),
        offers=(offer(source="tutu", day=day),),
        coverage=Coverage(),
        retrieved_at=now(),
    )
    with TravelStore(path) as store:
        store.save_calendar_scan(scan)
        ref = store.load_calendar_observation_refs(latest_only=True)[0]
        other_run = store.save_batch_with_offer_ids(other_batch)
        second_run = store.save_batch_with_offer_ids(other_batch)
    with pytest.raises(ValueError, match="does not match observation"):
        with TravelStore(path) as store:
            store.save_calendar_verification(
                CalendarVerification(
                    observation_id=ref.id,
                    source="tutu",
                    origin_city="MOW",
                    destination_city="HEL",
                    travel_date=day,
                    status=VerificationStatus.FAILED,
                    verified_at=datetime(2027, 1, 1, 13, 0, tzinfo=timezone.utc),
                )
            )
    with pytest.raises(ValueError, match="does not belong"):
        with TravelStore(path) as store:
            store.save_calendar_verification(
                CalendarVerification(
                    observation_id=ref.id,
                    source="tutu",
                    origin_city="MOW",
                    destination_city="AYT",
                    travel_date=day,
                    status=VerificationStatus.VERIFIED,
                    verified_at=datetime(2027, 1, 1, 13, 0, tzinfo=timezone.utc),
                    search_run_id=other_run.run_id,
                    offer_id=second_run.offer_ids[0],
                )
            )
