"""SQLite host store for normalized quote observations.

The phone side produces QuoteBatch objects; this module owns schema creation,
append-only persistence, indexing, and reconstruction into domain records.
Flight data lives in its own database under var/, separate from account
provenance.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

from farm.travel.model import (
    Airport,
    BaggageRule,
    Cabin,
    Coverage,
    FlightSegment,
    LegOffer,
    LegQuery,
    Money,
    QuoteBatch,
)
from farm.travel.ranking import offer_signature

SCHEMA_VERSION = 1
DEFAULT_DB = Path("var/travel.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS search_runs (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    query_json TEXT NOT NULL,
    coverage_json TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    offer_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS offers (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    origin_code TEXT NOT NULL,
    origin_city TEXT NOT NULL,
    origin_timezone TEXT NOT NULL,
    origin_country TEXT NOT NULL,
    destination_code TEXT NOT NULL,
    destination_city TEXT NOT NULL,
    destination_timezone TEXT NOT NULL,
    destination_country TEXT NOT NULL,
    depart_local TEXT NOT NULL,
    depart_utc TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    arrive_local TEXT NOT NULL,
    arrive_utc TEXT NOT NULL,
    carrier TEXT NOT NULL,
    flight_number TEXT,
    stops INTEGER NOT NULL,
    price_minor INTEGER NOT NULL,
    currency TEXT NOT NULL,
    baggage_json TEXT NOT NULL,
    fare_key TEXT NOT NULL,
    segments_json TEXT NOT NULL,
    retrieved_at TEXT,
    confidence REAL NOT NULL,
    evidence_ref TEXT,
    passengers INTEGER NOT NULL,
    cabin TEXT NOT NULL,
    signature_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offers_route_date
    ON offers(origin_city, destination_city, depart_date);
CREATE INDEX IF NOT EXISTS idx_offers_code_date
    ON offers(origin_code, destination_code, depart_date);
CREATE INDEX IF NOT EXISTS idx_offers_source_date
    ON offers(source, depart_date);
CREATE INDEX IF NOT EXISTS idx_offers_signature
    ON offers(signature_hash);
"""


def _airport_dict(airport: Airport) -> dict[str, str]:
    return {
        "code": airport.code,
        "city": airport.city,
        "timezone": airport.timezone,
        "country": airport.country,
    }


def _airport_from_dict(doc: dict[str, str]) -> Airport:
    return Airport(
        code=str(doc["code"]),
        city=str(doc["city"]),
        timezone=str(doc["timezone"]),
        country=str(doc.get("country", "")),
    )


def _offer_segments_json(offer: LegOffer) -> str:
    return json.dumps(
        [
            {
                "carrier": seg.carrier,
                "origin": _airport_dict(seg.origin),
                "destination": _airport_dict(seg.destination),
                "depart_local": seg.depart_local.isoformat(),
                "arrive_local": seg.arrive_local.isoformat(),
                "flight_number": seg.flight_number,
            }
            for seg in offer.segments
        ],
        separators=(",", ":"),
    )


def _offer_segments_from_json(raw: str) -> tuple[FlightSegment, ...]:
    docs = json.loads(raw) if raw else []
    return tuple(
        FlightSegment(
            carrier=str(doc["carrier"]),
            origin=_airport_from_dict(doc["origin"]),
            destination=_airport_from_dict(doc["destination"]),
            depart_local=datetime.fromisoformat(str(doc["depart_local"])),
            arrive_local=datetime.fromisoformat(str(doc["arrive_local"])),
            flight_number=doc.get("flight_number"),
        )
        for doc in docs
    )


def _coverage_to_dict(coverage: Coverage) -> dict[str, object]:
    return {
        "requested_dates": [d.isoformat() for d in coverage.requested_dates],
        "searched_dates": [d.isoformat() for d in coverage.searched_dates],
        "failed_dates": [d.isoformat() for d in coverage.failed_dates],
        "notes": list(coverage.notes),
        "filters_approximate": coverage.filters_approximate,
    }


def _query_to_dict(query: LegQuery) -> dict[str, object]:
    window = query.departure_window
    return {
        "origin": query.origin,
        "destination": query.destination,
        "dates_start": query.dates.start.isoformat(),
        "dates_end": query.dates.end.isoformat(),
        "departure_window": (
            [window.start.isoformat(), window.end.isoformat()] if window else None
        ),
        "direct_only": query.direct_only,
        "passengers": query.passengers,
        "cabin": query.cabin.value,
        "checked_baggage": query.checked_baggage,
    }


class TravelStore:
    """Append-only quote store; pass ':memory:' in tests for ephemeral storage."""

    def __init__(self, path: str | Path = DEFAULT_DB) -> None:
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._init_schema()
        if str(path) != ":memory:":
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def _init_schema(self) -> None:
        version = int(self._db.execute("PRAGMA user_version").fetchone()[0])
        if version not in (0, SCHEMA_VERSION):
            raise ValueError(f"unsupported travel schema version: {version}")
        self._db.executescript(SCHEMA)
        self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "TravelStore":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def save_batch(self, batch: QuoteBatch) -> str:
        """Persist one quote batch and return its run id."""
        run_id = uuid.uuid4().hex
        query_json = json.dumps(_query_to_dict(batch.query), separators=(",", ":"))
        coverage_json = json.dumps(_coverage_to_dict(batch.coverage), separators=(",", ":"))
        with self._db:
            self._db.execute(
                "INSERT INTO search_runs (id, source, query_json, coverage_json,"
                " retrieved_at, offer_count) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    batch.source,
                    query_json,
                    coverage_json,
                    batch.retrieved_at.isoformat(),
                    len(batch.offers),
                ),
            )
            for offer in batch.offers:
                retrieved_at = (
                    offer.retrieved_at.isoformat() if offer.retrieved_at else None
                )
                baggage = {
                    "carry_on_kg": offer.baggage.carry_on_kg,
                    "checked_kg": offer.baggage.checked_kg,
                    "checked_included": offer.baggage.checked_included,
                }
                self._db.execute(
                    """
                    INSERT INTO offers (
                        id, run_id, source,
                        origin_code, origin_city, origin_timezone, origin_country,
                        destination_code, destination_city, destination_timezone,
                        destination_country,
                        depart_local, depart_utc, depart_date,
                        arrive_local, arrive_utc,
                        carrier, flight_number, stops,
                        price_minor, currency, baggage_json, fare_key,
                        segments_json, retrieved_at, confidence, evidence_ref,
                        passengers, cabin, signature_hash
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        uuid.uuid4().hex,
                        run_id,
                        offer.source,
                        offer.origin.code,
                        offer.origin.city,
                        offer.origin.timezone,
                        offer.origin.country,
                        offer.destination.code,
                        offer.destination.city,
                        offer.destination.timezone,
                        offer.destination.country,
                        offer.depart_local.isoformat(),
                        offer.depart_utc.isoformat(),
                        offer.depart_date.isoformat(),
                        offer.arrive_local.isoformat(),
                        offer.arrive_utc.isoformat(),
                        offer.carrier,
                        offer.flight_number,
                        offer.stops,
                        offer.price.amount_minor,
                        offer.price.currency,
                        json.dumps(baggage, separators=(",", ":")),
                        offer.fare_key,
                        _offer_segments_json(offer),
                        retrieved_at,
                        offer.confidence,
                        offer.evidence_ref,
                        offer.passengers,
                        offer.cabin.value,
                        offer_signature(offer),
                    ),
                )
        return run_id

    def load_offers(
        self,
        *,
        origin: str | None = None,
        destination: str | None = None,
        date_start: date | None = None,
        date_end: date | None = None,
        source: str | None = None,
    ) -> list[LegOffer]:
        query = """
            SELECT * FROM offers WHERE 1=1
        """
        args: list[object] = []
        if origin is not None:
            place = origin.strip().upper()
            query += " AND (origin_code = ? OR origin_city = ?)"
            args.extend([place, place])
        if destination is not None:
            place = destination.strip().upper()
            query += " AND (destination_code = ? OR destination_city = ?)"
            args.extend([place, place])
        if date_start is not None:
            query += " AND depart_date >= ?"
            args.append(date_start.isoformat())
        if date_end is not None:
            query += " AND depart_date <= ?"
            args.append(date_end.isoformat())
        if source is not None:
            query += " AND source = ?"
            args.append(source)
        query += " ORDER BY depart_utc, price_minor, id"
        rows = self._db.execute(query, args).fetchall()
        return [self._row_to_offer(row) for row in rows]

    @staticmethod
    def _row_to_offer(row: sqlite3.Row) -> LegOffer:
        baggage_doc = json.loads(row["baggage_json"])
        baggage = BaggageRule(
            carry_on_kg=baggage_doc.get("carry_on_kg"),
            checked_kg=baggage_doc.get("checked_kg"),
            checked_included=bool(baggage_doc.get("checked_included", False)),
        )
        origin = Airport(
            code=row["origin_code"],
            city=row["origin_city"],
            timezone=row["origin_timezone"],
            country=row["origin_country"],
        )
        destination = Airport(
            code=row["destination_code"],
            city=row["destination_city"],
            timezone=row["destination_timezone"],
            country=row["destination_country"],
        )
        retrieved_raw = row["retrieved_at"]
        retrieved_at = (
            datetime.fromisoformat(retrieved_raw)
            if retrieved_raw
            else None
        )
        return LegOffer(
            source=row["source"],
            origin=origin,
            destination=destination,
            depart_local=datetime.fromisoformat(row["depart_local"]),
            arrive_local=datetime.fromisoformat(row["arrive_local"]),
            carrier=row["carrier"],
            price=Money(int(row["price_minor"]), row["currency"]),
            stops=int(row["stops"]),
            flight_number=row["flight_number"],
            baggage=baggage,
            fare_key=row["fare_key"],
            segments=_offer_segments_from_json(row["segments_json"]),
            retrieved_at=retrieved_at,
            confidence=float(row["confidence"]),
            evidence_ref=row["evidence_ref"],
            passengers=int(row["passengers"]),
            cabin=Cabin(row["cabin"]),
        )

    def iter_offers(self) -> Iterator[LegOffer]:
        for offer in self.load_offers():
            yield offer
