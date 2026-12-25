# Travel Price Discovery

Observing flight fares from phone apps and analyzing directed route prices for travel planning.

## Language

**Directed Market**:
An ordered pair of cities for one-way travel, such as Moscow → Helsinki; the reverse direction is a separate market.
_Avoid_: route, from/to pair, round trip

**City Place**:
A metropolitan city code that may cover several airports, such as Moscow (MOW) or Paris (PAR).
_Avoid_: airport

**Airport**:
A specific airport served by flights, such as VKO or CDG.
_Avoid_: city, market

**Calendar Price Observation**:
A recorded lowest advertised "from" fare for one **Directed Market** and one **Travel Date** from a phone app calendar grid, without flight times, stops, or baggage detail.
_Avoid_: offer, verified fare, booking price

**Verified Search Offer**:
A flight option read from an actual search-results list for one **Directed Market** and **Travel Date**, with visible departure/arrival, carrier, stops, and baggage information.
_Avoid_: calendar price, confirmed booking

**Fare Calendar**:
The set of **Calendar Price Observations** for one **Directed Market** over a range of travel dates, grouped by month.
_Avoid_: price graph

**Scan Run**:
One bounded attempt to collect fares for a **Directed Market** over specified travel dates on a seat and source, with recorded coverage and failures.
_Avoid_: search query, refresh

**Travel Date**:
The local departure date at the origin of a **Directed Market** for which a fare is observed.
_Avoid_: retrieval date, scan date

**Observed At**:
The timestamp when a fare observation or **Scan Run** was collected.
_Avoid_: travel date, price date

**Unavailable Date**:
A **Travel Date** for which the app calendar shows no fare or itinerary for the **Directed Market**.
_Avoid_: failed date, missing date

**Failed Date**:
A **Travel Date** that could not be observed because of an automation, OCR, or app error during a **Scan Run**.
_Avoid_: unavailable date, missing date

**Search-Only Scan**:
A phone interaction that only opens apps, enters search criteria, and reads fares in guest mode; it never signs in, enters passenger data, books, or pays.
_Avoid_: read-only (for phone interaction, because taps still change app UI state)

**Read-Only Analysis**:
Host-side computation that reads stored observations and offers without modifying them.
_Avoid_: search-only scan

**Fare Observation Series**:
All **Calendar Price Observations** for the same **Directed Market** and **Travel Date** collected at different **Observed At** times.
_Avoid_: fare calendar

**Offer Graph**:
A directed connectivity graph whose edges are **Verified Search Offers** between airports; fare calendars are not edges in this graph.
_Avoid_: price graph
