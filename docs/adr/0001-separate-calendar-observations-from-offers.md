# Separate calendar observations from verified offers

We keep **Calendar Price Observations** — city-level “from” prices read from an app date grid — separate from **Verified Search Offers** — airport-level flight options with times, carrier, stops and baggage read from actual search results. Calendar observations are cheap discovery signals with unknown itinerary details; treating them as `LegOffer`s would let incomplete fares enter ranking, connections and the offer graph as if they were bookable itineraries. The two records may be linked when a calendar date is verified, but they remain distinct in storage and analysis.

## Considered Options

- **Store calendar prices as synthetic `LegOffer`s**: convenient reuse of existing models, but fabricates missing times, airports, stops and baggage and corrupts connection/ranking logic.
- **Keep only verified search results**: semantically clean, but loses the month-grid discovery surface and historical calendar price series.

## Consequences

- The data model needs a separate calendar observation store and explicit coverage states for observed, unavailable and failed dates.
- Fare calendars and offer-graph analytics are different projections: calendars work at directed-city level; offer graphs use airport-level verified offers only.
- The schema and terminology may need revision once real multi-market pilot data shows how city-level grid prices map to actual search offers.
