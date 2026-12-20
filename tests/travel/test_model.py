"""Travel domain model validation and invariants."""

from datetime import date, datetime, time, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from farm.travel.model import (
    Airport,
    Connection,
    ConnectionKind,
    ConnectionRule,
    Coverage,
    DateRange,
    Itinerary,
    LegOffer,
    LegQuery,
    Money,
    QuoteBatch,
    RiskFlag,
    TimeWindow,
    TripRequest,
)
from tests.travel.helpers import AYT, IST, VKO, WINDOW_9_14, offer


def test_money_operations_and_currency_safety():
    assert Money.from_major("6535", "rub") == Money(653500, "RUB")
    assert Money.from_major(Decimal("10.005"), "RUB").amount_minor == 1001
    assert Money(1000, "RUB") + Money(500, "rub") == Money(1500, "RUB")
    assert Money(1000, "RUB") * 2 == Money(2000, "RUB")
    with pytest.raises(ValueError, match="different currencies"):
        Money(1000, "RUB") + Money(1000, "USD")
    with pytest.raises(ValueError, match="float"):
        Money.from_major(1.5, "RUB")
    with pytest.raises(ValueError):
        Money(-1, "RUB")


def test_airport_normalizes_codes_and_validates_timezone():
    airport = Airport(" vko ", " mow ", "Europe/Moscow", "ru")
    assert airport.code == "VKO"
    assert airport.city == "MOW"
    assert airport.country == "RU"
    assert airport.zone == ZoneInfo("Europe/Moscow")
    with pytest.raises(ValueError, match="timezone"):
        Airport("XXX", "XXX", "Mars/Olympus")


def test_date_range_and_time_window_are_inclusive():
    dates = DateRange(date(2027, 1, 1), date(2027, 1, 3))
    assert dates.contains(date(2027, 1, 2))
    assert len(dates.all_dates()) == 3
    with pytest.raises(ValueError):
        DateRange(date(2027, 1, 2), date(2027, 1, 1))

    window = TimeWindow(time(9, 0), time(14, 0))
    assert window.contains(time(9, 0))
    assert window.contains(time(14, 0))
    assert not window.contains(time(14, 1))
    aware = datetime(2027, 1, 9, 9, 0, tzinfo=ZoneInfo("Europe/Moscow"))
    assert window.contains(aware)
    with pytest.raises(ValueError):
        TimeWindow(time(14, 0), time(9, 0))


def test_leg_offer_derives_utc_duration_and_date():
    item = offer(flight_number=" dp 421 ")
    assert item.flight_number == "DP 421"
    assert item.duration_minutes == 310
    assert item.depart_date == date(2027, 1, 9)
    assert item.depart_utc.tzinfo == timezone.utc
    assert item.depart_local.utcoffset() is not None
    with pytest.raises(ValueError, match="timezone-aware"):
        LegOffer(
            source="x",
            origin=VKO,
            destination=AYT,
            depart_local=datetime(2027, 1, 9, 11, 20),
            arrive_local=datetime(2027, 1, 9, 16, 30),
            carrier="Pobeda",
            price=Money(1, "RUB"),
        )


def test_leg_offer_rejects_negative_stops_and_bad_confidence():
    with pytest.raises(ValueError):
        offer(stops=-1)
    with pytest.raises(ValueError):
        LegOffer(
            source="x", origin=VKO, destination=AYT,
            depart_local=datetime(2027, 1, 9, 11, 20, tzinfo=ZoneInfo("Europe/Moscow")),
            arrive_local=datetime(2027, 1, 9, 16, 30, tzinfo=ZoneInfo("Europe/Moscow")),
            carrier="Pobeda", price=Money(1, "RUB"), confidence=1.5,
        )


def test_itinerary_totals_sources_and_connection_requirement():
    one = offer(source="tutu", price_minor=1000)
    two = offer(source="other", price_minor=2000, carrier="Other")
    single = ConnectionKind.SELF_TRANSFER
    with pytest.raises(ValueError, match="Connection"):
        Itinerary(legs=(one, two), ticket_kind=single)

    conn = Connection(
        city="IST",
        inbound_airport=IST,
        outbound_airport=IST,
        layover_minutes=180,
        carrier_change=True,
        airport_change=False,
    )
    itinerary = Itinerary(
        legs=(one, two),
        connections=(conn,),
        ticket_kind=single,
        risk_flags=frozenset({RiskFlag.SEPARATE_TICKETS}),
    )
    assert itinerary.total_price == Money(3000, "RUB")
    assert itinerary.sources == ("tutu", "other")
    assert itinerary.origin == one.origin
    assert itinerary.destination == two.destination
    assert itinerary.duration_minutes > 0


def test_trip_request_builds_via_leg_queries_and_applies_window_to_first_leg():
    request = TripRequest(
        origin=" mow ",
        destination="ayt",
        dates=DateRange(date(2027, 1, 1), date(2027, 1, 31)),
        departure_window=WINDOW_9_14,
        via=("ist",),
        direct_only=True,
        checked_baggage=True,
        max_results=3,
    )
    assert request.origin == "MOW"
    assert request.via == ("IST",)
    legs = request.leg_queries()
    assert len(legs) == 2
    assert (legs[0].origin, legs[0].destination) == ("MOW", "IST")
    assert legs[0].departure_window == WINDOW_9_14
    assert legs[1].departure_window is None
    assert all(leg.direct_only for leg in legs)
    assert all(leg.checked_baggage for leg in legs)
    with pytest.raises(ValueError):
        TripRequest("MOW", "AYT", DateRange(date(2027, 1, 1), date(2027, 1, 1)), passengers=0)


def test_coverage_reports_missing_and_failed_dates():
    coverage = Coverage(
        requested_dates=(date(2027, 1, 1), date(2027, 1, 2)),
        searched_dates=(date(2027, 1, 1),),
        failed_dates=(date(2027, 1, 2),),
    )
    assert coverage.missing_dates == (date(2027, 1, 2),)
    assert coverage.complete is False
    Coverage(
        requested_dates=(date(2027, 1, 1),),
        searched_dates=(date(2027, 1, 1),),
    ).complete is True


def test_quote_batch_and_connection_rule_validation():
    query = LegQuery("MOW", "AYT", DateRange(date(2027, 1, 1), date(2027, 1, 31)))
    with pytest.raises(ValueError, match="timezone-aware"):
        QuoteBatch("tutu", query, (), Coverage(), datetime(2027, 1, 1, 12, 0))
    with pytest.raises(ValueError):
        ConnectionRule(min_layover_minutes=500, max_layover_minutes=100)
