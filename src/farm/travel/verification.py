"""Verified off-calendar offer selection shared by calendar verification tools."""

from __future__ import annotations

from farm.travel.model import LegOffer, QuoteBatch

SEPARATE_TICKET_FARE_KEYS = frozenset({"tutu_separate_tickets"})


def is_direct_verifiable_offer(offer: LegOffer) -> bool:
    """A calendar confirmation must be a true direct, non-separate itinerary."""
    return (
        offer.stops == 0
        and offer.fare_key.strip().casefold() not in SEPARATE_TICKET_FARE_KEYS
    )


def select_direct_offer(batch: QuoteBatch) -> tuple[int, LegOffer] | None:
    """Return the cheapest direct, non-separate offer and its batch index."""
    candidates = [
        (index, offer)
        for index, offer in enumerate(batch.offers)
        if is_direct_verifiable_offer(offer)
    ]
    if not candidates:
        return None
    currencies = {offer.price.currency for _, offer in candidates}
    if len(currencies) > 1:
        raise ValueError(
            f"cannot select cheapest direct offer across currencies: {sorted(currencies)}"
        )
    return min(
        candidates,
        key=lambda pair: (
            pair[1].price.amount_minor,
            pair[1].depart_utc,
            pair[1].carrier,
            pair[0],
        ),
    )
