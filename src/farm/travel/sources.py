"""Quote source seam and deterministic fixture adapter for host tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Protocol, runtime_checkable

from farm.travel.filters import place_matches
from farm.travel.model import Coverage, LegOffer, LegQuery, QuoteBatch


@runtime_checkable
class QuoteSource(Protocol):
    """One flight-ticket app/source behind a single normalized quote method."""

    name: str

    def quotes(self, query: LegQuery) -> QuoteBatch: ...


@dataclass(frozen=True)
class FixtureQuoteSource:
    """Replay offers from memory; route/date filtering only.

    Time/direct/baggage/cabin constraints are deliberately left to the host
    planner so tests exercise exact local filtering too.
    """

    name: str
    offers: tuple[LegOffer, ...]
    searched_dates: tuple[date, ...] | None = None
    failed_dates: tuple[date, ...] = ()
    notes: tuple[str, ...] = ()
    filters_approximate: bool = False
    retrieved_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.retrieved_at is not None:
            if self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
                raise ValueError("retrieved_at must be timezone-aware")

    def quotes(self, query: LegQuery) -> QuoteBatch:
        requested = query.dates.all_dates()
        searched = (
            tuple(self.searched_dates) if self.searched_dates is not None else requested
        )
        offers = tuple(
            offer
            for offer in self.offers
            if place_matches(offer.origin, query.origin)
            and place_matches(offer.destination, query.destination)
            and query.dates.contains(offer.depart_date)
        )
        retrieved_at = self.retrieved_at or datetime.now(timezone.utc)
        return QuoteBatch(
            source=self.name,
            query=query,
            offers=offers,
            coverage=Coverage(
                requested_dates=requested,
                searched_dates=searched,
                failed_dates=self.failed_dates,
                notes=self.notes,
                filters_approximate=self.filters_approximate,
            ),
            retrieved_at=retrieved_at,
        )
