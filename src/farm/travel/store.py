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
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from farm.travel.calendar import (
    CalendarPriceObservation,
    CalendarVerification,
    ObservationStatus,
    ScanRun,
    VerificationStatus,
)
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

SCHEMA_VERSION = 4
DEFAULT_DB = Path("var/travel.db")


@dataclass(frozen=True)
class SavedBatch:
    run_id: str
    offer_ids: tuple[str, ...]


@dataclass(frozen=True)
class StoredCalendarObservation:
    id: str
    observation: CalendarPriceObservation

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
CREATE TABLE IF NOT EXISTS calendar_scan_runs (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    origin_city TEXT NOT NULL,
    destination_city TEXT NOT NULL,
    date_start TEXT NOT NULL,
    date_end TEXT NOT NULL,
    seat TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    notes_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_price_observations (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES calendar_scan_runs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    origin_city TEXT NOT NULL,
    destination_city TEXT NOT NULL,
    travel_date TEXT NOT NULL,
    status TEXT NOT NULL,
    price_minor INTEGER,
    currency TEXT,
    observed_at TEXT NOT NULL,
    confidence REAL NOT NULL,
    evidence_ref TEXT,
    notes_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calendar_route_date
    ON calendar_price_observations(origin_city, destination_city, travel_date);
CREATE INDEX IF NOT EXISTS idx_calendar_source_date
    ON calendar_price_observations(source, travel_date);
CREATE TABLE IF NOT EXISTS calendar_verifications (
    id TEXT PRIMARY KEY,
    observation_id TEXT REFERENCES calendar_price_observations(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    origin_city TEXT NOT NULL,
    destination_city TEXT NOT NULL,
    travel_date TEXT NOT NULL,
    status TEXT NOT NULL,
    verified_at TEXT NOT NULL,
    search_run_id TEXT REFERENCES search_runs(id) ON DELETE CASCADE,
    offer_id TEXT REFERENCES offers(id) ON DELETE CASCADE,
    notes_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calendar_verifications_route_date
    ON calendar_verifications(origin_city, destination_city, travel_date, verified_at);
CREATE INDEX IF NOT EXISTS idx_calendar_verifications_observation
    ON calendar_verifications(observation_id, verified_at);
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
        self._db = sqlite3.connect(str(path), timeout=30.0)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA busy_timeout = 30000")
        if str(path) != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        self._init_schema()
        if str(path) != ":memory:":
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def _migrate_v3_verifications_to_v4(self) -> None:
        """Allow standalone verifications for sources without price grids."""
        self._db.executescript(
            """
            CREATE TABLE calendar_verifications_v4 (
                id TEXT PRIMARY KEY,
                observation_id TEXT REFERENCES calendar_price_observations(id) ON DELETE CASCADE,
                source TEXT NOT NULL,
                origin_city TEXT NOT NULL,
                destination_city TEXT NOT NULL,
                travel_date TEXT NOT NULL,
                status TEXT NOT NULL,
                verified_at TEXT NOT NULL,
                search_run_id TEXT REFERENCES search_runs(id) ON DELETE CASCADE,
                offer_id TEXT REFERENCES offers(id) ON DELETE CASCADE,
                notes_json TEXT NOT NULL
            );
            INSERT INTO calendar_verifications_v4 (
                id, observation_id, source, origin_city, destination_city,
                travel_date, status, verified_at, search_run_id, offer_id, notes_json
            )
            SELECT id, observation_id, source, origin_city, destination_city,
                   travel_date, status, verified_at, search_run_id, offer_id, notes_json
            FROM calendar_verifications;
            DROP TABLE calendar_verifications;
            ALTER TABLE calendar_verifications_v4 RENAME TO calendar_verifications;
            """
        )
        self._db.commit()

    def _init_schema(self) -> None:
        version = int(self._db.execute("PRAGMA user_version").fetchone()[0])
        if version not in (0, 1, 2, 3, SCHEMA_VERSION):
            raise ValueError(f"unsupported travel schema version: {version}")
        if version == 3:
            self._migrate_v3_verifications_to_v4()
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
        return self.save_batch_with_offer_ids(batch).run_id

    def save_batch_with_offer_ids(self, batch: QuoteBatch) -> SavedBatch:
        """Persist one quote batch and return run/offer ids in input order."""
        run_id = uuid.uuid4().hex
        offer_ids: list[str] = []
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
                offer_id = uuid.uuid4().hex
                offer_ids.append(offer_id)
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
                        offer_id,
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
        return SavedBatch(run_id, tuple(offer_ids))

    def save_calendar_scan(self, run: ScanRun) -> str:
        """Persist one calendar scan run and its observations append-only."""
        run_id = uuid.uuid4().hex
        with self._db:
            self._db.execute(
                "INSERT INTO calendar_scan_runs (id, source, origin_city,"
                " destination_city, date_start, date_end, seat, retrieved_at,"
                " notes_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    run.source,
                    run.origin_city,
                    run.destination_city,
                    run.date_start.isoformat(),
                    run.date_end.isoformat(),
                    run.seat,
                    run.retrieved_at.isoformat(),
                    json.dumps(list(run.notes), ensure_ascii=False, separators=(",", ":")),
                ),
            )
            for observation in run.observations:
                price_minor = (
                    observation.price.amount_minor
                    if observation.price is not None
                    else None
                )
                currency = (
                    observation.price.currency
                    if observation.price is not None
                    else None
                )
                self._db.execute(
                    """
                    INSERT INTO calendar_price_observations (
                        id, run_id, source, origin_city, destination_city,
                        travel_date, status, price_minor, currency, observed_at,
                        confidence, evidence_ref, notes_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uuid.uuid4().hex,
                        run_id,
                        observation.source,
                        observation.origin_city,
                        observation.destination_city,
                        observation.travel_date.isoformat(),
                        observation.status.value,
                        price_minor,
                        currency,
                        observation.observed_at.isoformat(),
                        observation.confidence,
                        observation.evidence_ref,
                        json.dumps(
                            list(observation.notes),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    ),
                )
        return run_id

    def load_calendar_observations(
        self,
        *,
        origin: str | None = None,
        destination: str | None = None,
        date_start: date | None = None,
        date_end: date | None = None,
        source: str | None = None,
        latest_only: bool = False,
    ) -> list[CalendarPriceObservation]:
        query = "SELECT * FROM calendar_price_observations WHERE 1=1"
        args: list[object] = []
        if origin is not None:
            query += " AND origin_city = ?"
            args.append(origin.strip().upper())
        if destination is not None:
            query += " AND destination_city = ?"
            args.append(destination.strip().upper())
        if date_start is not None:
            query += " AND travel_date >= ?"
            args.append(date_start.isoformat())
        if date_end is not None:
            query += " AND travel_date <= ?"
            args.append(date_end.isoformat())
        if source is not None:
            query += " AND source = ?"
            args.append(source)
        query += " ORDER BY travel_date, observed_at, id"
        rows = self._db.execute(query, args).fetchall()
        observations = [self._row_to_calendar_observation(row) for row in rows]
        if not latest_only:
            return observations
        latest: dict[
            tuple[str, str, str, date], CalendarPriceObservation
        ] = {}
        for observation in observations:
            key = (
                observation.source,
                observation.origin_city,
                observation.destination_city,
                observation.travel_date,
            )
            current = latest.get(key)
            if current is None or observation.observed_at >= current.observed_at:
                latest[key] = observation
        return [latest[key] for key in sorted(latest)]

    def load_calendar_observation_refs(
        self,
        *,
        origin: str | None = None,
        destination: str | None = None,
        date_start: date | None = None,
        date_end: date | None = None,
        source: str | None = None,
        latest_only: bool = True,
    ) -> list[StoredCalendarObservation]:
        """Load calendar observations together with their row ids."""
        query = "SELECT * FROM calendar_price_observations WHERE 1=1"
        args: list[object] = []
        if origin is not None:
            query += " AND origin_city = ?"
            args.append(origin.strip().upper())
        if destination is not None:
            query += " AND destination_city = ?"
            args.append(destination.strip().upper())
        if date_start is not None:
            query += " AND travel_date >= ?"
            args.append(date_start.isoformat())
        if date_end is not None:
            query += " AND travel_date <= ?"
            args.append(date_end.isoformat())
        if source is not None:
            query += " AND source = ?"
            args.append(source)
        query += " ORDER BY travel_date, observed_at, id"
        rows = self._db.execute(query, args).fetchall()
        refs = [
            StoredCalendarObservation(
                id=str(row["id"]),
                observation=self._row_to_calendar_observation(row),
            )
            for row in rows
        ]
        if not latest_only:
            return refs
        latest: dict[tuple[str, str, str, date], StoredCalendarObservation] = {}
        for ref in refs:
            obs = ref.observation
            key = (obs.source, obs.origin_city, obs.destination_city, obs.travel_date)
            current = latest.get(key)
            if current is None or obs.observed_at >= current.observation.observed_at:
                latest[key] = ref
        return [latest[key] for key in sorted(latest)]

    def get_calendar_observation(self, observation_id: str) -> CalendarPriceObservation | None:
        row = self._db.execute(
            "SELECT * FROM calendar_price_observations WHERE id = ?",
            (observation_id,),
        ).fetchone()
        return self._row_to_calendar_observation(row) if row is not None else None

    def save_calendar_verification(self, verification: CalendarVerification) -> str:
        """Append one verification attempt linked to its observation/offer."""
        if verification.observation_id is not None:
            observation = self.get_calendar_observation(verification.observation_id)
            if observation is None:
                raise ValueError(
                    f"unknown calendar observation: {verification.observation_id!r}"
                )
            if (
                observation.source != verification.source
                or observation.origin_city != verification.origin_city
                or observation.destination_city != verification.destination_city
                or observation.travel_date != verification.travel_date
            ):
                raise ValueError("verification market/date does not match observation")
        if verification.search_run_id is not None:
            run = self._db.execute(
                "SELECT id FROM search_runs WHERE id = ?",
                (verification.search_run_id,),
            ).fetchone()
            if run is None:
                raise ValueError(
                    f"unknown search run: {verification.search_run_id!r}"
                )
        if verification.offer_id is not None:
            offer_row = self._db.execute(
                "SELECT run_id FROM offers WHERE id = ?",
                (verification.offer_id,),
            ).fetchone()
            if offer_row is None:
                raise ValueError(f"unknown offer: {verification.offer_id!r}")
            if str(offer_row["run_id"]) != verification.search_run_id:
                raise ValueError("verification offer does not belong to its search run")
        verification_id = uuid.uuid4().hex
        with self._db:
            self._db.execute(
                "INSERT INTO calendar_verifications (id, observation_id, source,"
                " origin_city, destination_city, travel_date, status, verified_at,"
                " search_run_id, offer_id, notes_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    verification_id,
                    verification.observation_id,
                    verification.source,
                    verification.origin_city,
                    verification.destination_city,
                    verification.travel_date.isoformat(),
                    verification.status.value,
                    verification.verified_at.isoformat(),
                    verification.search_run_id,
                    verification.offer_id,
                    json.dumps(
                        list(verification.notes),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                ),
            )
        return verification_id

    def load_calendar_verifications(
        self,
        *,
        origin: str | None = None,
        destination: str | None = None,
        date_start: date | None = None,
        date_end: date | None = None,
        source: str | None = None,
        observation_id: str | None = None,
        latest_only: bool = False,
    ) -> list[CalendarVerification]:
        query = "SELECT * FROM calendar_verifications WHERE 1=1"
        args: list[object] = []
        if origin is not None:
            query += " AND origin_city = ?"
            args.append(origin.strip().upper())
        if destination is not None:
            query += " AND destination_city = ?"
            args.append(destination.strip().upper())
        if date_start is not None:
            query += " AND travel_date >= ?"
            args.append(date_start.isoformat())
        if date_end is not None:
            query += " AND travel_date <= ?"
            args.append(date_end.isoformat())
        if source is not None:
            query += " AND source = ?"
            args.append(source)
        if observation_id is not None:
            query += " AND observation_id = ?"
            args.append(observation_id)
        query += " ORDER BY travel_date, verified_at, id"
        rows = self._db.execute(query, args).fetchall()
        verifications = [self._row_to_calendar_verification(row) for row in rows]
        if not latest_only:
            return verifications
        latest: dict[tuple[str, str, str, date], CalendarVerification] = {}
        for verification in verifications:
            key = (
                verification.source,
                verification.origin_city,
                verification.destination_city,
                verification.travel_date,
            )
            current = latest.get(key)
            if current is None or verification.verified_at >= current.verified_at:
                latest[key] = verification
        return [latest[key] for key in sorted(latest)]

    @staticmethod
    def _row_to_calendar_verification(
        row: sqlite3.Row,
    ) -> CalendarVerification:
        notes_doc = json.loads(row["notes_json"]) if row["notes_json"] else []
        return CalendarVerification(
            observation_id=(
                str(row["observation_id"])
                if row["observation_id"] is not None
                else None
            ),
            source=row["source"],
            origin_city=row["origin_city"],
            destination_city=row["destination_city"],
            travel_date=date.fromisoformat(row["travel_date"]),
            status=VerificationStatus(row["status"]),
            verified_at=datetime.fromisoformat(row["verified_at"]),
            search_run_id=row["search_run_id"],
            offer_id=row["offer_id"],
            notes=tuple(str(note) for note in notes_doc),
        )

    def load_offer_by_id(self, offer_id: str) -> LegOffer | None:
        row = self._db.execute(
            "SELECT * FROM offers WHERE id = ?", (offer_id,)
        ).fetchone()
        return self._row_to_offer(row) if row is not None else None

    @staticmethod
    def _row_to_calendar_observation(
        row: sqlite3.Row,
    ) -> CalendarPriceObservation:
        price: Money | None = None
        if row["price_minor"] is not None and row["currency"] is not None:
            price = Money(int(row["price_minor"]), str(row["currency"]))
        notes_doc = json.loads(row["notes_json"]) if row["notes_json"] else []
        return CalendarPriceObservation(
            source=row["source"],
            origin_city=row["origin_city"],
            destination_city=row["destination_city"],
            travel_date=date.fromisoformat(row["travel_date"]),
            status=ObservationStatus(row["status"]),
            observed_at=datetime.fromisoformat(row["observed_at"]),
            price=price,
            confidence=float(row["confidence"]),
            evidence_ref=row["evidence_ref"],
            notes=tuple(str(note) for note in notes_doc),
        )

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
