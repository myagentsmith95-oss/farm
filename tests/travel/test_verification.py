"""Direct-only verified offer selection for calendar confirmations."""

from __future__ import annotations

from datetime import date

import pytest

from farm.travel.model import Coverage, DateRange, LegQuery, QuoteBatch
from farm.travel.verification import (
    is_direct_verifiable_offer,
    select_direct_offer,
)
from tests.travel.helpers import now, offer


def _batch(*offers):
    query = LegQuery(
        "MOW", "AYT", DateRange(date(2027, 1, 1), date(2027, 1, 1)), direct_only=True
    )
    return QuoteBatch("tutu", query, tuple(offers), Coverage(), now())


def test_select_direct_offer_rejects_transfers_and_separate_tickets():
    transfer = offer(price_minor=100000, stops=1)
    separate_direct = offer(
        price_minor=110000, stops=0, fare_key="tutu_separate_tickets"
    )
    direct = offer(price_minor=200000, stops=0, fare_key="tutu_visible")
    assert is_direct_verifiable_offer(direct) is True
    assert is_direct_verifiable_offer(transfer) is False
    assert is_direct_verifiable_offer(separate_direct) is False
    selected = select_direct_offer(_batch(transfer, separate_direct, direct))
    assert selected is not None
    assert selected[0] == 2 and selected[1] == direct


def test_select_direct_offer_returns_cheapest_and_none_when_empty():
    first = offer(price_minor=250000)
    cheaper = offer(price_minor=200000, carrier="Aeroflot")
    selected = select_direct_offer(_batch(first, cheaper))
    assert selected is not None
    assert selected == (1, cheaper)
    assert select_direct_offer(_batch(offer(stops=2))) is None
    assert select_direct_offer(_batch()) is None


def test_select_direct_offer_rejects_mixed_currencies():
    with pytest.raises(ValueError, match="currencies"):
        select_direct_offer(
            _batch(
                offer(price_minor=100000, currency="RUB"),
                offer(price_minor=100000, currency="TRY"),
            )
        )
