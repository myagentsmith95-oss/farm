"""SQLite host store: schema, append-only batches, reconstruction, filters."""

import sqlite3
import stat
from datetime import date

import pytest

from farm.travel.model import (
    BaggageRule,
    Cabin,
    Coverage,
    DateRange,
    FlightSegment,
    LegQuery,
    QuoteBatch,
)
from farm.travel.store import SCHEMA_VERSION, TravelStore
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
    assert version == SCHEMA_VERSION == 1
    assert {"search_runs", "offers"} <= tables
    assert "idx_offers_route_date" in indexes
    assert "idx_offers_signature" in indexes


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
