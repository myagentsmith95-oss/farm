# Moscow → Tallinn via Antalya — January 2027 Orchestrated Benchmark Report

## Run summary

- Date: 2026-12-26
- Seat: `seat1`
- Benchmark DB/artifacts:
  `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z/`
- Dates covered: `2027-01-01` to `2027-01-31`
- Sources:
  - First leg: Tutu `MOW → AYT`, direct only, RUB
  - Second leg: Pegasus `AYT → TLL`, direct only, English/EUR
- Connection rules:
  - Same airport at AYT
  - Layover minimum 2h, maximum 24h
  - Separate tickets; baggage recheck and long/overnight layover risks preserved
- Ranking rule: total travel time first, then total price
- Fixed comparison rate: `1 EUR = 90 RUB`
- Search-only run; prices are app-search observations, not booked/checkout tickets

## Timing and speedup

### Orchestrated benchmark run

| Phase | Time |
|---|---:|
| Pegasus `AYT→TLL` calendar-only scan | 1m42.2s |
| Tutu `MOW→AYT` calendar scan | 1m16.0s |
| Tutu search — 18 planned dates | 25m31.5s |
| Pegasus search — 9 flight dates | 9m15.6s |
| Manifest/receipt finalization | 0.1s |
| **Main orchestrator run** | **37m45s** |

Additional validation:
- Live run exposed missing-direct-chip pagination bug on Jan 6; fixed and reran Jan 6 in **1m50s**.
- Effective end-to-end time including targeted correction: **39m35s**.

### Baseline comparison

| Metric | Baseline | Orchestrated |
|---|---:|---:|
| Tutu search dates | 31 | 18 |
| Tutu search time | 44m31s | 25m32s |
| Pegasus calendar + search | ~16m44s | ~10m58s |
| Clean total | ~62m46s | **37m45s** (~39m35s with Jan 6 correction) |
| Approx. saving | — | **~25m** (~40%); ~23m (~37%) with correction |

### Planner outcome

- 27 search tasks:
  - Tutu: 18 dates
  - Pegasus: 9 dates
- 35 skip decisions:
  - 22 Pegasus `no_anchor_service`
  - 13 Tutu `outside_connection_window`
- Fallback used: **no**
- All 4 phases returned `ok: true`, `parked_home: true`
- Both seats IDLE; seat 1 Home OCR-verified before/after

Pegasus verified flight dates `D`:

`2027-01-02, 06, 09, 13, 16, 20, 23, 27, 30`

Tutu candidate dates `D ∪ (D−1)`:

`2027-01-01, 02, 05, 06, 08, 09, 12, 13, 15, 16, 19, 20, 22, 23, 26, 27, 29, 30`

Tutu skipped dates:

`2027-01-03, 04, 07, 10, 11, 14, 17, 18, 21, 24, 25, 28, 31`

## Overall highlights

- **Fastest / best ranked:** Jan 13 — depart **2027-01-13 01:50 MSK**, arrive **2027-01-13 12:40 EET**, **11h50**, **11,865 RUB**, 3h10 layover.
- **Other fast option:** Jan 6 — depart **2027-01-06 01:50 MSK**, arrive **2027-01-06 12:40 EET**, 11h50, 26,373 RUB, 3h10 layover.
- **Cheapest ticket:** **10,565 RUB**, 30h40 (Jan 12 and Jan 15), via VKO→AYT Pobeda 07:00–12:10 + AYT→TLL Pegasus 09:40–12:40, 21h30 layover; Jan 12 departs **2027-01-12 07:00 MSK** / arrives **2027-01-13 12:40 EET**; Jan 15 departs **2027-01-15 07:00 MSK** / arrives **2027-01-16 12:40 EET**.
- 17 viable departure dates, 47 ranked itineraries total.
- Moscow departure airports seen in direct offers: **VKO (Vnukovo), SVO (Sheremetyevo), DME (Domodedovo)**.
- All itineraries are **Moscow → Antalya (AYT) → Tallinn (TLL)**; second leg observed as Pegasus `AYT→TLL 09:40–12:40`.

### Jan 12 price history note (older screenshot showed 9,010 RUB)

The older Dec 25 screenshot showing **9,010 RUB** for departure Jan 12 is mathematically consistent with older prices:
- Pobeda `VKO→AYT 07:00–12:10`: **4,870 RUB**
- Pegasus `AYT→TLL 09:40–12:40`: **46 EUR × 90 = 4,140 RUB**
- Total: **9,010 RUB**, travel 30h40, layover 21h30.

Later live observations on Dec 26:
- 09:56 UTC production check: Pobeda **4,840 RUB** + Pegasus **4,140 RUB** = **8,980 RUB**.
- 16:44 UTC orchestrated benchmark run: Pobeda **6,425 RUB** + Pegasus **4,140 RUB** = **10,565 RUB**.
- The report's Jan 12 best-ranked itinerary is the faster 25h20 Southwind option: 7,310 RUB + 4,140 RUB = **11,450 RUB**.

So the Jan 12 difference is a **live Tutu fare change on the Pobeda first leg**, not a lookup/ranking bug. The screenshot also comes from the older 9-viable-date report before full direct-offer pagination expanded the Jan calendar to 17 viable dates.

## Best itinerary per flying date

Ranking policy: total travel time first, then total price. Times are local:
first leg departs Moscow (MSK, UTC+3) and arrives Antalya (AYT, UTC+3);
second leg departs Antalya (UTC+3) and arrives Tallinn (EET, UTC+2).

| Leg 1 departure (MSK) | Leg 1 arrival (AYT) | Leg 2 departure (AYT) | Leg 2 arrival (TLL) | Travel time | Total price | Layover | Flights | Risks |
|---|---|---|---|---:|---:|---:|---|---|
| 2027-01-01 15:20 | 2027-01-01 19:55 | 2027-01-02 09:40 | 2027-01-02 12:40 | 22h20 | 37,582 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight layover, separate tickets |
| 2027-01-05 12:10 | 2027-01-05 16:40 | 2027-01-06 09:40 | 2027-01-06 12:40 | 25h30 | 22,500 RUB | 17h00 | SVO→AYT Southwind Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-06 01:50 | 2027-01-06 06:30 | 2027-01-06 09:40 | 2027-01-06 12:40 | 11h50 | 26,373 RUB | 3h10 | VKO→AYT Unknown carrier; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, separate |
| 2027-01-08 15:20 | 2027-01-08 19:55 | 2027-01-09 09:40 | 2027-01-09 12:40 | 22h20 | 18,996 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-09 01:20 | 2027-01-09 05:55 | 2027-01-09 09:40 | 2027-01-09 12:40 | 12h20 | 18,210 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-12 12:20 | 2027-01-12 16:50 | 2027-01-13 09:40 | 2027-01-13 12:40 | 25h20 | 11,450 RUB | 16h50 | SVO→AYT Southwind Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-13 01:50 | 2027-01-13 06:30 | 2027-01-13 09:40 | 2027-01-13 12:40 | 11h50 | 11,865 RUB | 3h10 | VKO→AYT Unknown carrier; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, separate |
| 2027-01-15 15:20 | 2027-01-15 19:55 | 2027-01-16 09:40 | 2027-01-16 12:40 | 22h20 | 15,054 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-16 01:20 | 2027-01-16 05:55 | 2027-01-16 09:40 | 2027-01-16 12:40 | 12h20 | 15,120 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-19 10:55 | 2027-01-19 16:30 | 2027-01-20 09:40 | 2027-01-20 12:40 | 26h45 | 28,310 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-20 01:20 | 2027-01-20 05:55 | 2027-01-20 09:40 | 2027-01-20 12:40 | 12h20 | 17,208 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-22 15:20 | 2027-01-22 19:55 | 2027-01-23 09:40 | 2027-01-23 12:40 | 22h20 | 18,654 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-23 01:20 | 2027-01-23 05:55 | 2027-01-23 09:40 | 2027-01-23 12:40 | 12h20 | 18,720 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-26 10:55 | 2027-01-26 16:30 | 2027-01-27 09:40 | 2027-01-27 12:40 | 26h45 | 56,658 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-27 01:20 | 2027-01-27 05:55 | 2027-01-27 09:40 | 2027-01-27 12:40 | 12h20 | 17,023 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-29 15:20 | 2027-01-29 19:55 | 2027-01-30 09:40 | 2027-01-30 12:40 | 22h20 | 16,854 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-30 01:20 | 2027-01-30 05:55 | 2027-01-30 09:40 | 2027-01-30 12:40 | 12h20 | 17,208 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |

## Cheapest alternative per date (where different from best-ranked)

All cheapest alternatives below are the same 30h40 route:
`VKO→AYT 07:00–12:10 Pobeda → AYT→TLL 09:40–12:40 Pegasus`, layover 21h30.

| Leg 1 departure (MSK) | Leg 1 arrival (AYT) | Leg 2 departure (AYT) | Leg 2 arrival (TLL) | Cheapest price | Travel time | Best-ranked price |
|---|---|---|---|---:|---:|---:|
| 2027-01-01 07:00 | 2027-01-01 12:10 | 2027-01-02 09:40 | 2027-01-02 12:40 | 30,205 RUB | 30h40 | 37,582 RUB |
| 2027-01-05 07:00 | 2027-01-05 12:10 | 2027-01-06 09:40 | 2027-01-06 12:40 | 22,000 RUB | 30h40 | 22,500 RUB |
| 2027-01-08 07:00 | 2027-01-08 12:10 | 2027-01-09 09:40 | 2027-01-09 12:40 | 13,775 RUB | 30h40 | 18,996 RUB |
| 2027-01-12 07:00 | 2027-01-12 12:10 | 2027-01-13 09:40 | 2027-01-13 12:40 | 10,565 RUB | 30h40 | 11,450 RUB |
| 2027-01-15 07:00 | 2027-01-15 12:10 | 2027-01-16 09:40 | 2027-01-16 12:40 | 10,565 RUB | 30h40 | 15,054 RUB |
| 2027-01-19 07:00 | 2027-01-19 12:10 | 2027-01-20 09:40 | 2027-01-20 12:40 | 12,365 RUB | 30h40 | 28,310 RUB |
| 2027-01-22 07:00 | 2027-01-22 12:10 | 2027-01-23 09:40 | 2027-01-23 12:40 | 15,575 RUB | 30h40 | 18,654 RUB |
| 2027-01-26 07:00 | 2027-01-26 12:10 | 2027-01-27 09:40 | 2027-01-27 12:40 | 12,468 RUB | 30h40 | 56,658 RUB |
| 2027-01-29 07:00 | 2027-01-29 12:10 | 2027-01-30 09:40 | 2027-01-30 12:40 | 12,365 RUB | 30h40 | 16,854 RUB |

## Domodedovo (DME) viable options

DME direct first-leg offers were observed on Jan 6, 9, 15, 16, 20, 22, 23,
27, 29, 30 (S7 Airlines `DME→AYT 10:15–15:25`). Only Jan 15, 22, 29 connect
under the layover rule: the 15:25 AYT arrival misses the same-day 09:40
Pegasus departure, and the next flight on other dates is more than 24h away.

| Leg 1 departure (MSK) | Leg 1 arrival (AYT) | Leg 2 departure (AYT) | Leg 2 arrival (TLL) | Travel time | Total price | Layover | Flights | Risks |
|---|---|---|---|---:|---:|---:|---|---|
| 2027-01-15 10:15 | 2027-01-15 15:25 | 2027-01-16 09:40 | 2027-01-16 12:40 | 27h25 | 16,633 RUB | 18h15 | DME→AYT S7 Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate tickets |
| 2027-01-22 10:15 | 2027-01-22 15:25 | 2027-01-23 09:40 | 2027-01-23 12:40 | 27h25 | 20,848 RUB | 18h15 | DME→AYT S7 Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate tickets |
| 2027-01-29 10:15 | 2027-01-29 15:25 | 2027-01-30 09:40 | 2027-01-30 12:40 | 27h25 | 19,048 RUB | 18h15 | DME→AYT S7 Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate tickets |

These DME options are viable but were not the fastest or cheapest itinerary on
their dates, so the best/cheapest summary tables did not highlight them.

## No-connection dates

`2027-01-02, 03, 04, 07, 10, 11, 14, 17, 18, 21, 24, 25, 28, 31`

No valid AYT connection under the 2h–24h layover rule.

## Artifacts

- `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z/plan_manifest.json`
- `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z/benchmark_summary.json`
- `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z/calendars/benchmark_MOW_AYT_TLL_2027-01.md`
- `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z/calendars/benchmark_MOW_AYT_TLL_2027-01.csv`
- `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z/calendars/tutu_MOW_AYT_2027-01-01_2027-01-31.md`
- `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z/calendars/pegasus_AYT_TLL_2027-01-01_2027-01-31.md`
