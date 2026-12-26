"""Pegasus Airlines flight search adapter behind the generic QuoteSource seam.

Pegasus-specific English labels, route/date pickers, calendar scrolling and
visible-card OCR parsing live here. AppSession remains app-agnostic.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone

from farm.apps.pegasus_calendar import CalendarDayKind
from farm.apps.pegasus_errors import (
    PegasusAutomationError,
    PegasusUnsupportedQuery,
)
from farm.apps.pegasus_flow import PegasusFlow
from farm.apps.pegasus_results import parse_pegasus_offers
from farm.apps.session import AppSession, ScreenSnapshot
from farm.travel.filters import filter_offers
from farm.travel.model import (
    Airport,
    Cabin,
    Coverage,
    LegQuery,
    QuoteBatch,
)

PEGASUS_FORBIDDEN_SCREENS: tuple[str, ...] = (
    "Passenger Information",
    "Passenger Details",
    "Payment",
    "Pay Now",
)
_WAIT_S = 20.0
_SEARCH_FORM_ANCHOR = "SEARCH CHEAP"
@dataclass(frozen=True)
class PegasusPlace:
    search_text: str
    display_text: str
    fallback_airport: Airport


PEGASUS_PLACES: dict[str, PegasusPlace] = {
    "MOW": PegasusPlace(
        "Moscow",
        "Moscow-Vnukovo",
        Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    ),
    "VKO": PegasusPlace(
        "Moscow",
        "Moscow-Vnukovo",
        Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    ),
    "AYT": PegasusPlace(
        "Antalya",
        "Antalya",
        Airport("AYT", "AYT", "Europe/Istanbul", "TR"),
    ),
    "ESB": PegasusPlace(
        "Ankara",
        "Ankara",
        Airport("ESB", "ESB", "Europe/Istanbul", "TR"),
    ),
    "TLL": PegasusPlace(
        "Tallinn",
        "Tallinn",
        Airport("TLL", "TLL", "Europe/Tallinn", "EE"),
    ),
    "EVN": PegasusPlace(
        "Yerevan",
        "Yerevan",
        Airport("EVN", "EVN", "Asia/Yerevan", "AM"),
    ),
    "HEL": PegasusPlace(
        "Helsinki",
        "Helsinki",
        Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
    ),
    "SAW": PegasusPlace(
        "Istanbul",
        "Istanbul Sabiha Gok",
        Airport("SAW", "IST", "Europe/Istanbul", "TR"),
    ),
    "IST": PegasusPlace(
        "Istanbul",
        "Istanbul Sabiha Gok",
        Airport("SAW", "IST", "Europe/Istanbul", "TR"),
    ),
}


def _has_exact(snapshot: ScreenSnapshot, value: str) -> bool:
    wanted = value.strip().casefold()
    return any(
        det.text and det.text.strip().casefold() == wanted
        for det in snapshot.detections
    )


class PegasusQuoteSource:
    """MVP Pegasus adapter: guest one-way single-day quotes from visible cards."""

    name = "pegasus"

    def __init__(
        self,
        session: AppSession,
        *,
        places: Mapping[str, PegasusPlace] | None = None,
        clock: Callable[[], datetime] | None = None,
        manage_preferences: bool = True,
    ) -> None:
        self._session = session
        self._places = {
            key.upper(): value for key, value in (places or PEGASUS_PLACES).items()
        }
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._manage_preferences = manage_preferences

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise PegasusAutomationError(
                "clock must return timezone-aware datetime"
            )
        return value

    def _place(self, code: str) -> PegasusPlace:
        place = self._places.get(code.strip().upper())
        if place is None:
            raise PegasusUnsupportedQuery(
                f"Pegasus place is not configured: {code!r}"
            )
        return place

    def _ensure_search_form(self) -> ScreenSnapshot:
        snapshot = self._session.snapshot()
        if snapshot.matching_text(_SEARCH_FORM_ANCHOR, mode="contains") is None:
            raise PegasusAutomationError(
                "Pegasus search form is not visible; open the Home tab first"
            )
        return snapshot

    def return_to_search_form(self) -> ScreenSnapshot:
        """Return from results/date/route overlays to the search form in place."""
        session = self._session
        snapshot = session.snapshot()
        if snapshot.matching_text(_SEARCH_FORM_ANCHOR, mode="contains") is not None:
            return snapshot
        texts = " ".join(snapshot.texts)
        if "Departure Flights" in texts:
            try:
                session.tap_text("←", exact=True, timeout_s=_WAIT_S)
            except Exception:
                session.tap_text("<", exact=True, timeout_s=5.0)
            return session.wait_for(_SEARCH_FORM_ANCHOR, timeout_s=_WAIT_S)
        if "Date Selection" in texts or "Select Route" in texts:
            try:
                session.tap_text("X", exact=True, timeout_s=_WAIT_S, settle_s=0.5)
            except Exception:
                session.tap_text("×", exact=True, timeout_s=5.0, settle_s=0.5)
            return session.wait_for(_SEARCH_FORM_ANCHOR, timeout_s=_WAIT_S)
        raise PegasusAutomationError(
            "Pegasus cannot return to search form from current screen"
        )

    def ensure_preferences(self) -> None:
        """Ensure Pegasus app language is English and currency is EUR."""
        session = self._session
        session.tap_text(
            "More",
            exact=True,
            timeout_s=_WAIT_S,
            region=(0.0, 0.80, 1.0, 1.0),
        )
        session.wait_for("Settings", timeout_s=_WAIT_S)
        session.tap_text("Settings", exact=True, timeout_s=_WAIT_S)
        session.wait_for("Language Selection", timeout_s=_WAIT_S)
        snapshot = session.snapshot()
        if not _has_exact(snapshot, "English"):
            session.tap_text("Language Selection", exact=True, timeout_s=_WAIT_S)
            session.wait_for("Turkish", timeout_s=_WAIT_S)
            session.tap_text("English", exact=True, timeout_s=_WAIT_S)
            snapshot = session.wait_for("English", timeout_s=_WAIT_S)
        if not _has_exact(snapshot, "EUR"):
            session.tap_text("Currency", exact=True, timeout_s=_WAIT_S)
            session.wait_for("EUR", timeout_s=_WAIT_S)
            session.tap_text(
                "EUR",
                exact=True,
                timeout_s=_WAIT_S,
                region=(0.0, 0.60, 1.0, 0.95),
            )
            snapshot = session.wait_for("EUR", timeout_s=_WAIT_S)
        snapshot = session.snapshot()
        if not (_has_exact(snapshot, "English") and _has_exact(snapshot, "EUR")):
            raise PegasusAutomationError(
                "Pegasus preferences were not confirmed as English/EUR"
            )
        session.tap_text(
            "Home",
            exact=True,
            timeout_s=_WAIT_S,
            region=(0.0, 0.80, 1.0, 1.0),
        )
        session.wait_for(_SEARCH_FORM_ANCHOR, timeout_s=_WAIT_S)

    def calendar_day_kinds(
        self,
        origin: str,
        destination: str,
        days: Sequence[date],
    ) -> dict[date, CalendarDayKind]:
        """Classify flight/no-flight dates from month-level calendar grids."""
        requested = tuple(dict.fromkeys(days))
        if not requested:
            return {}
        origin_place = self._place(origin)
        destination_place = self._place(destination)
        self._ensure_search_form()
        if self._manage_preferences:
            self.ensure_preferences()
        flow = PegasusFlow(self._session)
        flow.select_route(
            origin_search=origin_place.search_text,
            origin_display=origin_place.display_text,
            destination_search=destination_place.search_text,
            destination_display=destination_place.display_text,
        )
        flow.tap_top_exact("One-way")
        return flow.classify_calendar_days(requested)

    def quotes(self, query: LegQuery) -> QuoteBatch:
        days = query.dates.all_dates()
        if len(days) != 1:
            raise PegasusUnsupportedQuery(
                "PegasusQuoteSource MVP supports single-day DateRange queries"
            )
        if query.passengers != 1 or query.cabin != Cabin.ECONOMY:
            raise PegasusUnsupportedQuery(
                "PegasusQuoteSource MVP only supports 1 passenger in economy"
            )
        day = days[0]
        origin_place = self._place(query.origin)
        destination_place = self._place(query.destination)
        self._ensure_search_form()
        if self._manage_preferences:
            self.ensure_preferences()
        flow = PegasusFlow(self._session)
        flow.select_route(
            origin_search=origin_place.search_text,
            origin_display=origin_place.display_text,
            destination_search=destination_place.search_text,
            destination_display=destination_place.display_text,
        )
        flow.tap_top_exact("One-way")
        flow.select_date(day)
        self._session.tap_text(
            _SEARCH_FORM_ANCHOR, timeout_s=_WAIT_S
        )
        snapshot = self._session.wait_for("Departure Flights", timeout_s=_WAIT_S)
        retrieved_at = self._now()
        offers = parse_pegasus_offers(
            snapshot,
            query=query,
            origin_airport=origin_place.fallback_airport,
            destination_airport=destination_place.fallback_airport,
            retrieved_at=retrieved_at,
            source=self.name,
        )
        if not offers:
            raise PegasusAutomationError(
                "no flight cards parsed from Pegasus results"
            )
        exact_offers = filter_offers(offers, query)
        currencies = sorted({offer.price.currency for offer in exact_offers})
        currency_text = ",".join(currencies) if currencies else "none"
        return QuoteBatch(
            source=self.name,
            query=query,
            offers=exact_offers,
            coverage=Coverage(
                requested_dates=(day,),
                searched_dates=(day,),
                notes=(
                    "PegasusQuoteSource MVP: single day per call; visible result cards only; "
                    "exact constraints applied locally; prices in displayed app currency "
                    f"({currency_text})",
                ),
                filters_approximate=True,
            ),
            retrieved_at=retrieved_at,
        )
