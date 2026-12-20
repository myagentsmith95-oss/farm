"""Build self-transfer itineraries from separate inbound/outbound LegOffers.

Time-window join: offers are grouped by connecting city, outbound departures
are sorted by UTC time, and each inbound searches only the valid departure
range with binary search before exact airport/carrier/currency checks.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from farm.travel.model import (
    Airport,
    Connection,
    ConnectionKind,
    ConnectionRule,
    Itinerary,
    LegOffer,
    RiskFlag,
)


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _city_matches_connection(
    inbound_destination: Airport,
    outbound_origin: Airport,
    connection_city: str | None,
) -> bool:
    if inbound_destination.city.casefold() != outbound_origin.city.casefold():
        return False
    if connection_city is None:
        return True
    wanted = connection_city.strip().casefold()
    return wanted in {
        inbound_destination.city.casefold(),
        inbound_destination.code.casefold(),
        outbound_origin.city.casefold(),
        outbound_origin.code.casefold(),
    }


def build_connections(
    inbound_offers: Iterable[LegOffer],
    outbound_offers: Iterable[LegOffer],
    rule: ConnectionRule,
    *,
    connection_city: str | None = None,
) -> tuple[Itinerary, ...]:
    """Combine separate leg offers into self-transfer itineraries.

    Pairs are rejected when city does not match, layover is outside the
    effective window (including airport-change buffer), airport/carrier
    changes are disallowed, or currencies differ.
    """
    grouped: dict[str, list[tuple[datetime, LegOffer]]] = defaultdict(list)
    for outbound in outbound_offers:
        grouped[outbound.origin.city.casefold()].append(
            (_utc(outbound.depart_utc), outbound)
        )
    for items in grouped.values():
        items.sort(key=lambda pair: (pair[0], pair[1].carrier.casefold()))

    built: list[Itinerary] = []
    for inbound in inbound_offers:
        arrivals = _utc(inbound.arrive_utc)
        candidates = grouped.get(inbound.destination.city.casefold(), [])
        if not candidates:
            continue
        times = [item[0] for item in candidates]
        base_lo = arrivals + timedelta(minutes=rule.min_layover_minutes)
        base_hi = arrivals + timedelta(minutes=rule.max_layover_minutes)
        start = bisect_left(times, base_lo)
        end = bisect_right(times, base_hi)
        for _, outbound in candidates[start:end]:
            if not _city_matches_connection(
                inbound.destination, outbound.origin, connection_city
            ):
                continue
            if inbound.price.currency != outbound.price.currency:
                continue
            airport_change = inbound.destination.code != outbound.origin.code
            if airport_change and not rule.allow_airport_change:
                continue
            carrier_change = (
                inbound.carrier.strip().casefold() != outbound.carrier.strip().casefold()
            )
            if carrier_change and not rule.allow_carrier_change:
                continue
            layover = int((_utc(outbound.depart_utc) - arrivals).total_seconds() // 60)
            effective_min = rule.min_layover_minutes + (
                rule.airport_change_buffer_minutes if airport_change else 0
            )
            if layover < effective_min or layover > rule.max_layover_minutes:
                continue
            overnight = outbound.depart_local.date() > inbound.arrive_local.date()
            long_layover = layover > rule.long_layover_minutes
            flags = {
                RiskFlag.SEPARATE_TICKETS,
                RiskFlag.BAGGAGE_RECHECK,
            }
            if airport_change:
                flags.add(RiskFlag.AIRPORT_CHANGE)
            if carrier_change:
                flags.add(RiskFlag.CARRIER_CHANGE)
            if overnight:
                flags.add(RiskFlag.OVERNIGHT_LAYOVER)
            if long_layover:
                flags.add(RiskFlag.LONG_LAYOVER)
            connection = Connection(
                city=inbound.destination.city,
                inbound_airport=inbound.destination,
                outbound_airport=outbound.origin,
                layover_minutes=layover,
                carrier_change=carrier_change,
                airport_change=airport_change,
                overnight=overnight,
            )
            built.append(
                Itinerary(
                    legs=(inbound, outbound),
                    connections=(connection,),
                    ticket_kind=ConnectionKind.SELF_TRANSFER,
                    risk_flags=frozenset(flags),
                )
            )
    built.sort(
        key=lambda item: (
            item.total_price.amount_minor,
            item.duration_minutes,
            item.depart_local.astimezone(timezone.utc).isoformat(),
            item.legs[1].depart_utc.isoformat(),
        )
    )
    return tuple(built)
