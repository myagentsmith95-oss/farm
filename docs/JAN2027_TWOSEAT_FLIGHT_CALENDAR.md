# Moscow → Tallinn via Antalya — January 2027 Two-Seat Calendar

## Result

- Route: **MOW → AYT → TLL** (Moscow → Antalya → Tallinn)
- Dates: `2027-01-01` through `2027-01-31`
- Sources: Tutu `MOW→AYT` direct only (RUB), Pegasus `AYT→TLL` direct only
  (EUR; fixed comparison `1 EUR = 90 RUB`)
- Connection rule: same airport at AYT, layover 2h–24h, separate tickets
- Ranking: total travel time first, then total price
- **16 viable departure dates, 46 ranked itineraries**
- Snapshot: live search run on 2026-12-26/27; app-search observations, not
  booked/checkout tickets

### Parallel-seat timing

Valid run: `var/benchmarks/jan2027_twoseat_orchestrated_v2_20261226T222523Z`
(seat1 + seat2, `max_parallel=2`).

| Phase / wave | Wall time |
|---|---:|
| Calendar scans (Pegasus seat1 + Tutu seat2, concurrent) | 2m17s |
| Tutu search wave: 18 dates split 9/9 across seats | 20m10s |
| Pegasus search wave: 9 dates split 5/4 across seats | 11m33s |
| **Total parallel wall time** | **34m06s** |

Comparison:

- Single-seat main run (January): **37m45s**; corrected effective total with
  Jan6 retry: **39m35s**
- Two-seat valid run: **34m06s**
- Parallel saved **3m39s** vs single main run (**~10%**), or **5m29s (~14%)**
  vs corrected single-seat total.
- All phases in the valid run returned `ok: true` and `parked_home: true`;
  no fallback was used.
- Tutu: 18/18 verified dates; Pegasus: 9/9 verified flight dates, 22 no-flight;
  all 18 Tutu search coverage notes were `direct_filter=active`, not truncated.
- Both seats were Home-parked and visually verified after the run.

Why speedup was modest: two concurrent OCR-heavy Tutu searches slowed each
seat's per-date work, and the scheduler waits for both seats at each wave
boundary. More speed requires CPU/OCR optimization, work-stealing across seats,
or automatic retry/overlap improvements.

## Full January 2027 calendar

Best-ranked itinerary per date. Times are local:
leg 1 departs Moscow (MSK, UTC+3) / arrives Antalya (UTC+3);
leg 2 departs Antalya (UTC+3) / arrives Tallinn (EET, UTC+2).

| Date | Status | Leg 1 depart | Leg 1 arrive | Leg 2 depart | Leg 2 arrive | Travel | Price | Layover | Flights | Risks |
|---|---|---|---|---:|---:|---|---:|---:|---|---|
| 2027-01-01 | FLIGHT | 2027-01-01 15:20 | 2027-01-01 19:55 | 2027-01-02 09:40 | 2027-01-02 12:40 | 22h20 | 37,582 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-02 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-03 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-04 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-05 | FLIGHT | 2027-01-05 12:10 | 2027-01-05 16:40 | 2027-01-06 09:40 | 2027-01-06 12:40 | 25h30 | 22,590 RUB | 17h00 | SVO→AYT Southwind Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-06 | FLIGHT | 2027-01-06 01:50 | 2027-01-06 06:30 | 2027-01-06 09:40 | 2027-01-06 12:40 | 11h50 | 26,373 RUB | 3h10 | VKO→AYT Unknown carrier; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, separate |
| 2027-01-07 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-08 | FLIGHT | 2027-01-08 15:20 | 2027-01-08 19:55 | 2027-01-09 09:40 | 2027-01-09 12:40 | 22h20 | 18,996 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-09 | FLIGHT | 2027-01-09 01:20 | 2027-01-09 05:55 | 2027-01-09 09:40 | 2027-01-09 12:40 | 12h20 | 18,210 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-10 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-11 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-12 | FLIGHT | 2027-01-12 12:20 | 2027-01-12 16:50 | 2027-01-13 09:40 | 2027-01-13 12:40 | 25h20 | 11,450 RUB | 16h50 | SVO→AYT Southwind Airlines; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-13 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-14 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-15 | FLIGHT | 2027-01-15 15:20 | 2027-01-15 19:55 | 2027-01-16 09:40 | 2027-01-16 12:40 | 22h20 | 15,054 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-16 | FLIGHT | 2027-01-16 01:20 | 2027-01-16 05:55 | 2027-01-16 09:40 | 2027-01-16 12:40 | 12h20 | 15,120 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-17 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-18 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-19 | FLIGHT | 2027-01-19 10:55 | 2027-01-19 16:30 | 2027-01-20 09:40 | 2027-01-20 12:40 | 26h45 | 28,310 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-20 | FLIGHT | 2027-01-20 01:20 | 2027-01-20 05:55 | 2027-01-20 09:40 | 2027-01-20 12:40 | 12h20 | 17,208 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-21 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-22 | FLIGHT | 2027-01-22 15:20 | 2027-01-22 19:55 | 2027-01-23 09:40 | 2027-01-23 12:40 | 22h20 | 18,654 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-23 | FLIGHT | 2027-01-23 01:20 | 2027-01-23 05:55 | 2027-01-23 09:40 | 2027-01-23 12:40 | 12h20 | 18,720 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-24 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-25 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-26 | FLIGHT | 2027-01-26 10:55 | 2027-01-26 16:30 | 2027-01-27 09:40 | 2027-01-27 12:40 | 26h45 | 56,658 RUB | 17h10 | SVO→AYT Aeroflot; AYT→TLL Pegasus Airlines | baggage recheck, carrier change, long/overnight, separate |
| 2027-01-27 | FLIGHT | 2027-01-27 01:20 | 2027-01-27 05:55 | 2027-01-27 09:40 | 2027-01-27 12:40 | 12h20 | 17,023 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-28 | NO CONNECTION | — | — | — | — | — | — | — | — | — |
| 2027-01-29 | FLIGHT | 2027-01-29 15:20 | 2027-01-29 19:55 | 2027-01-30 09:40 | 2027-01-30 12:40 | 22h20 | 16,854 RUB | 13h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, long/overnight, separate |
| 2027-01-30 | FLIGHT | 2027-01-30 01:20 | 2027-01-30 05:55 | 2027-01-30 09:40 | 2027-01-30 12:40 | 12h20 | 17,208 RUB | 3h45 | VKO→AYT Pegasus Airlines; AYT→TLL Pegasus Airlines | baggage recheck, separate |
| 2027-01-31 | NO CONNECTION | — | — | — | — | — | — | — | — | — |

## Highlights and notes

- **Fastest overall:** **12h20** on Jan 9, 16, 20, 23, 27, 30.
  Cheapest among the fastest options: **Jan 16 — 15,120 RUB**; Jan 27 —
  17,023 RUB; Jan 20/30 — 17,208 RUB; Jan 9 — 18,210 RUB; Jan 23 —
  18,720 RUB.
- **Cheapest overall:** **10,565 RUB**, **30h40**, on Jan 12 and Jan 15 via
  VKO→AYT Pobeda 07:00–12:10 + AYT→TLL Pegasus 09:40–12:40 next day.
  The best-ranked option on Jan 12 is 11,450 RUB (25h20).
- Domodedovo (DME) options are present in the full merged ranking (Jan 1,
  Jan 15, Jan 22, Jan 29), e.g. Jan 15 DME→AYT S7 10:15–15:25 + Pegasus,
  27h25, 16,633 RUB.
- Jan 13 was **NO CONNECTION** in this fresh run: captured Tutu offers did not
  include an arrival early enough for Pegasus 09:40 (earlier single-seat run
  had a 01:50 Unknown-carrier offer yielding 11h50/11,865 RUB; current run did
  not retain a valid early arrival).
- No-connection dates: Jan 2, 3, 4, 7, 10, 11, 13, 14, 17, 18, 21, 24, 25,
  28, 31.
- All valid itineraries are separate-ticket; baggage recheck is always a risk.
  Many have carrier change and/or long/overnight layover.

## Artifacts

- `var/benchmarks/jan2027_twoseat_orchestrated_v2_20261226T222523Z/plan_manifest.json`
- `.../calendars/benchmark_MOW_AYT_TLL_2027-01.md` / `.csv`
- `.../seat1/travel.db`, `.../seat2/travel.db`
- `.../seat1/receipts/`, `.../seat2/receipts/`
