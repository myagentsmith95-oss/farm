"""Shared factories for travel domain tests."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from farm.travel.model import (
    Airport,
    BaggageRule,
    Cabin,
    FlightSegment,
    LegOffer,
    Money,
    TimeWindow,
)

VKO = Airport("VKO", "MOW", "Europe/Moscow", "RU")
SVO = Airport("SVO", "MOW", "Europe/Moscow", "RU")
IST = Airport("IST", "IST", "Europe/Istanbul", "TR")
SAW = Airport("SAW", "IST", "Europe/Istanbul", "TR")
AYT = Airport("AYT", "AYT", "Europe/Istanbul", "TR")

JAN = (date(2027, 1, 1), date(2027, 1, 31))
WINDOW_9_14 = TimeWindow(time(9, 0), time(14, 0))


def local_dt(day: date, hour: int, minute: int = 0, tz: str = "Europe/Moscow") -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo(tz))


def offer(
    *,
    source: str = "tutu",
    origin: Airport = VKO,
    destination: Airport = AYT,
    day: date = date(2027, 1, 9),
    depart: tuple[int, int] = (11, 20),
    duration_minutes: int = 310,
    carrier: str = "Pobeda",
    price_minor: int = 653500,
    currency: str = "RUB",
    stops: int = 0,
    flight_number: str | None = None,
    baggage: BaggageRule | None = None,
    fare_key: str = "standard",
    segments: tuple[FlightSegment, ...] = (),
    retrieved_at: datetime | None = None,
    confidence: float = 1.0,
    evidence_ref: str | None = None,
    passengers: int = 1,
    cabin: Cabin = Cabin.ECONOMY,
) -> LegOffer:
    depart_local = local_dt(day, depart[0], depart[1], tz=origin.timezone)
    arrive_local = depart_local + timedelta(minutes=duration_minutes)
    return LegOffer(
        source=source,
        origin=origin,
        destination=destination,
        depart_local=depart_local,
        arrive_local=arrive_local,
        carrier=carrier,
        price=Money(price_minor, currency),
        stops=stops,
        flight_number=flight_number,
        baggage=baggage or BaggageRule(),
        fare_key=fare_key,
        segments=segments,
        retrieved_at=retrieved_at,
        confidence=confidence,
        evidence_ref=evidence_ref,
        passengers=passengers,
        cabin=cabin,
    )


def now() -> datetime:
    return datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
