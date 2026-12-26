# Moscow → Tallinn via Antalya — February 2027 Flight Options Report

## Run summary

- Observed: 2026-12-26 (UTC)
- Seat: `seat1`
- Benchmark artifacts:
  `var/benchmarks/feb2027_seat1_orchestrated_20261226T181611Z/`
- Dates covered: `2027-02-01` to `2027-02-28`
- Sources:
  - First leg: Tutu `MOW → AYT`, direct only, RUB
  - Second leg: Pegasus `AYT → TLL`, direct only, English/EUR
- Connection rules:
  - Same airport at AYT
  - Layover minimum 2h, maximum 24h
  - Separate tickets; baggage recheck, carrier change and long/overnight layover risks preserved
- Ranking rule: total travel time first, then total price
- Fixed comparison rate: `1 EUR = 90 RUB`
- Search-only run; prices are app-search observations, not booked/checkout tickets

## Timing and reliability

### Main orchestrator run

| Phase | Time |
|---|---:|
| Pegasus `AYT→TLL` calendar-only scan | 2m42s |
| Tutu `MOW→AYT` calendar scan | 3m30s |
| Tutu search — 16 planned dates | 23m14s |
| Pegasus search — 8 flight dates | 17m39s |
| Manifest/receipt finalization | 0.1s |
| **Main orchestrator run** | **47m04s** |

### Targeted retries after the main run

- **Pegasus failed dates retry:** Feb 3, 6, 10, 13 — **6m51s**
  - Main run: 4 verified / 4 failed (date-selection or search-form visibility timeouts)
  - Retry with `--retries 1`: 4 verified / 0 failed
- **Tutu Feb 24 retry:** **1m36s**
  - Main run: `direct_filter=unavailable`, 12 pages, `truncated=True`, only 2 offers
  - Retry: `direct_filter=active`, 5 pages, `truncated=False`, 7 offers

**Effective total including retries: 55m31s.**

Both seats IDLE; seat 1 Home was parked and OCR-verified after live work.

## Planner outcome

- Pegasus flight dates `D`: `2027-02-03, 06, 10, 13, 17, 20, 24, 27` (8)
- Pegasus `no_flight` dates: 20
- Tutu candidate dates `D ∪ (D−1)` (16):
  `2027-02-02, 03, 05, 06, 09, 10, 12, 13, 16, 17, 19, 20, 23, 24, 26, 27`
- Tutu skipped dates: 12 (`outside_connection_window`)
- Fallback used: **no**
- Final latest statuses after retries:
  - Tutu: **16 verified**, 0 failed
  - Pegasus: **8 verified**, 20 no-flight, 0 failed

### Previously found issues accounted for

- **Direct filter:** 15/16 Tutu dates had `direct_filter=active` in the main run; Feb 24 fell back to local filtering and hit the page cap. Retrying Feb 24 restored `direct_filter=active`, 5 pages, complete offers. Final coverage has all **16/16 dates `direct_filter=active`, not truncated**.
- **DME / Domodedovo:** parsed and included; 10 DME direct first-leg offers were observed across February. DME only makes valid connections on Feb 12 and Feb 26 (see DME section).
- **Pegasus retry gap:** the orchestrator currently does not automatically retry failed search dates; targeted `--retries 1` was needed for Feb 3/6/10/13. This is a remaining reliability improvement for the orchestrator.
- **All-no-flight month guard:** Pegasus scan produced 8 flight markers and 20 no-flight days; no all-no-flight downgrade triggered.

## Overall highlights

- **Fastest overall:** **12h20** on several dates; cheapest among fastest is **Feb 6 — 21,073 RUB**, via VKO→AYT 01:20–05:55 Pegasus + AYT→TLL 09:40–12:40 Pegasus, layover 3h45.
- **Cheapest overall:** **Feb 19 — 16,957 RUB**, **22h20**, via VKO→AYT 15:20–19:55 Pegasus + AYT→TLL 09:40–12:40 Pegasus, layover 13h45.
- **16 viable departure dates**, **30 ranked itineraries** total.
- Moscow departure airports present in direct offers: **VKO, SVO, DME**.

## Verified Pegasus second-leg fares

All Pegasus segments are `AYT→TLL 09:40–12:40`, direct, carrier Pegasus Airlines.

| Flight date | Price EUR | RUB equivalent at 90 |
|---|---:|---:|
| 2027-02-03 | 90.15 EUR | 8,113.50 RUB |
| 2027-02-06 | 87.15 EUR | 7,843.50 RUB |
| 2027-02-10 | 90.15 EUR | 8,113.50 RUB |
| 2027-02-13 | 90.15 EUR | 8,113.50 RUB |
| 2027-02-17 | 137.15 EUR | 12,343.50 RUB |
| 2027-02-20 | 67.15 EUR | 6,043.50 RUB |
| 2027-02-24 | 85.15 EUR | 7,663.50 RUB |
| 2027-02-27 | 100.15 EUR | 9,013.50 RUB |

## Best itinerary per flying date

Ranking policy: total travel time first, then total price. Times are local:
leg 1 departs Moscow (MSK, UTC+3) and arrives Antalya (UTC+3);
leg 2 departs Antalya (UTC+3) and arrives Tallinn (EET, UTC+2).

| Leg 1 departure (MSK) | Leg 1 arrival (AYT) | Leg 2 departure (AYT) | Leg 2 arrival (TLL) | Travel time | Total price | Layover | Flights | Risks |
|---|---|---|---:|---:|---:|---|---|---|
| 2027-02-02 10:55 | 2027-02-02 16:30 | 2027-02-03 09:40 | 2027-02-03 12:40 | 26h45 | 29,073 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-02-03 01:20 | 2027-02-03 05:55 | 2027-02-03 09:40 | 2027-02-03 12:40 | 12h20 | 21,343 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-02-05 15:20 | 2027-02-05 19:55 | 2027-02-06 09:40 | 2027-02-06 12:40 | 22h20 | 19,375 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-02-06 01:20 | 2027-02-06 05:55 | 2027-02-06 09:40 | 2027-02-06 12:40 | 12h20 | 21,073 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-02-09 10:55 | 2027-02-09 16:30 | 2027-02-10 09:40 | 2027-02-10 12:40 | 26h45 | 35,233 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-02-10 01:20 | 2027-02-10 05:55 | 2027-02-10 09:40 | 2027-02-10 12:40 | 12h20 | 21,343 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-02-12 15:20 | 2027-02-12 19:55 | 2027-02-13 09:40 | 2027-02-13 12:40 | 22h20 | 19,027 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-02-13 01:20 | 2027-02-13 05:55 | 2027-02-13 09:40 | 2027-02-13 12:40 | 12h20 | 21,343 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-02-16 10:55 | 2027-02-16 16:30 | 2027-02-17 09:40 | 2027-02-17 12:40 | 26h45 | 33,303 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-02-17 01:20 | 2027-02-17 05:55 | 2027-02-17 09:40 | 2027-02-17 12:40 | 12h20 | 25,573 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-02-19 15:20 | 2027-02-19 19:55 | 2027-02-20 09:40 | 2027-02-20 12:40 | 22h20 | 16,957 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-02-20 01:20 | 2027-02-20 05:55 | 2027-02-20 09:40 | 2027-02-20 12:40 | 12h20 | 28,723 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-02-23 10:55 | 2027-02-23 16:30 | 2027-02-24 09:40 | 2027-02-24 12:40 | 26h45 | 28,623 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-02-24 01:20 | 2027-02-24 05:55 | 2027-02-24 09:40 | 2027-02-24 12:40 | 12h20 | 30,343 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-02-26 15:20 | 2027-02-26 19:55 | 2027-02-27 09:40 | 2027-02-27 12:40 | 22h20 | 19,927 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-02-27 01:20 | 2027-02-27 05:55 | 2027-02-27 09:40 | 2027-02-27 12:40 | 12h20 | 31,693 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |

## Cheapest alternative per date (where different from best-ranked)

Most cheapest alternatives use the 30h40 Pobeda route
`VKO→AYT 07:00–12:10 → AYT→TLL next day 09:40–12:40`, layover 21h30.
Feb 16 cheapest uses Pobeda `VKO→AYT 10:00–15:10`, 27h40, layover 18h30.

| Leg 1 departure (MSK) | Leg 1 arrival (AYT) | Leg 2 departure (AYT) | Leg 2 arrival (TLL) | Cheapest price | Travel time | Best-ranked price |
|---|---|---|---:|---:|---:|
| 2027-02-02 07:00 | 2027-02-02 12:10 | 2027-02-03 09:40 | 2027-02-03 12:40 | 17,268 RUB | 30h40 | 29,073 RUB |
| 2027-02-05 07:00 | 2027-02-05 12:10 | 2027-02-06 09:40 | 2027-02-06 12:40 | 16,998 RUB | 30h40 | 19,375 RUB |
| 2027-02-09 07:00 | 2027-02-09 12:10 | 2027-02-10 09:40 | 2027-02-10 12:40 | 17,268 RUB | 30h40 | 35,233 RUB |
| 2027-02-12 07:00 | 2027-02-12 12:10 | 2027-02-13 09:40 | 2027-02-13 12:40 | 18,498 RUB | 30h40 | 19,027 RUB |
| 2027-02-16 10:00 | 2027-02-16 15:10 | 2027-02-17 09:40 | 2027-02-17 12:40 | 24,138 RUB | 27h40 | 33,303 RUB |
| 2027-02-23 07:00 | 2027-02-23 12:10 | 2027-02-24 09:40 | 2027-02-24 12:40 | 23,243 RUB | 30h40 | 28,623 RUB |
| 2027-02-26 07:00 | 2027-02-26 12:10 | 2027-02-27 09:40 | 2027-02-27 12:40 | 19,398 RUB | 30h40 | 19,927 RUB |

## Domodedovo (DME) viable options

DME direct offers were observed on 10 candidate dates (`S7 Airlines DME→AYT
10:15–15:25`), but only **Feb 12 and Feb 26** connect under the 2h–24h rule;
other dates miss the same-day 09:40 Pegasus flight and the next flight is
>24h away.

| Leg 1 departure (MSK) | Leg 1 arrival (AYT) | Leg 2 departure (AYT) | Leg 2 arrival (TLL) | Travel time | Total price | Layover | Flights | Risks |
|---|---|---|---:|---:|---:|---|---|---|
| 2027-02-12 10:15 | 2027-02-12 15:25 | 2027-02-13 09:40 | 2027-02-13 12:40 | 27h25 | 21,292 RUB | 18h15 | DME→AYT S7 Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-02-26 10:15 | 2027-02-26 15:25 | 2027-02-27 09:40 | 2027-02-27 12:40 | 27h25 | 22,121 RUB | 18h15 | DME→AYT S7 Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |

## No-connection dates

`2027-02-01, 04, 07, 08, 11, 14, 15, 18, 21, 22, 25, 28`

No valid AYT connection under the 2h–24h layover rule.

## Artifacts

- `var/benchmarks/feb2027_seat1_orchestrated_20261226T181611Z/plan_manifest.json`
- `var/benchmarks/feb2027_seat1_orchestrated_20261226T181611Z/calendars/benchmark_MOW_AYT_TLL_2027-02.md`
- `var/benchmarks/feb2027_seat1_orchestrated_20261226T181611Z/calendars/benchmark_MOW_AYT_TLL_2027-02.csv`
- `var/benchmarks/feb2027_seat1_orchestrated_20261226T181611Z/calendars/tutu_MOW_AYT_2027-02-01_2027-02-28.md`
- `var/benchmarks/feb2027_seat1_orchestrated_20261226T181611Z/calendars/pegasus_AYT_TLL_2027-02-01_2027-02-28.md`
- Retry receipts: `pegasus_retry_failed.jsonl`, `tutu_retry_feb24.jsonl`
