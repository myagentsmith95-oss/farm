"""Dedupe, ranking, date summaries and Pareto pruning on host-side results."""

from __future__ import annotations

import hashlib
import heapq
import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timezone

from farm.travel.model import Itinerary, LegOffer


def _leg_signature_dict(leg: LegOffer) -> list[object]:
    baggage = leg.baggage
    return [
        leg.carrier.strip().casefold(),
        leg.flight_number or "",
        leg.origin.code,
        leg.destination.code,
        leg.depart_utc.isoformat(),
        leg.arrive_utc.isoformat(),
        leg.stops,
        leg.fare_key.strip().casefold(),
        baggage.carry_on_kg,
        baggage.checked_kg,
        baggage.checked_included,
        leg.passengers,
        leg.cabin.value,
        leg.price.currency,
    ]


def offer_signature(offer: LegOffer) -> str:
    payload = json.dumps(_leg_signature_dict(offer), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def itinerary_signature(itinerary: Itinerary) -> str:
    payload = json.dumps(
        [itinerary.ticket_kind.value, [_leg_signature_dict(leg) for leg in itinerary.legs]],
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _rank_key(itinerary: Itinerary) -> tuple[int, int, int, str, str]:
    return (
        itinerary.total_price.amount_minor,
        itinerary.duration_minutes,
        len(itinerary.risk_flags),
        itinerary.depart_local.astimezone(timezone.utc).isoformat(),
        itinerary_signature(itinerary),
    )


def _ensure_single_currency(itineraries: Iterable[Itinerary]) -> tuple[Itinerary, ...]:
    items = tuple(itineraries)
    currencies = {item.total_price.currency for item in items}
    if len(currencies) > 1:
        raise ValueError(
            f"cannot compare itineraries in mixed currencies: {sorted(currencies)}"
        )
    return items


def dedupe_itineraries(itineraries: Iterable[Itinerary]) -> tuple[Itinerary, ...]:
    """Keep the cheapest deterministic representative per itinerary signature."""
    best: dict[str, Itinerary] = {}
    for item in itineraries:
        sig = itinerary_signature(item)
        current = best.get(sig)
        if current is None or _rank_key(item) < _rank_key(current):
            best[sig] = item
    return tuple(best.values())


def rank_itineraries(
    itineraries: Iterable[Itinerary], *, limit: int | None = None
) -> tuple[Itinerary, ...]:
    items = _ensure_single_currency(itineraries)
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")
    if limit is not None and limit < len(items):
        selected = heapq.nsmallest(limit, items, key=_rank_key)
    else:
        selected = sorted(items, key=_rank_key)
    return tuple(selected)


def cheapest_by_date(itineraries: Iterable[Itinerary]) -> dict[date, Itinerary]:
    items = _ensure_single_currency(itineraries)
    cheapest: dict[date, Itinerary] = {}
    for item in items:
        day = item.depart_local.date()
        current = cheapest.get(day)
        if current is None or _rank_key(item) < _rank_key(current):
            cheapest[day] = item
    return dict(sorted(cheapest.items()))


@dataclass(frozen=True)
class DatePriceSummary:
    date: date
    cheapest: Itinerary
    count: int


def summarize_by_date(
    itineraries: Iterable[Itinerary],
) -> tuple[DatePriceSummary, ...]:
    items = _ensure_single_currency(itineraries)
    grouped: dict[date, list[Itinerary]] = defaultdict(list)
    for item in items:
        grouped[item.depart_local.date()].append(item)
    return tuple(
        DatePriceSummary(
            date=day,
            cheapest=rank_itineraries(group)[0],
            count=len(group),
        )
        for day, group in sorted(grouped.items())
    )


def pareto_frontier(itineraries: Iterable[Itinerary]) -> tuple[Itinerary, ...]:
    """Keep options not dominated on both price and total duration."""
    items = _ensure_single_currency(itineraries)
    ordered = sorted(
        items,
        key=lambda item: (
            item.total_price.amount_minor,
            item.duration_minutes,
            _rank_key(item),
        ),
    )
    frontier: list[Itinerary] = []
    best_duration: int | None = None
    for item in ordered:
        if best_duration is None or item.duration_minutes < best_duration:
            frontier.append(item)
            best_duration = item.duration_minutes
    return tuple(frontier)
