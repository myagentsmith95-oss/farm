"""Source-agnostic per-date calendar verification.

The CLI owns seat/session wiring and recovery; this module owns the repeated
attempt/link/append loop so Pegasus/Wizz adapters can reuse it later.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from farm.travel.calendar import CalendarVerification, VerificationStatus
from farm.travel.model import DateRange, LegQuery, QuoteBatch
from farm.travel.store import TravelStore
from farm.travel.verification import select_direct_offer


class VerificationSource(Protocol):
    def quotes_from_form(self, query: LegQuery) -> QuoteBatch: ...

    def return_to_search_form(self) -> object: ...


@dataclass(frozen=True)
class DateVerificationResult:
    verification: CalendarVerification
    attempts: dict[str, int]
    need_return: bool


def _empty_counts() -> dict[str, int]:
    return {status.value: 0 for status in VerificationStatus}


def verify_date(
    *,
    store: TravelStore,
    source: VerificationSource,
    observation_id: str | None,
    source_name: str,
    origin: str,
    destination: str,
    travel_date: date,
    retries: int,
    now: Callable[[], datetime],
    recover: Callable[[], None],
    need_return: bool,
) -> DateVerificationResult:
    """Run one date's verification attempts and append every outcome."""
    if retries < 0:
        raise ValueError("retries must not be negative")
    attempts = _empty_counts()
    query = LegQuery(
        origin,
        destination,
        DateRange(travel_date, travel_date),
        direct_only=True,
    )
    last: CalendarVerification | None = None
    for _ in range(1 + retries):
        try:
            if need_return:
                try:
                    source.return_to_search_form()
                except Exception:  # noqa: BLE001 - caller recovery decides
                    recover()
                    need_return = False
            batch = source.quotes_from_form(query)
            need_return = True
            selected = select_direct_offer(batch)
            saved = store.save_batch_with_offer_ids(batch)
            if selected is None:
                last = CalendarVerification(
                    observation_id=observation_id,
                    source=source_name,
                    origin_city=origin,
                    destination_city=destination,
                    travel_date=travel_date,
                    status=VerificationStatus.NO_DIRECT_OFFER,
                    verified_at=now(),
                    search_run_id=saved.run_id,
                    notes=("search found no direct non-separate offer",),
                )
            else:
                index, offer = selected
                last = CalendarVerification(
                    observation_id=observation_id,
                    source=source_name,
                    origin_city=origin,
                    destination_city=destination,
                    travel_date=travel_date,
                    status=VerificationStatus.VERIFIED,
                    verified_at=now(),
                    search_run_id=saved.run_id,
                    offer_id=saved.offer_ids[index],
                    notes=(
                        f"selected {offer.origin.code}->{offer.destination.code} "
                        f"{offer.carrier} {offer.price.amount_minor / 100:.2f} "
                        f"{offer.price.currency}",
                    ),
                )
            store.save_calendar_verification(last)
            attempts[last.status.value] += 1
            return DateVerificationResult(last, attempts, need_return)
        except Exception as exc:  # noqa: BLE001 - failed attempts are data too
            need_return = True
            last = CalendarVerification(
                observation_id=observation_id,
                source=source_name,
                origin_city=origin,
                destination_city=destination,
                travel_date=travel_date,
                status=VerificationStatus.FAILED,
                verified_at=now(),
                notes=(f"{type(exc).__name__}: {exc}",),
            )
            store.save_calendar_verification(last)
            attempts[VerificationStatus.FAILED.value] += 1
    if last is None:  # defensive; retries is non-negative so unreachable
        raise RuntimeError("verification produced no result")
    return DateVerificationResult(last, attempts, need_return)
