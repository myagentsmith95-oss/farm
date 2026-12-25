"""Directed-market fare calendar domain records.

A calendar observation is a city-level advertised "from" price read from an
app date grid. It is deliberately separate from a flight offer: it carries no
airport, schedule, stops or baggage details.
"""

from __future__ import annotations

import calendar as month_calendar
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from farm.travel.model import LegOffer, Money


class ObservationStatus(StrEnum):
    OBSERVED = "observed"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


class VerificationStatus(StrEnum):
    VERIFIED = "verified"
    NO_DIRECT_OFFER = "no_direct_offer"
    NO_FLIGHT = "no_flight"
    FAILED = "failed"


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True)
class CalendarPriceObservation:
    source: str
    origin_city: str
    destination_city: str
    travel_date: date
    status: ObservationStatus
    observed_at: datetime
    price: Money | None = None
    confidence: float = 1.0
    evidence_ref: str | None = None
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        source = self.source.strip()
        origin = self.origin_city.strip().upper()
        destination = self.destination_city.strip().upper()
        if not source:
            raise ValueError("calendar observation source must not be empty")
        if not origin or not destination:
            raise ValueError("calendar observation markets must not be empty")
        if not isinstance(self.travel_date, date):
            raise ValueError("travel_date must be a date")
        _require_aware(self.observed_at, "observed_at")
        if not isinstance(self.status, ObservationStatus):
            raise ValueError("status must be an ObservationStatus")
        if self.status is ObservationStatus.OBSERVED and self.price is None:
            raise ValueError("observed calendar entry must carry a price")
        if self.status is not ObservationStatus.OBSERVED and self.price is not None:
            raise ValueError("non-observed calendar entry must not carry a price")
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError("confidence must be between 0 and 1")
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "origin_city", origin)
        object.__setattr__(self, "destination_city", destination)
        object.__setattr__(self, "notes", tuple(self.notes))


@dataclass(frozen=True)
class CalendarVerification:
    """One append-only verification attempt linked to a calendar observation.

    A verified record points at a saved search run and its selected offer;
    a failed/no-direct attempt keeps the link to the observation and, when a
    search completed, to the search run, preserving the failure history.
    """

    observation_id: str | None
    source: str
    origin_city: str
    destination_city: str
    travel_date: date
    status: VerificationStatus
    verified_at: datetime
    search_run_id: str | None = None
    offer_id: str | None = None
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        observation_id = (
            self.observation_id.strip() if self.observation_id is not None else None
        )
        source = self.source.strip()
        origin = self.origin_city.strip().upper()
        destination = self.destination_city.strip().upper()
        if observation_id == "":
            raise ValueError("verification observation_id must not be empty")
        if not source:
            raise ValueError("verification source must not be empty")
        if not origin or not destination:
            raise ValueError("verification markets must not be empty")
        if not isinstance(self.travel_date, date):
            raise ValueError("verification travel_date must be a date")
        _require_aware(self.verified_at, "verified_at")
        if not isinstance(self.status, VerificationStatus):
            raise ValueError("verification status must be a VerificationStatus")
        if self.status is VerificationStatus.VERIFIED and (
            not self.search_run_id or not self.offer_id
        ):
            raise ValueError("verified calendar entry needs search_run_id and offer_id")
        if self.status is VerificationStatus.NO_DIRECT_OFFER and not self.search_run_id:
            raise ValueError("no_direct_offer verification needs search_run_id")
        if self.status is VerificationStatus.NO_FLIGHT and self.search_run_id is not None:
            raise ValueError("no_flight verification must not link a search run")
        if self.status is not VerificationStatus.VERIFIED and self.offer_id is not None:
            raise ValueError("non-verified entry must not point to an offer")
        object.__setattr__(self, "observation_id", observation_id)
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "origin_city", origin)
        object.__setattr__(self, "destination_city", destination)
        object.__setattr__(self, "notes", tuple(self.notes))


@dataclass(frozen=True)
class ScanRun:
    source: str
    origin_city: str
    destination_city: str
    date_start: date
    date_end: date
    seat: str
    retrieved_at: datetime
    observations: tuple[CalendarPriceObservation, ...]
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        source = self.source.strip()
        origin = self.origin_city.strip().upper()
        destination = self.destination_city.strip().upper()
        seat = self.seat.strip()
        if not source:
            raise ValueError("scan run source must not be empty")
        if not origin or not destination:
            raise ValueError("scan run markets must not be empty")
        if not seat:
            raise ValueError("scan run seat must not be empty")
        if self.date_end < self.date_start:
            raise ValueError("scan run date_end must not be before date_start")
        _require_aware(self.retrieved_at, "retrieved_at")
        observations = tuple(self.observations)
        for observation in observations:
            if (
                observation.source != source
                or observation.origin_city != origin
                or observation.destination_city != destination
            ):
                raise ValueError("scan run observation source/market mismatch")
            if not (self.date_start <= observation.travel_date <= self.date_end):
                raise ValueError("scan run observation outside requested dates")
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "origin_city", origin)
        object.__setattr__(self, "destination_city", destination)
        object.__setattr__(self, "seat", seat)
        object.__setattr__(self, "observations", observations)
        object.__setattr__(self, "notes", tuple(self.notes))


def _format_price(price: Money) -> str:
    whole = price.amount_minor // 100
    cents = price.amount_minor % 100
    if price.currency == "RUB":
        result = f"{whole:,}".replace(",", " ") + " ₽"
    else:
        result = f"{whole:,}".replace(",", " ") + f" {price.currency}"
    if cents:
        result += f".{cents:02d}"
    return result


def _format_offer(offer: LegOffer) -> str:
    bag = "yes" if offer.baggage.checked_included else "no"
    return (
        f"{offer.carrier} {offer.origin.code}→{offer.destination.code}; "
        f"{offer.depart_local.strftime('%Y-%m-%d %H:%M')} → "
        f"{offer.arrive_local.strftime('%Y-%m-%d %H:%M')}; "
        f"{offer.stops} stops; bag {bag}; {offer.fare_key}"
    )


def _format_price_delta(calendar: Money | None, verified: Money | None) -> str:
    if calendar is None or verified is None or calendar.currency != verified.currency:
        return "—"
    delta = verified.amount_minor - calendar.amount_minor
    if delta == 0:
        return "0"
    sign = "+" if delta > 0 else "-"
    return sign + _format_price(Money(abs(delta), verified.currency))


def _escape_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def render_fare_calendar_markdown(
    observations: Iterable[CalendarPriceObservation],
    *,
    origin_city: str,
    destination_city: str,
    title: str | None = None,
    verifications: Iterable[CalendarVerification] = (),
    offers_by_id: Mapping[str, LegOffer] | None = None,
) -> str:
    """Render calendar observations plus linked verified search results."""
    items = tuple(observations)
    origin = origin_city.upper()
    destination = destination_city.upper()
    heading = title or f"{origin} → {destination}"
    lines = [f"# {heading}", ""]
    offers = offers_by_id or {}
    latest_verification: dict[date, CalendarVerification] = {}
    for verification in verifications:
        if (
            verification.origin_city != origin
            or verification.destination_city != destination
        ):
            continue
        current = latest_verification.get(verification.travel_date)
        if current is None or verification.verified_at >= current.verified_at:
            latest_verification[verification.travel_date] = verification
    by_month: dict[tuple[int, int], dict[date, CalendarPriceObservation]] = defaultdict(
        dict
    )
    for item in items:
        by_month[(item.travel_date.year, item.travel_date.month)][
            item.travel_date
        ] = item
    months = set(by_month) | {
        (day.year, day.month) for day in latest_verification
    }
    for year, month in sorted(months):
        month_name = month_calendar.month_name[month]
        obs_by_date = by_month.get((year, month), {})
        month_verifications = {
            day: verification
            for day, verification in latest_verification.items()
            if day.year == year and day.month == month
        }
        latest_observed = (
            max(item.observed_at for item in obs_by_date.values())
            if obs_by_date
            else None
        )
        lines.extend([f"## {month_name} {year}", ""])
        if latest_observed is not None:
            lines.append(f"_Observed at: {latest_observed.isoformat()}_")
        if month_verifications:
            latest_verified = max(
                item.verified_at for item in month_verifications.values()
            )
            lines.append(f"_Verified at: {latest_verified.isoformat()}_")
        if latest_observed is not None or month_verifications:
            lines.append("")
        lines.append("| Mon | Tue | Wed | Thu | Fri | Sat | Sun |")
        lines.append("|---|---|---|---|---|---|---|---|")
        first_weekday = date(year, month, 1).weekday()
        last_day = month_calendar.monthrange(year, month)[1]
        cells: list[str] = [""] * first_weekday
        for day in range(1, last_day + 1):
            travel_date = date(year, month, day)
            observation = obs_by_date.get(travel_date)
            if observation is None:
                cell = str(day)
            elif observation.status is ObservationStatus.OBSERVED and observation.price:
                cell = f"{day}: {_format_price(observation.price)}"
            elif observation.status is ObservationStatus.UNAVAILABLE:
                cell = f"{day}: —"
            else:
                cell = f"{day}: ?"
            cell_verification = month_verifications.get(travel_date)
            if cell_verification is not None:
                if cell_verification.status is VerificationStatus.VERIFIED:
                    offer = (
                        offers.get(cell_verification.offer_id)
                        if cell_verification.offer_id
                        else None
                    )
                    cell += f" / ✓ {_format_price(offer.price)}" if offer else " / ✓"
                elif cell_verification.status is VerificationStatus.NO_DIRECT_OFFER:
                    cell += " / ✗"
                elif cell_verification.status is VerificationStatus.NO_FLIGHT:
                    cell += " / ∅"
                else:
                    cell += " / !"
            cells.append(cell)
        while len(cells) % 7 != 0:
            cells.append("")
        for start in range(0, len(cells), 7):
            lines.append("| " + " | ".join(cells[start : start + 7]) + " |")
        lines.append("")
        if month_verifications:
            lines.append("### Verified search results")
            lines.append("")
            lines.append(
                "| Date | Calendar | Verified | Difference | Flight | Verified at | Status |"
            )
            lines.append("|---|---|---|---|---|---|---|")
            for detail_day in sorted(month_verifications):
                detail_verification = month_verifications[detail_day]
                observation = obs_by_date.get(detail_day)
                calendar_price = (
                    observation.price
                    if observation is not None
                    and observation.status is ObservationStatus.OBSERVED
                    else None
                )
                calendar_text = (
                    _format_price(calendar_price)
                    if calendar_price is not None
                    else (
                        "—"
                        if observation is not None
                        and observation.status is ObservationStatus.UNAVAILABLE
                        else "?" if observation is not None else "—"
                    )
                )
                offer = (
                    offers.get(detail_verification.offer_id)
                    if detail_verification.offer_id
                    else None
                )
                verified_price = offer.price if offer is not None else None
                status_text = detail_verification.status.value
                if detail_verification.notes:
                    status_text += ": " + "; ".join(detail_verification.notes)
                lines.append(
                    "| "
                    + " | ".join(
                        [
                            detail_day.isoformat(),
                            calendar_text,
                            _format_price(verified_price)
                            if verified_price is not None
                            else "—",
                            _format_price_delta(calendar_price, verified_price),
                            _escape_cell(_format_offer(offer))
                            if offer is not None
                            else "—",
                            detail_verification.verified_at.isoformat(),
                            _escape_cell(status_text),
                        ]
                    )
                    + " |"
                )
            lines.append("")
    if not by_month and not latest_verification:
        lines.append("_No calendar observations._")
        lines.append("")
    lines.append(
        "`—` unavailable; `?` scan failed; `/` separates calendar from verified; "
        "`✓` verified search result; `✗` no direct offer; `∅` no flight shown in calendar; `!` verification failed. "
        "Prices are lowest displayed app calendar from-prices and verified search "
        "results seen in the app, not verified checkout fares."
    )
    return "\n".join(lines) + "\n"
