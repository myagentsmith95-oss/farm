"""Pure travel domain models for host-side flight analysis.

No device, OCR, app or storage imports live here. All records are immutable
and validation happens at construction time. Times are timezone-aware and
prices use integer minor currency units.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo


class Cabin(StrEnum):
    ECONOMY = "economy"
    BUSINESS = "business"
    FIRST = "first"


class ConnectionKind(StrEnum):
    SINGLE_TICKET = "single_ticket"
    SELF_TRANSFER = "self_transfer"


class RiskFlag(StrEnum):
    SEPARATE_TICKETS = "separate_tickets"
    BAGGAGE_RECHECK = "baggage_recheck"
    AIRPORT_CHANGE = "airport_change"
    CARRIER_CHANGE = "carrier_change"
    OVERNIGHT_LAYOVER = "overnight_layover"
    LONG_LAYOVER = "long_layover"


@dataclass(frozen=True)
class Money:
    """Amount in minor units (e.g. kopecks/cents) plus ISO-4217 currency."""

    amount_minor: int
    currency: str

    def __post_init__(self) -> None:
        if isinstance(self.amount_minor, bool) or not isinstance(self.amount_minor, int):
            raise ValueError("amount_minor must be an integer")
        if self.amount_minor < 0:
            raise ValueError("amount_minor must not be negative")
        if not isinstance(self.currency, str) or len(self.currency.strip()) != 3:
            raise ValueError("currency must be a 3-letter code")
        currency = self.currency.strip().upper()
        if not currency.isalpha():
            raise ValueError("currency must contain letters only")
        object.__setattr__(self, "currency", currency)

    @classmethod
    def from_major(cls, amount: str | int | Decimal, currency: str) -> "Money":
        """Build from a major-unit value without accepting binary floats."""
        if isinstance(amount, float):
            raise ValueError("use str/int/Decimal for money, not float")
        value = Decimal(str(amount))
        if value < 0:
            raise ValueError("amount must not be negative")
        minor = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return cls(minor, currency)

    def __add__(self, other: "Money") -> "Money":
        if not isinstance(other, Money):
            return NotImplemented
        if self.currency != other.currency:
            raise ValueError(
                f"cannot add money with different currencies: {self.currency} vs {other.currency}"
            )
        return Money(self.amount_minor + other.amount_minor, self.currency)

    def __mul__(self, count: int) -> "Money":
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("money multiplier must be a non-negative integer")
        return Money(self.amount_minor * count, self.currency)

    def __str__(self) -> str:
        return f"{self.amount_minor / 100:.2f} {self.currency}"


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True)
class Airport:
    code: str
    city: str
    timezone: str
    country: str = ""

    def __post_init__(self) -> None:
        code = self.code.strip().upper()
        city = self.city.strip().upper()
        timezone_name = self.timezone.strip()
        country = self.country.strip().upper()
        if not code:
            raise ValueError("airport code must not be empty")
        if not city:
            raise ValueError("airport city must not be empty")
        try:
            ZoneInfo(timezone_name)
        except Exception as exc:  # noqa: BLE001 - zoneinfo raises different errors
            raise ValueError(f"unknown airport timezone: {timezone_name!r}") from exc
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "city", city)
        object.__setattr__(self, "timezone", timezone_name)
        object.__setattr__(self, "country", country)

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("date range end must not be before start")

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def all_dates(self) -> tuple[date, ...]:
        days = (self.end - self.start).days + 1
        return tuple(self.start + timedelta(days=i) for i in range(days))


@dataclass(frozen=True)
class TimeWindow:
    """Inclusive same-day local-time window."""

    start: time
    end: time

    def __post_init__(self) -> None:
        if self.start.tzinfo is not None or self.end.tzinfo is not None:
            raise ValueError("time window endpoints must be naive local times")
        if self.end < self.start:
            raise ValueError("time window end must not be before start")

    def contains(self, value: datetime | time) -> bool:
        if isinstance(value, datetime):
            local = value.timetz().replace(tzinfo=None)
        else:
            local = value.replace(tzinfo=None)
        return self.start <= local <= self.end


@dataclass(frozen=True)
class BaggageRule:
    carry_on_kg: int | None = None
    checked_kg: int | None = None
    checked_included: bool = False

    def __post_init__(self) -> None:
        for name, kg in (("carry_on_kg", self.carry_on_kg), ("checked_kg", self.checked_kg)):
            if kg is not None and kg < 0:
                raise ValueError(f"{name} must not be negative")


@dataclass(frozen=True)
class FlightSegment:
    carrier: str
    origin: Airport
    destination: Airport
    depart_local: datetime
    arrive_local: datetime
    flight_number: str | None = None

    def __post_init__(self) -> None:
        if not self.carrier.strip():
            raise ValueError("segment carrier must not be empty")
        if not isinstance(self.origin, Airport) or not isinstance(self.destination, Airport):
            raise ValueError("segment airports must be Airport instances")
        _require_aware(self.depart_local, "depart_local")
        _require_aware(self.arrive_local, "arrive_local")
        if self.arrive_local <= self.depart_local:
            raise ValueError("segment arrival must be after departure")
        if self.flight_number is not None:
            object.__setattr__(self, "flight_number", self.flight_number.strip().upper() or None)

    @property
    def depart_utc(self) -> datetime:
        return self.depart_local.astimezone(timezone.utc)

    @property
    def arrive_utc(self) -> datetime:
        return self.arrive_local.astimezone(timezone.utc)


@dataclass(frozen=True)
class LegQuery:
    origin: str
    destination: str
    dates: DateRange
    departure_window: TimeWindow | None = None
    direct_only: bool = False
    passengers: int = 1
    cabin: Cabin = Cabin.ECONOMY
    checked_baggage: bool = False

    def __post_init__(self) -> None:
        origin = self.origin.strip().upper()
        destination = self.destination.strip().upper()
        if not origin or not destination:
            raise ValueError("origin and destination must not be empty")
        if self.passengers < 1:
            raise ValueError("passengers must be at least 1")
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "destination", destination)


@dataclass(frozen=True)
class LegOffer:
    """One-way offer from one source; connections across offers are built later."""

    source: str
    origin: Airport
    destination: Airport
    depart_local: datetime
    arrive_local: datetime
    carrier: str
    price: Money
    stops: int = 0
    flight_number: str | None = None
    baggage: BaggageRule = field(default_factory=BaggageRule)
    fare_key: str = "standard"
    segments: tuple[FlightSegment, ...] = ()
    retrieved_at: datetime | None = None
    confidence: float = 1.0
    evidence_ref: str | None = None
    passengers: int = 1
    cabin: Cabin = Cabin.ECONOMY

    def __post_init__(self) -> None:
        if not self.source.strip():
            raise ValueError("offer source must not be empty")
        if not self.carrier.strip():
            raise ValueError("offer carrier must not be empty")
        if not isinstance(self.origin, Airport) or not isinstance(self.destination, Airport):
            raise ValueError("offer airports must be Airport instances")
        if not isinstance(self.price, Money):
            raise ValueError("offer price must be Money")
        if not isinstance(self.baggage, BaggageRule):
            raise ValueError("offer baggage must be BaggageRule")
        _require_aware(self.depart_local, "depart_local")
        _require_aware(self.arrive_local, "arrive_local")
        if self.arrive_local <= self.depart_local:
            raise ValueError("offer arrival must be after departure")
        if self.stops < 0:
            raise ValueError("stops must not be negative")
        if self.passengers < 1:
            raise ValueError("passengers must be at least 1")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        if self.retrieved_at is not None:
            _require_aware(self.retrieved_at, "retrieved_at")
        if self.flight_number is not None:
            object.__setattr__(self, "flight_number", self.flight_number.strip().upper() or None)

    @property
    def depart_utc(self) -> datetime:
        return self.depart_local.astimezone(timezone.utc)

    @property
    def arrive_utc(self) -> datetime:
        return self.arrive_local.astimezone(timezone.utc)

    @property
    def depart_date(self) -> date:
        return self.depart_local.date()

    @property
    def duration_minutes(self) -> int:
        return int((self.arrive_utc - self.depart_utc).total_seconds() // 60)


@dataclass(frozen=True)
class ConnectionRule:
    min_layover_minutes: int = 120
    max_layover_minutes: int = 24 * 60
    airport_change_buffer_minutes: int = 120
    allow_airport_change: bool = True
    allow_carrier_change: bool = True
    long_layover_minutes: int = 12 * 60

    def __post_init__(self) -> None:
        if self.min_layover_minutes < 0:
            raise ValueError("min_layover_minutes must not be negative")
        if self.max_layover_minutes < self.min_layover_minutes:
            raise ValueError("max_layover_minutes must be >= min_layover_minutes")
        if self.airport_change_buffer_minutes < 0:
            raise ValueError("airport_change_buffer_minutes must not be negative")
        if self.long_layover_minutes < 0:
            raise ValueError("long_layover_minutes must not be negative")


@dataclass(frozen=True)
class Connection:
    city: str
    inbound_airport: Airport
    outbound_airport: Airport
    layover_minutes: int
    carrier_change: bool
    airport_change: bool
    overnight: bool = False

    def __post_init__(self) -> None:
        if not self.city.strip():
            raise ValueError("connection city must not be empty")
        if self.layover_minutes < 0:
            raise ValueError("layover_minutes must not be negative")


@dataclass(frozen=True)
class Itinerary:
    legs: tuple[LegOffer, ...]
    connections: tuple[Connection, ...] = ()
    ticket_kind: ConnectionKind = ConnectionKind.SINGLE_TICKET
    risk_flags: frozenset[RiskFlag] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.legs:
            raise ValueError("itinerary needs at least one leg")
        if len(self.legs) > 1 and len(self.connections) != len(self.legs) - 1:
            raise ValueError("multi-leg itinerary needs one Connection per leg join")
        if len(self.legs) == 1 and self.connections:
            raise ValueError("single-leg itinerary must not carry connections")

    @property
    def total_price(self) -> Money:
        total = self.legs[0].price
        for leg in self.legs[1:]:
            total = total + leg.price
        return total

    @property
    def origin(self) -> Airport:
        return self.legs[0].origin

    @property
    def destination(self) -> Airport:
        return self.legs[-1].destination

    @property
    def depart_local(self) -> datetime:
        return self.legs[0].depart_local

    @property
    def arrive_local(self) -> datetime:
        return self.legs[-1].arrive_local

    @property
    def duration_minutes(self) -> int:
        seconds = (self.arrive_local.astimezone(timezone.utc) - self.depart_local.astimezone(timezone.utc)).total_seconds()
        return int(seconds // 60)

    @property
    def sources(self) -> tuple[str, ...]:
        seen: list[str] = []
        for leg in self.legs:
            if leg.source not in seen:
                seen.append(leg.source)
        return tuple(seen)


@dataclass(frozen=True)
class Coverage:
    requested_dates: tuple[date, ...] = ()
    searched_dates: tuple[date, ...] = ()
    failed_dates: tuple[date, ...] = ()
    notes: tuple[str, ...] = ()
    filters_approximate: bool = False

    @property
    def missing_dates(self) -> tuple[date, ...]:
        searched = set(self.searched_dates)
        return tuple(d for d in self.requested_dates if d not in searched)

    @property
    def complete(self) -> bool:
        return not self.missing_dates and not self.failed_dates


@dataclass(frozen=True)
class QuoteBatch:
    source: str
    query: LegQuery
    offers: tuple[LegOffer, ...]
    coverage: Coverage
    retrieved_at: datetime

    def __post_init__(self) -> None:
        if not self.source.strip():
            raise ValueError("batch source must not be empty")
        _require_aware(self.retrieved_at, "retrieved_at")


@dataclass(frozen=True)
class TripRequest:
    origin: str
    destination: str
    dates: DateRange
    departure_window: TimeWindow | None = None
    via: tuple[str, ...] = ()
    direct_only: bool = False
    passengers: int = 1
    cabin: Cabin = Cabin.ECONOMY
    checked_baggage: bool = False
    max_results: int = 10

    def __post_init__(self) -> None:
        origin = self.origin.strip().upper()
        destination = self.destination.strip().upper()
        via = tuple(place.strip().upper() for place in self.via)
        if not origin or not destination:
            raise ValueError("origin and destination must not be empty")
        if any(not place for place in via):
            raise ValueError("via places must not be empty")
        if self.passengers < 1:
            raise ValueError("passengers must be at least 1")
        if self.max_results < 1:
            raise ValueError("max_results must be at least 1")
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "destination", destination)
        object.__setattr__(self, "via", via)

    def leg_queries(self) -> tuple[LegQuery, ...]:
        places = (self.origin, *self.via, self.destination)
        queries: list[LegQuery] = []
        for index, (origin, destination) in enumerate(zip(places, places[1:], strict=False)):
            queries.append(
                LegQuery(
                    origin=origin,
                    destination=destination,
                    dates=self.dates,
                    departure_window=self.departure_window if index == 0 else None,
                    direct_only=self.direct_only,
                    passengers=self.passengers,
                    cabin=self.cabin,
                    checked_baggage=self.checked_baggage,
                )
            )
        return tuple(queries)


@dataclass(frozen=True)
class LegCoverage:
    leg_index: int
    source: str
    coverage: Coverage


@dataclass(frozen=True)
class SearchReport:
    request: TripRequest
    itineraries: tuple[Itinerary, ...]
    coverage: tuple[LegCoverage, ...] = ()
    errors: tuple[str, ...] = ()
