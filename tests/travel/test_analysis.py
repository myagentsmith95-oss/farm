"""Exact filtering, dedupe, ranking, date summaries, Pareto pruning."""

from datetime import date

import pytest

from farm.travel.filters import (
    filter_offers,
    itinerary_matches_request,
    offer_matches_query,
    place_matches,
)
from farm.travel.model import (
    BaggageRule,
    DateRange,
    Itinerary,
    LegQuery,
    RiskFlag,
    TripRequest,
)
from farm.travel.ranking import (
    cheapest_by_date,
    dedupe_itineraries,
    itinerary_signature,
    offer_signature,
    pareto_frontier,
    rank_itineraries,
    summarize_by_date,
)
from tests.travel.helpers import IST, VKO, WINDOW_9_14, offer


def _query(**kwargs):
    defaults = dict(
        origin="MOW",
        destination="AYT",
        dates=DateRange(date(2027, 1, 1), date(2027, 1, 31)),
        departure_window=WINDOW_9_14,
        direct_only=True,
    )
    defaults.update(kwargs)
    return LegQuery(**defaults)


def test_place_matches_city_or_airport_code():
    assert place_matches(VKO, "mow")
    assert place_matches(VKO, "vko")
    assert not place_matches(VKO, "svo")


def test_filter_enforces_exact_window_direct_stops_baggage_pax_cabin():
    good = offer(day=date(2027, 1, 9), depart=(11, 20))
    early = offer(day=date(2027, 1, 9), depart=(8, 59))
    late = offer(day=date(2027, 1, 9), depart=(14, 1))
    with_stop = offer(stops=1)
    wrong_route = offer(destination=IST)
    wrong_date = offer(day=date(2027, 2, 1))
    off = [good, early, late, with_stop, wrong_route, wrong_date]
    assert filter_offers(off, _query()) == (good,)
    assert filter_offers([with_stop], _query(direct_only=False)) == (with_stop,)
    no_bag = offer()
    bag = offer(baggage=BaggageRule(checked_included=True))
    assert filter_offers([no_bag, bag], _query(checked_baggage=True)) == (bag,)
    assert offer_matches_query(offer(passengers=2), _query()) is False
    assert offer_matches_query(offer(), _query(passengers=2)) is False


def test_windows_boundaries_and_itinerary_matches_request():
    start = offer(depart=(9, 0))
    end = offer(depart=(14, 0))
    query = _query()
    assert offer_matches_query(start, query)
    assert offer_matches_query(end, query)
    itinerary = Itinerary(legs=(start,))
    request = TripRequest(
        origin="MOW",
        destination="AYT",
        dates=DateRange(date(2027, 1, 1), date(2027, 1, 31)),
        departure_window=WINDOW_9_14,
        direct_only=True,
    )
    assert itinerary_matches_request(itinerary, request)
    assert itinerary_matches_request(Itinerary(legs=(offer(depart=(8, 0)),)), request) is False


def test_offer_signature_ignores_source_and_price_but_not_flight_details():
    a = offer(source="tutu", price_minor=1000, flight_number="DP 1")
    b = offer(source="other", price_minor=2000, flight_number="DP 1")
    c = offer(source="tutu", price_minor=1000, flight_number="DP 2")
    assert offer_signature(a) == offer_signature(b)
    assert offer_signature(a) != offer_signature(c)
    assert itinerary_signature(Itinerary(legs=(a,))) == itinerary_signature(Itinerary(legs=(b,)))


def test_dedupe_keeps_cheapest_representative():
    a = Itinerary(legs=(offer(source="tutu", price_minor=2000, flight_number="DP1"),))
    b = Itinerary(legs=(offer(source="other", price_minor=1000, flight_number="DP1"),))
    c = Itinerary(legs=(offer(price_minor=500, flight_number="DP2"),))
    result = dedupe_itineraries([a, b, c])
    assert len(result) == 2
    assert {item.total_price.amount_minor for item in result} == {1000, 500}


def test_rank_sorts_price_duration_risk_and_limit():
    cheap_slow = Itinerary(legs=(offer(price_minor=1000, duration_minutes=600),))
    cheap_fast = Itinerary(legs=(offer(price_minor=1000, duration_minutes=300),))
    risky = Itinerary(
        legs=(offer(price_minor=500, duration_minutes=300),),
        risk_flags=frozenset({RiskFlag.BAGGAGE_RECHECK}),
    )
    expired = Itinerary(legs=(offer(price_minor=900, duration_minutes=300),))
    ordered = rank_itineraries([cheap_slow, cheap_fast, risky, expired])
    assert [i.total_price.amount_minor for i in ordered] == [500, 900, 1000, 1000]
    assert ordered[2].duration_minutes == 300
    assert rank_itineraries([cheap_slow, cheap_fast], limit=1) == (cheap_fast,)
    with pytest.raises(ValueError):
        rank_itineraries([Itinerary(legs=(offer(currency="USD"),))], limit=0)


def test_mixed_currencies_rejected():
    with pytest.raises(ValueError, match="mixed currencies"):
        rank_itineraries(
            [
                Itinerary(legs=(offer(currency="RUB"),)),
                Itinerary(legs=(offer(currency="USD"),)),
            ]
        )


def test_cheapest_by_date_and_summary():
    d1a = Itinerary(legs=(offer(day=date(2027, 1, 9), price_minor=2000),))
    d1b = Itinerary(legs=(offer(day=date(2027, 1, 9), price_minor=1000),))
    d2 = Itinerary(legs=(offer(day=date(2027, 1, 10), price_minor=1500),))
    cheapest = cheapest_by_date([d1a, d1b, d2])
    assert cheapest[date(2027, 1, 9)] == d1b
    assert cheapest[date(2027, 1, 10)] == d2
    summary = summarize_by_date([d1a, d1b, d2])
    assert [row.date for row in summary] == [date(2027, 1, 9), date(2027, 1, 10)]
    assert summary[0].count == 2
    assert summary[0].cheapest == d1b


def test_pareto_frontier_drops_dominated_options():
    a = Itinerary(legs=(offer(price_minor=1000, duration_minutes=600),))
    b = Itinerary(legs=(offer(price_minor=1100, duration_minutes=500),))
    c = Itinerary(legs=(offer(price_minor=1200, duration_minutes=550),))
    d = Itinerary(legs=(offer(price_minor=1300, duration_minutes=450),))
    frontier = pareto_frontier([c, a, d, b])
    assert [item.total_price.amount_minor for item in frontier] == [1000, 1100, 1300]
