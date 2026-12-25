"""Wizz Air mobile app flight search adapter behind generic QuoteSource seam.

Wizz-specific English labels, searchable route picker, availability calendar,
results-card OCR parsing and safe guest navigation live here. AppSession stays
app-agnostic. The live-first survey of Wizz Air found that its route picker is
a searchable city list, its calendar shows availability (not prices), and its
result cards use ``HH:MM-HH:MM`` plus ``from N EUR`` prices.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError
from farm.apps.wizzair_errors import (
    WizzAirAutomationError,
    WizzAirUnsupportedQuery,
)
from farm.apps.wizzair_flow import WizzFlow
from farm.apps.wizzair_results import (
    WIZZ_AIRPORTS as _AIRPORTS,
)
from farm.apps.wizzair_results import (
    parse_wizzair_offers,
)
from farm.travel.filters import filter_offers
from farm.travel.model import (
    Airport,
    Cabin,
    Coverage,
    LegQuery,
    QuoteBatch,
)
from farm.vision.recognition import TextTarget

WIZZ_FORBIDDEN_SCREENS: tuple[str, ...] = (
    "Passenger details",
    "Passenger information",
    "Payment",
    "Pay now",
    "Booking summary",
    "Continue to payment",
)
_WAIT_S = 20.0
@dataclass(frozen=True)
class WizzAirPlace:
    search_text: str
    display_text: str
    fallback_airport: Airport


WIZZ_PLACES: dict[str, WizzAirPlace] = {
    "TLL": WizzAirPlace("Tallinn", "Tallinn", _AIRPORTS["TLL"]),
    "WAW": WizzAirPlace("Warsaw", "Warsaw Chopin", _AIRPORTS["WAW"]),
    "BUD": WizzAirPlace("Budapest", "Budapest", _AIRPORTS["BUD"]),
    "VNO": WizzAirPlace("Vilnius", "Vilnius", _AIRPORTS["VNO"]),
    "TIA": WizzAirPlace("Tirana", "Tirana", _AIRPORTS["TIA"]),
    "BOJ": WizzAirPlace("Bourgas", "Bourgas", _AIRPORTS["BOJ"]),
    "FCO": WizzAirPlace("Rome", "Rome Fiumicino", _AIRPORTS["FCO"]),
    "ROM": WizzAirPlace("Rome", "Rome (All Airports)", _AIRPORTS["FCO"]),
    "VCE": WizzAirPlace("Venice", "Venice", _AIRPORTS["VCE"]),
    "GDN": WizzAirPlace("Gdansk", "Gdansk", _AIRPORTS["GDN"]),
    "KRK": WizzAirPlace("Krakow", "Krakow", _AIRPORTS["KRK"]),
    "LTN": WizzAirPlace("London", "London Luton", _AIRPORTS["LTN"]),
    "LON": WizzAirPlace("London", "London (All Airports)", _AIRPORTS["LTN"]),
}


class WizzAirQuoteSource:
    """MVP Wizz Air adapter: guest one-way single-day quotes from visible cards."""

    name = "wizzair"

    def __init__(
        self,
        session: AppSession,
        *,
        places: Mapping[str, WizzAirPlace] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session = session
        self._places = {
            key.upper(): value for key, value in (places or WIZZ_PLACES).items()
        }
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise WizzAirAutomationError("clock must return timezone-aware datetime")
        return value

    def _place(self, code: str) -> WizzAirPlace:
        place = self._places.get(code.strip().upper())
        if place is None:
            raise WizzAirUnsupportedQuery(
                f"Wizz Air place is not configured: {code!r}"
            )
        return place

    def _ensure_search_form(self) -> ScreenSnapshot:
        snapshot = self._session.snapshot()
        if "Search flights" in " ".join(snapshot.texts):
            return snapshot
        try:
            return self._session.wait_for(
                TextTarget("Search flights", mode="contains"), timeout_s=8.0
            )
        except ScreenTimeoutError as exc:
            raise WizzAirAutomationError(
                "Wizz Air search form is not visible; open Wizz Air on the Flights tab first"
            ) from exc

    def quotes(self, query: LegQuery) -> QuoteBatch:
        days = query.dates.all_dates()
        if len(days) != 1:
            raise WizzAirUnsupportedQuery(
                "WizzAirQuoteSource MVP supports single-day DateRange queries"
            )
        if query.passengers != 1 or query.cabin != Cabin.ECONOMY:
            raise WizzAirUnsupportedQuery(
                "WizzAirQuoteSource MVP only supports 1 passenger in economy"
            )
        day = days[0]
        origin_place = self._place(query.origin)
        destination_place = self._place(query.destination)
        self._ensure_search_form()
        flow = WizzFlow(self._session)
        flow.pick_place(
            "Leaving from",
            search_text=origin_place.search_text,
            display_text=origin_place.display_text,
        )
        flow.pick_place(
            "Going to",
            search_text=destination_place.search_text,
            display_text=destination_place.display_text,
        )
        flow.select_date(day)
        self._session.tap_text("Search flights", timeout_s=_WAIT_S)
        snapshot = self._session.wait_for(
            "Select flight outbound", timeout_s=_WAIT_S
        )
        retrieved_at = self._now()
        offers = parse_wizzair_offers(
            snapshot,
            query=query,
            origin_airport=origin_place.fallback_airport,
            destination_airport=destination_place.fallback_airport,
            retrieved_at=retrieved_at,
            source=self.name,
        )
        if not offers:
            raise WizzAirAutomationError(
                "no flight cards parsed from Wizz Air results"
            )
        exact_offers = filter_offers(offers, query)
        return QuoteBatch(
            source=self.name,
            query=query,
            offers=exact_offers,
            coverage=Coverage(
                requested_dates=(day,),
                searched_dates=(day,),
                notes=(
                    "WizzAirQuoteSource MVP: single day per call; visible result cards only; "
                    "calendar shows availability not prices; basic fare with no checked bag; "
                    "prices in displayed app currency (EUR)",
                ),
                filters_approximate=True,
            ),
            retrieved_at=retrieved_at,
        )
