"""Self-transfer connection builder: layovers, risk flags, time-window join."""

from datetime import date

from farm.travel.connections import build_connections
from farm.travel.model import ConnectionKind, ConnectionRule, RiskFlag
from tests.travel.helpers import AYT, IST, SAW, VKO, offer


def _pair(
    *,
    inbound_depart=(11, 0),
    inbound_duration=180,
    outbound_depart=(17, 0),
    inbound_day=date(2027, 1, 9),
    outbound_day=None,
    inbound_dest=IST,
    outbound_origin=IST,
    inbound_carrier="Pobeda",
    outbound_carrier="Southwind",
    inbound_price=500000,
    outbound_price=300000,
):
    outbound_day = outbound_day or inbound_day
    inbound = offer(
        origin=VKO,
        destination=inbound_dest,
        day=inbound_day,
        depart=inbound_depart,
        duration_minutes=inbound_duration,
        carrier=inbound_carrier,
        price_minor=inbound_price,
    )
    outbound = offer(
        origin=outbound_origin,
        destination=AYT,
        day=outbound_day,
        depart=outbound_depart,
        duration_minutes=120,
        carrier=outbound_carrier,
        price_minor=outbound_price,
    )
    return inbound, outbound


def test_builds_self_transfer_with_layover_carrier_risk_and_total_price():
    inbound, outbound = _pair()
    rule = ConnectionRule(min_layover_minutes=120, max_layover_minutes=1440)
    result = build_connections([inbound], [outbound], rule, connection_city="IST")
    assert len(result) == 1
    itinerary = result[0]
    assert itinerary.ticket_kind == ConnectionKind.SELF_TRANSFER
    assert itinerary.total_price.amount_minor == 800000
    assert len(itinerary.connections) == 1
    connection = itinerary.connections[0]
    assert connection.city == "IST"
    assert connection.layover_minutes == 180
    assert connection.carrier_change is True
    assert connection.airport_change is False
    assert RiskFlag.SEPARATE_TICKETS in itinerary.risk_flags
    assert RiskFlag.BAGGAGE_RECHECK in itinerary.risk_flags
    assert RiskFlag.CARRIER_CHANGE in itinerary.risk_flags
    assert RiskFlag.AIRPORT_CHANGE not in itinerary.risk_flags


def test_rejects_too_short_and_too_long_layovers():
    inbound, outbound = _pair(inbound_depart=(11, 0), inbound_duration=180, outbound_depart=(13, 30))
    rule = ConnectionRule(min_layover_minutes=150, max_layover_minutes=1440)
    assert build_connections([inbound], [outbound], rule) == ()
    inbound, outbound = _pair(inbound_depart=(11, 0), inbound_duration=180, outbound_depart=(12, 30))
    rule = ConnectionRule(min_layover_minutes=30, max_layover_minutes=90)
    assert build_connections([inbound], [outbound], rule) == ()


def test_airport_change_requires_buffer_and_can_be_disallowed():
    inbound, outbound = _pair(
        inbound_depart=(11, 0), inbound_duration=180,
        outbound_depart=(16, 0), inbound_dest=IST, outbound_origin=SAW,
    )
    rule = ConnectionRule(
        min_layover_minutes=120,
        airport_change_buffer_minutes=120,
        allow_airport_change=True,
        allow_carrier_change=True,
    )
    # 11:00 + 3h = 14:00 arrival; 16:00 departure = 120min layover < 240 effective min.
    assert build_connections([inbound], [outbound], rule) == ()
    inbound2, outbound2 = _pair(
        inbound_depart=(11, 0), inbound_duration=180,
        outbound_depart=(18, 0), inbound_dest=IST, outbound_origin=SAW,
    )
    result = build_connections([inbound2], [outbound2], rule)
    assert len(result) == 1
    assert result[0].connections[0].airport_change is True
    assert RiskFlag.AIRPORT_CHANGE in result[0].risk_flags
    rule_no_change = ConnectionRule(allow_airport_change=False)
    assert build_connections([inbound2], [outbound2], rule_no_change) == ()


def test_carrier_change_can_be_disallowed():
    inbound, outbound = _pair()
    rule = ConnectionRule(allow_carrier_change=False)
    assert build_connections([inbound], [outbound], rule) == ()
    same = build_connections(
        [inbound],
        [_pair(outbound_carrier="Pobeda")[1]],
        ConnectionRule(allow_carrier_change=False),
    )
    assert len(same) == 1
    assert RiskFlag.CARRIER_CHANGE not in same[0].risk_flags


def test_overnight_and_long_layover_flags():
    inbound = offer(
        origin=VKO, destination=IST, day=date(2027, 1, 9),
        depart=(20, 0), duration_minutes=120, carrier="A", price_minor=1000,
    )
    outbound = offer(
        origin=IST, destination=AYT, day=date(2027, 1, 10),
        depart=(3, 0), duration_minutes=120, carrier="A", price_minor=1000,
    )
    rule = ConnectionRule(min_layover_minutes=30, max_layover_minutes=1440, long_layover_minutes=120)
    result = build_connections([inbound], [outbound], rule)
    assert len(result) == 1
    assert result[0].connections[0].overnight is True
    assert RiskFlag.OVERNIGHT_LAYOVER in result[0].risk_flags
    assert RiskFlag.LONG_LAYOVER in result[0].risk_flags


def test_city_and_connection_filter_reject_wrong_places_and_currency():
    inbound, outbound = _pair(inbound_dest=IST, outbound_origin=SAW)
    rule = ConnectionRule(min_layover_minutes=120, airport_change_buffer_minutes=0)
    assert build_connections([inbound], [outbound], rule, connection_city="IST") != ()
    assert build_connections([inbound], [outbound], rule, connection_city="AYT") == ()
    mismatched = offer(
        origin=IST, destination=AYT, day=date(2027, 1, 9),
        depart=(15, 0), duration_minutes=120, carrier="Southwind",
        price_minor=300000, currency="USD",
    )
    assert build_connections([inbound], [mismatched], rule) == ()


def test_time_window_join_returns_all_valid_sorted_candidates():
    inbound = offer(
        origin=VKO, destination=IST, day=date(2027, 1, 9),
        depart=(9, 0), duration_minutes=120, carrier="A", price_minor=1000,
    )
    early = offer(origin=IST, destination=AYT, day=date(2027, 1, 9), depart=(12, 30), duration_minutes=120, carrier="B", price_minor=500)
    valid1 = offer(origin=IST, destination=AYT, day=date(2027, 1, 9), depart=(13, 0), duration_minutes=120, carrier="B", price_minor=2000)
    valid2 = offer(origin=IST, destination=AYT, day=date(2027, 1, 9), depart=(15, 0), duration_minutes=120, carrier="C", price_minor=1000)
    late = offer(origin=IST, destination=AYT, day=date(2027, 1, 10), depart=(3, 0), duration_minutes=120, carrier="B", price_minor=500)
    rule = ConnectionRule(min_layover_minutes=120, max_layover_minutes=600)
    result = build_connections([inbound], [early, valid2, late, valid1], rule)
    assert [item.total_price.amount_minor for item in result] == [2000, 3000]
    assert result[0].legs[1].depart_local.hour == 15
    assert result[1].legs[1].depart_local.hour == 13
