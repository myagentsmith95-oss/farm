"""Fare-calendar domain records, validation and Markdown rendering."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from farm.travel.calendar import (
    CalendarPriceObservation,
    CalendarVerification,
    ObservationStatus,
    ScanRun,
    VerificationStatus,
    render_fare_calendar_markdown,
)
from farm.travel.model import BaggageRule, LegOffer, Money
from tests.travel.helpers import AYT, VKO, local_dt, now


def _obs(
    day: date,
    *,
    status: ObservationStatus = ObservationStatus.OBSERVED,
    price_minor: int | None = 803800,
) -> CalendarPriceObservation:
    return CalendarPriceObservation(
        source="tutu",
        origin_city="mow",
        destination_city="hel",
        travel_date=day,
        status=status,
        observed_at=now(),
        price=Money(price_minor, "RUB") if price_minor is not None else None,
    )


def test_calendar_observation_requires_price_only_when_observed():
    item = _obs(date(2027, 1, 1))
    assert (item.origin_city, item.destination_city) == ("MOW", "HEL")
    with pytest.raises(ValueError, match="must carry a price"):
        _obs(date(2027, 1, 1), price_minor=None)
    with pytest.raises(ValueError, match="must not carry a price"):
        _obs(date(2027, 1, 1), status=ObservationStatus.UNAVAILABLE)
    with pytest.raises(ValueError, match="must not carry a price"):
        _obs(date(2027, 1, 1), status=ObservationStatus.FAILED, price_minor=500000)


def test_scan_run_rejects_mismatched_observation_market_or_dates():
    item = _obs(date(2027, 1, 1))
    run = ScanRun(
        source="tutu",
        origin_city="MOW",
        destination_city="HEL",
        date_start=date(2027, 1, 1),
        date_end=date(2027, 1, 31),
        seat="seat2",
        retrieved_at=now(),
        observations=(item,),
    )
    assert run.observations == (item,)
    with pytest.raises(ValueError, match="mismatch"):
        ScanRun(
            source="tutu",
            origin_city="HEL",
            destination_city="MOW",
            date_start=date(2027, 1, 1),
            date_end=date(2027, 1, 31),
            seat="seat2",
            retrieved_at=now(),
            observations=(item,),
        )
    with pytest.raises(ValueError, match="outside requested dates"):
        ScanRun(
            source="tutu",
            origin_city="MOW",
            destination_city="HEL",
            date_start=date(2027, 1, 2),
            date_end=date(2027, 1, 31),
            seat="seat2",
            retrieved_at=now(),
            observations=(item,),
        )


def test_render_fare_calendar_markdown_shows_cells_and_statuses():
    markdown = render_fare_calendar_markdown(
        (
            _obs(date(2027, 1, 1), price_minor=1999000),
            _obs(date(2027, 1, 2), status=ObservationStatus.UNAVAILABLE, price_minor=None),
            _obs(date(2027, 1, 3), status=ObservationStatus.FAILED, price_minor=None),
        ),
        origin_city="MOW",
        destination_city="HEL",
    )
    assert "# MOW → HEL" in markdown
    assert "## January 2027" in markdown
    assert "_Observed at: 2027-01-01T12:00:00+00:00_" in markdown
    assert "| Mon | Tue | Wed | Thu | Fri | Sat | Sun |" in markdown
    assert "1: 19 990 ₽" in markdown
    assert "2: —" in markdown
    assert "3: ?" in markdown
    assert "not verified checkout fares" in markdown


def _verification(
    day: date,
    *,
    status: VerificationStatus = VerificationStatus.VERIFIED,
    offer_id: str | None = "offer-1",
    run_id: str | None = "run-1",
    notes: tuple[str, ...] = (),
) -> CalendarVerification:
    return CalendarVerification(
        observation_id="obs-1",
        source="tutu",
        origin_city="MOW",
        destination_city="AYT",
        travel_date=day,
        status=status,
        verified_at=datetime(2027, 1, 1, 13, 0, tzinfo=timezone.utc),
        search_run_id=run_id,
        offer_id=offer_id,
        notes=notes,
    )


def test_calendar_verification_requires_links_by_status():
    verified = _verification(date(2027, 1, 1))
    assert verified.status is VerificationStatus.VERIFIED
    with pytest.raises(ValueError, match="search_run_id and offer_id"):
        _verification(date(2027, 1, 1), offer_id=None)
    with pytest.raises(ValueError, match="no_direct_offer"):
        _verification(
            date(2027, 1, 1),
            status=VerificationStatus.NO_DIRECT_OFFER,
            offer_id=None,
            run_id=None,
        )
    with pytest.raises(ValueError, match="must not point to an offer"):
        _verification(date(2027, 1, 1), status=VerificationStatus.FAILED)
    with pytest.raises(ValueError, match="must not point to an offer"):
        _verification(
            date(2027, 1, 1),
            status=VerificationStatus.NO_DIRECT_OFFER,
            offer_id="offer-1",
        )
    no_flight = _verification(
        date(2027, 1, 1),
        status=VerificationStatus.NO_FLIGHT,
        offer_id=None,
        run_id=None,
    )
    assert no_flight.status is VerificationStatus.NO_FLIGHT
    with pytest.raises(ValueError, match="must not link a search run"):
        _verification(
            date(2027, 1, 1),
            status=VerificationStatus.NO_FLIGHT,
            offer_id=None,
            run_id="run-1",
        )


def test_render_calendar_shows_verified_price_flight_and_timestamps():
    depart = local_dt(date(2027, 1, 1), 7, 0, "Europe/Moscow")
    offer_item = LegOffer(
        source="tutu",
        origin=VKO,
        destination=AYT,
        depart_local=depart,
        arrive_local=depart.replace(hour=11, minute=20),
        carrier="Pobeda",
        price=Money(1800000, "RUB"),
        stops=0,
        baggage=BaggageRule(checked_included=False),
        fare_key="tutu_visible",
    )
    markdown = render_fare_calendar_markdown(
        (
            _obs(date(2027, 1, 1), price_minor=1999000),
            _obs(
                date(2027, 1, 2),
                status=ObservationStatus.UNAVAILABLE,
                price_minor=None,
            ),
        ),
        origin_city="MOW",
        destination_city="AYT",
        verifications=(
            _verification(date(2027, 1, 1)),
            _verification(
                date(2027, 1, 2),
                status=VerificationStatus.FAILED,
                offer_id=None,
                run_id=None,
                notes=("ScreenTimeoutError: timeout",),
            ),
        ),
        offers_by_id={"offer-1": offer_item},
    )
    assert "1: 19 990 ₽ / ✓ 18 000 ₽" in markdown
    assert "2: — / !" in markdown
    assert "_Verified at: 2027-01-01T13:00:00+00:00_" in markdown
    assert "Pobeda VKO→AYT" in markdown
    assert "-1 990 ₽" in markdown
    assert "2027-01-01T13:00:00+00:00" in markdown
    assert "ScreenTimeoutError: timeout" in markdown


def test_render_calendar_shows_no_direct_offer_marker():
    markdown = render_fare_calendar_markdown(
        (_obs(date(2027, 1, 1), price_minor=1999000),),
        origin_city="MOW",
        destination_city="AYT",
        verifications=(
            _verification(
                date(2027, 1, 1),
                status=VerificationStatus.NO_DIRECT_OFFER,
                offer_id=None,
            ),
        ),
    )
    assert "1: 19 990 ₽ / ✗" in markdown
    assert "no_direct_offer" in markdown


def test_render_calendar_shows_no_flight_marker():
    markdown = render_fare_calendar_markdown(
        (_obs(date(2027, 1, 1), price_minor=1999000),),
        origin_city="MOW",
        destination_city="AYT",
        verifications=(
            _verification(
                date(2027, 1, 1),
                status=VerificationStatus.NO_FLIGHT,
                offer_id=None,
                run_id=None,
            ),
        ),
    )
    assert "1: 19 990 ₽ / ∅" in markdown
    assert "no_flight" in markdown
