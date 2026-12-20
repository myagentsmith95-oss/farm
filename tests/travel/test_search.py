"""TripSearch orchestration + FixtureQuoteSource seam."""

from datetime import date

import pytest

from farm.travel.model import (
    ConnectionKind,
    DateRange,
    LegCoverage,
    LegQuery,
    QuoteBatch,
    RiskFlag,
    TripRequest,
)
from farm.travel.search import TripSearch
from farm.travel.sources import FixtureQuoteSource
from tests.travel.helpers import AYT, IST, VKO, WINDOW_9_14, now, offer


def test_fixture_source_returns_route_date_offers_and_coverage():
    early = offer(day=date(2027, 1, 9), depart=(7, 0))
    valid = offer(day=date(2027, 1, 9), depart=(11, 20))
    wrong_route = offer(destination=IST)
    source = FixtureQuoteSource(
        name="tutu",
        offers=(early, valid, wrong_route),
        searched_dates=(date(2027, 1, 9),),
        failed_dates=(date(2027, 1, 10),),
        notes=("slider approximate",),
        filters_approximate=True,
        retrieved_at=now(),
    )
    query = LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 1, 9), date(2027, 1, 10)),
        departure_window=WINDOW_9_14,
        direct_only=True,
    )
    batch = source.quotes(query)
    assert isinstance(batch, QuoteBatch)
    assert batch.source == "tutu"
    assert batch.offers == (early, valid)
    assert batch.coverage.requested_dates == (date(2027, 1, 9), date(2027, 1, 10))
    assert batch.coverage.searched_dates == (date(2027, 1, 9),)
    assert batch.coverage.failed_dates == (date(2027, 1, 10),)
    assert batch.coverage.missing_dates == (date(2027, 1, 10),)
    assert batch.coverage.filters_approximate is True
    assert batch.coverage.notes == ("slider approximate",)


def test_direct_search_applies_exact_constraints_and_ranks():
    early = offer(day=date(2027, 1, 9), depart=(7, 0), price_minor=1000)
    with_stop = offer(day=date(2027, 1, 9), depart=(11, 0), stops=1, price_minor=1500)
    valid_cheap = offer(day=date(2027, 1, 9), depart=(11, 20), price_minor=653500)
    valid_mid = offer(day=date(2027, 1, 10), depart=(10, 0), price_minor=700000)
    source = FixtureQuoteSource("tutu", (early, with_stop, valid_cheap, valid_mid), retrieved_at=now())
    request = TripRequest(
        origin="MOW",
        destination="AYT",
        dates=DateRange(date(2027, 1, 9), date(2027, 1, 10)),
        departure_window=WINDOW_9_14,
        direct_only=True,
    )
    report = TripSearch([source]).search(request)
    assert [item.total_price.amount_minor for item in report.itineraries] == [653500, 700000]
    assert len(report.itineraries) == 2
    assert report.errors == ()
    assert len(report.coverage) == 1
    assert isinstance(report.coverage[0], LegCoverage)
    assert report.coverage[0].leg_index == 0
    assert report.coverage[0].source == "tutu"
    assert report.coverage[0].coverage.complete is True


def test_direct_search_respects_max_results():
    offers = tuple(
        offer(day=date(2027, 1, 9), depart=(9 + i, 0), price_minor=1000 * (i + 1))
        for i in range(3)
    )
    source = FixtureQuoteSource("tutu", offers, retrieved_at=now())
    request = TripRequest(
        origin="MOW", destination="AYT",
        dates=DateRange(date(2027, 1, 9), date(2027, 1, 9)),
        departure_window=WINDOW_9_14, direct_only=True, max_results=2,
    )
    report = TripSearch([source]).search(request)
    assert [item.total_price.amount_minor for item in report.itineraries] == [1000, 2000]


def test_via_search_builds_cross_carrier_self_transfer():
    inbound = offer(
        origin=VKO, destination=IST, day=date(2027, 1, 9),
        depart=(9, 0), duration_minutes=120, carrier="Pobeda", price_minor=500000,
    )
    outbound = offer(
        origin=IST, destination=AYT, day=date(2027, 1, 9),
        depart=(13, 0), duration_minutes=120, carrier="Southwind", price_minor=300000,
    )
    source = FixtureQuoteSource("tutu", (inbound, outbound), retrieved_at=now())
    request = TripRequest(
        origin="MOW", destination="AYT", via=("IST",),
        dates=DateRange(date(2027, 1, 9), date(2027, 1, 9)),
        departure_window=WINDOW_9_14, direct_only=True,
    )
    report = TripSearch([source]).search(request)
    assert len(report.itineraries) == 1
    itinerary = report.itineraries[0]
    assert itinerary.ticket_kind == ConnectionKind.SELF_TRANSFER
    assert itinerary.total_price.amount_minor == 800000
    assert RiskFlag.CARRIER_CHANGE in itinerary.risk_flags
    assert RiskFlag.SEPARATE_TICKETS in itinerary.risk_flags
    assert [c.leg_index for c in report.coverage] == [0, 1]
    assert report.errors == ()


def test_source_failure_is_reported_and_other_source_still_works():
    class BrokenSource:
        name = "broken"

        def quotes(self, query: LegQuery) -> QuoteBatch:
            raise RuntimeError("phone offline")

    valid = offer(day=date(2027, 1, 9), depart=(11, 20), price_minor=653500)
    good = FixtureQuoteSource("tutu", (valid,), retrieved_at=now())
    request = TripRequest(
        origin="MOW", destination="AYT",
        dates=DateRange(date(2027, 1, 9), date(2027, 1, 9)),
        departure_window=WINDOW_9_14, direct_only=True,
    )
    report = TripSearch([BrokenSource(), good]).search(request)
    assert [item.total_price.amount_minor for item in report.itineraries] == [653500]
    assert len(report.errors) == 1
    assert "broken" in report.errors[0]
    failed = [c for c in report.coverage if c.source == "broken"]
    assert failed and failed[0].coverage.searched_dates == ()
    assert failed[0].coverage.failed_dates == (date(2027, 1, 9),)
    ok = [c for c in report.coverage if c.source == "tutu"]
    assert ok and ok[0].coverage.complete is True


def test_multi_connection_and_empty_sources_rejected():
    request = TripRequest(
        origin="MOW", destination="AYT", via=("IST", "AYT"),
        dates=DateRange(date(2027, 1, 9), date(2027, 1, 9)),
    )
    with pytest.raises(ValueError, match="one connection"):
        TripSearch([FixtureQuoteSource("tutu", (), retrieved_at=now())]).search(request)
    with pytest.raises(ValueError, match="source"):
        TripSearch([])
