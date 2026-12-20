"""Exact local constraint filtering for host-side analysis.

Source apps may approximate filters (slider snapping, reset filters), so the
host always re-checks offers against the exact requested constraints.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from farm.travel.model import Airport, Itinerary, LegOffer, LegQuery, TripRequest


def place_matches(airport: Airport, place: str) -> bool:
    """Match an airport by IATA code or canonical city code."""
    wanted = place.strip().upper()
    return wanted in (airport.code, airport.city)


def offer_matches_query(offer: LegOffer, query: LegQuery) -> bool:
    if not place_matches(offer.origin, query.origin):
        return False
    if not place_matches(offer.destination, query.destination):
        return False
    if not query.dates.contains(offer.depart_date):
        return False
    if query.departure_window is not None and not query.departure_window.contains(
        offer.depart_local
    ):
        return False
    if query.direct_only and offer.stops != 0:
        return False
    if offer.passengers != query.passengers:
        return False
    if offer.cabin != query.cabin:
        return False
    if query.checked_baggage and not offer.baggage.checked_included:
        return False
    return True


def filter_offers(
    offers: Iterable[LegOffer], query: LegQuery
) -> tuple[LegOffer, ...]:
    return tuple(offer for offer in offers if offer_matches_query(offer, query))


def itinerary_matches_request(
    itinerary: Itinerary, request: TripRequest, leg_queries: tuple[LegQuery, ...] | None = None
) -> bool:
    """Check that an itinerary has the requested leg count and exact constraints."""
    queries = leg_queries or request.leg_queries()
    if len(itinerary.legs) != len(queries):
        return False
    return all(
        offer_matches_query(leg, query)
        for leg, query in zip(itinerary.legs, queries, strict=True)
    )


def dates_in_offer_range(offers: Iterable[LegOffer]) -> tuple[date, ...]:
    return tuple(sorted({offer.depart_date for offer in offers}))
