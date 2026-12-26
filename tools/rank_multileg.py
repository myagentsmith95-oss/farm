#!/usr/bin/env python3
"""Rank multi-leg itineraries from stored verified offers.

Example: Moscow -> Tallinn via Antalya, using first-leg offers stored from
Tutu/Pegasus and second-leg offers stored from Pegasus/Wizz. Prices are
normalized to RUB with the owner-fixed comparison rate 1 EUR = 90 RUB.
"""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.travel.connections import build_connections  # noqa: E402
from farm.travel.model import ConnectionRule, Itinerary, LegOffer, Money  # noqa: E402
from farm.travel.ranking import offer_signature  # noqa: E402
from farm.travel.store import TravelStore  # noqa: E402

_EUR_RUB = 90


def _to_rub(offer: LegOffer) -> LegOffer:
    if offer.price.currency == "RUB":
        return offer
    if offer.price.currency == "EUR":
        return replace(
            offer, price=Money(offer.price.amount_minor * _EUR_RUB, "RUB")
        )
    raise ValueError(f"no fixed FX for {offer.price.currency}")


def _dedupe(offers: list[LegOffer]) -> list[LegOffer]:
    best: dict[str, LegOffer] = {}
    for offer in offers:
        key = offer_signature(offer)
        current = best.get(key)
        if current is None or offer.price.amount_minor < current.price.amount_minor:
            best[key] = offer
    return list(best.values())


def _format_duration(minutes: int) -> str:
    hours, mins = divmod(max(0, minutes), 60)
    return f"{hours}h {mins:02d}m"


def _format_price(price: Money) -> str:
    return f"{price.amount_minor // 100:,}".replace(",", " ") + f" {price.currency}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--hub", required=True)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
    parser.add_argument(
        "--db",
        action="append",
        default=None,
        help="SQLite travel DB; repeat to combine per-seat DBs",
    )
    parser.add_argument("--min-layover", type=int, default=120)
    parser.add_argument("--max-layover", type=int, default=24 * 60)
    parser.add_argument("--limit-per-day", type=int, default=10)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    try:
        start = date.fromisoformat(args.start)
        end = date.fromisoformat(args.end)
        if end < start:
            raise ValueError("--end must not be before --start")
    except ValueError as exc:
        print(f"bad query: {exc}", file=sys.stderr)
        return 2

    origin = args.origin.upper()
    hub = args.hub.upper()
    destination = args.destination.upper()
    db_paths = args.db or ["var/travel.db"]
    first_raw = []
    second_raw = []
    for db_path in db_paths:
        with TravelStore(db_path) as store:
            first_raw.extend(
                _to_rub(offer)
                for offer in store.load_offers(
                    origin=origin,
                    destination=hub,
                    date_start=start,
                    date_end=end,
                )
            )
            second_raw.extend(
                _to_rub(offer)
                for offer in store.load_offers(
                    origin=hub,
                    destination=destination,
                    date_start=start,
                    date_end=end + timedelta(days=1),
                )
            )
    first = _dedupe(first_raw)
    second = _dedupe(second_raw)
    rule = ConnectionRule(
        min_layover_minutes=args.min_layover,
        max_layover_minutes=args.max_layover,
        allow_airport_change=False,
        allow_carrier_change=True,
    )
    itineraries = build_connections(first, second, rule)
    ranked = sorted(
        itineraries,
        key=lambda item: (
            item.depart_local.date(),
            item.duration_minutes,
            item.total_price.amount_minor,
        ),
    )
    by_day: dict[date, list[Itinerary]] = {}
    for item in ranked:
        by_day.setdefault(item.depart_local.date(), []).append(item)

    lines = [
        f"# {origin} → {hub} → {destination}",
        "",
        "Ranked by total travel time, then price. Fixed comparison rate: "
        "1 EUR = 90 RUB. Separate tickets; same-airport connection enforced.",
        "",
    ]
    for day in sorted(by_day):
        lines.extend([f"## {day.isoformat()}", ""])
        lines.append(
            "| Rank | Travel time | Total price | Layover | Legs | Risks |"
        )
        lines.append("|---:|---|---:|---|---|---|")
        for index, item in enumerate(by_day[day][: args.limit_per_day], start=1):
            legs = " → ".join(
                f"{leg.origin.code}→{leg.destination.code} "
                f"{leg.depart_local:%H:%M}-{leg.arrive_local:%H:%M} "
                f"({leg.carrier})"
                for leg in item.legs
            )
            layovers = (
                ", ".join(f"{connection.layover_minutes // 60}h"
                          f"{connection.layover_minutes % 60:02d}m"
                          for connection in item.connections)
                or "—"
            )
            risks = ", ".join(sorted(flag.value for flag in item.risk_flags)) or "—"
            lines.append(
                f"| {index} | {_format_duration(item.duration_minutes)} | "
                f"{_format_price(item.total_price)} | {layovers} | {legs} | {risks} |"
            )
        lines.append("")
    output = "\n".join(lines) + "\n"
    print(output, end="")
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(output, encoding="utf-8")
        with path.with_suffix(".csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "depart_date",
                    "travel_time_minutes",
                    "total_price_minor",
                    "currency",
                    "layover_minutes",
                    "legs",
                    "risks",
                ]
            )
            for day in sorted(by_day):
                for item in by_day[day][: args.limit_per_day]:
                    writer.writerow(
                        [
                            day.isoformat(),
                            item.duration_minutes,
                            item.total_price.amount_minor,
                            item.total_price.currency,
                            ";".join(
                                str(connection.layover_minutes)
                                for connection in item.connections
                            ),
                            " -> ".join(
                                f"{leg.origin.code}-{leg.destination.code}"
                                for leg in item.legs
                            ),
                            ";".join(sorted(flag.value for flag in item.risk_flags)),
                        ]
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
