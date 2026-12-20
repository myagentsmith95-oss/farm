"""Top-level host orchestration over quote sources and connection rules."""

from __future__ import annotations

from collections.abc import Sequence

from farm.travel.connections import build_connections
from farm.travel.filters import filter_offers
from farm.travel.model import (
    ConnectionRule,
    Coverage,
    Itinerary,
    LegCoverage,
    LegOffer,
    SearchReport,
    TripRequest,
)
from farm.travel.ranking import dedupe_itineraries, rank_itineraries
from farm.travel.sources import QuoteSource


class TripSearch:
    """Search direct or one-connection trips through injected quote sources."""

    def __init__(
        self,
        sources: Sequence[QuoteSource],
        connection_rule: ConnectionRule | None = None,
    ) -> None:
        if not sources:
            raise ValueError("TripSearch needs at least one quote source")
        self._sources = tuple(sources)
        self._connection_rule = connection_rule or ConnectionRule()

    def search(self, request: TripRequest) -> SearchReport:
        if len(request.via) > 1:
            raise ValueError("only one connection city is supported in this milestone")
        leg_queries = request.leg_queries()
        coverage_records: list[LegCoverage] = []
        errors: list[str] = []
        offers_by_leg: list[tuple[LegOffer, ...]] = []
        for leg_index, query in enumerate(leg_queries):
            collected: list[LegOffer] = []
            for source in self._sources:
                try:
                    batch = source.quotes(query)
                except Exception as exc:  # noqa: BLE001 - report source failure
                    message = f"leg {leg_index} source {source.name}: {exc}"
                    errors.append(message)
                    coverage_records.append(
                        LegCoverage(
                            leg_index=leg_index,
                            source=source.name,
                            coverage=Coverage(
                                requested_dates=query.dates.all_dates(),
                                searched_dates=(),
                                failed_dates=query.dates.all_dates(),
                                notes=(message,),
                            ),
                        )
                    )
                    continue
                coverage_records.append(
                    LegCoverage(
                        leg_index=leg_index,
                        source=source.name,
                        coverage=batch.coverage,
                    )
                )
                collected.extend(filter_offers(batch.offers, query))
            offers_by_leg.append(tuple(collected))

        itineraries: list[Itinerary]
        if len(leg_queries) == 1:
            itineraries = [Itinerary(legs=(offer,)) for offer in offers_by_leg[0]]
        else:
            itineraries = list(
                build_connections(
                    offers_by_leg[0],
                    offers_by_leg[1],
                    self._connection_rule,
                    connection_city=request.via[0],
                )
            )
        ranked = rank_itineraries(
            dedupe_itineraries(itineraries), limit=request.max_results
        )
        return SearchReport(
            request=request,
            itineraries=ranked,
            coverage=tuple(coverage_records),
            errors=tuple(errors),
        )
