# Speed + Route-Playbook Plan

Status: Steps 1-4 implemented and live-verified on seat 1 (pure route planner,
split phases, generic orchestrator + MOW→AYT→TLL playbook, ~38-40m fresh
build vs ~63m baseline). Two-seat isolation + generic N-seat scheduler Step 1
implemented and validated (`docs/SEAT_SCHEDULER_PLAN.md`); next speed step:
automatic retry/requeue for failed/truncated date chunks, then freshness cache.
Dates: 2026-12-26.
Related: `docs/NEW_APP_ONBOARDING.md`, `docs/NEXT_WORK_PLAN.md`,
`docs/decision-memo.md` (C211-C213), accepted PR docs
`docs/agent-android-borrowing-proposal.md`,
`docs/vision-pipeline-design.md`, `docs/updated-vision-proposals.md`.

## Baseline measurements

Fresh seat-1 full January 2027 MOW→AYT→TLL build (separate benchmark DB):
- Tutu calendar scan: 80.7s
- Tutu MOW→AYT direct verification (31 dates): 2670.8s (~44m31s)
- Pegasus AYT→TLL verification (month scan + 9 flight searches): 909.0s
- Pegasus Jan 1 no-flight retry: 94.7s
- Export + ranking: 0.18s
- Clean successful phase sum: ~62m46s
- Bottleneck: Tutu direct verification = ~71% of total

Known expensive dead ends:
- Pegasus ESB→TLL direct January scan: 30m04s, 0 verified direct offers.
- Pegasus SAW→TLL direct Jan 13 check: 3m13s, 0 direct offers.
- Tutu MOW→IST arrives IST, while Pegasus Istanbul departs SAW (same-airport mismatch).

## Two improvement tracks

### A. Logical / algorithmic speed

Make route research and calendar builds planner-driven rather than fixed-range
adapter loops.

1. **Generic route/date graph**
   - model legs as source-agnostic edges with airports, sources, layover rules
   - providers expose cheap `scan_calendar/availability` and expensive
     `search_date`
   - propagate feasible dates forward/backward through the graph
   - use union of provider availability for each leg
   - keep unknown/ambiguous dates searchable; prune only proven impossible dates

2. **Route playbooks for known corridors**
   - declarative profile: legs, sources, anchor leg, date propagation,
     connection/airport constraints, freshness TTL, generic fallback
   - first playbook: `MOW→AYT→TLL`
     - scan Pegasus `AYT→TLL` flight dates D first
     - derive candidate Tutu `MOW→AYT` dates as `D ∪ (D-1)`
     - search Tutu only those dates
     - keep all month Tutu calendar observations for non-candidate dates and
       mark them no-valid-connection
   - validated candidate count: 18 instead of 31 for January 2027
     (9 Pegasus flight dates, D ∪ D-1; early estimate said 17)
   - expected fresh build: ~40-42m before OCR optimizations

3. **Negative-route evidence with scope + expiry**
   - record known dead ends (e.g. Pegasus ESB→TLL direct Jan 2027) with source,
     route, mode (direct_only), observed timestamp, month scope, TTL
   - never rerun a 30m scan for a proven dead end unless stale/out-of-scope or
     connecting second legs are explicitly requested

4. **Split cheap calendar phase from offer search phase**
   - `calendar_scan` returns service/availability dates/prices only
   - `search_dates` takes explicit candidate dates
   - needed by planner/playbooks and route preflight

5. **Route preflight before full scans**
   - for an unknown candidate route, do cheap calendar scan + one representative
     direct quote per leg
   - reject/fix route before spending a full-month verification budget

6. **Plan output / coverage provenance**
   - every task includes source/route/date
   - every skipped date records reason and evidence timestamp/source
   - fallback event recorded when anchor data is stale/unknown/failed

7. **Caching / incremental refresh**
   - reuse fresh availability + verified offers; refresh only stale/requested dates
   - re-export/rank from SQLite in <1s

### B. Technical / vision / UI speed

From accepted PR #176 + measured review, prioritized after correctness:

1. **P0 correctness fixes first**
   - accept Cyrillic `Р` as ruble sign in all Tutu price parsers + fixtures
   - guard month-level `no_flight`: if zero days classify FLIGHT in month,
     downgrade NO_FLIGHT to AMBIGUOUS; do not persist all-no-flight blindly

2. **Tutu paging completeness**
   - paginate fallback even if direct chip label missed (strict direct filter
     unavailable path must not assume page 1 is complete)
   - record explicit `stop_reason`: no_movement/header_mismatch/no_new_offers/
     page_limit
   - tune larger swipe (~0.30 height) only with repeated-offer overlap check

3. **OCR cost reduction**
   - benchmark tiny OCR models on the host; gate adoption on parser-output
     equality (offers/calendar dates), especially Cyrillic Tutu
   - Pegasus Latin UI is the first tiny-model candidate

4. **Settle correctness**
   - crop frame signatures to phone `view.area`
   - ignore status-bar band + add localized churn/tile-max spinner veto
   - recalibrate live thresholds for motion/swipe progress helpers

5. **Snapshot/template reuse**
   - reuse just-taken full snapshots for Pegasus route-field guards
   - cache template PNGs by path+mtime
   - cheap-first waits (signature/settle/local template before OCR) later;
     do not weaken full-frame forbidden-screen guards

6. **Safe two-seat scheduling**
   - only after validating independent boards/ports; earlier parallel attempt
     hit serial I/O errors
   - schedule independent routes across seats with CPU budget

## Starting implementation order

1. **Pure planner foundation (no phone needed) — DONE**
   - `src/farm/travel/route_plan.py`, `tests/travel/test_route_plan.py`
   - implemented: anchor date propagation (`D`, `D-1`), stale/unknown/
     all-no-service generic fallback, TTL/expiry checks, airport mismatch
     blocking, multi-source availability union, explicit skip provenance
   - deferred to step 3: wiring adapters and CLI to the planner
2. **Split calendar scan vs offer search — DONE**
   - `tools/source_calendar_verify.py`:
     - `--calendar-only` runs only month-level classification, records
       `no_flight` dates, reports `calendar_days`, and performs zero quote
       calls (no per-day fallback in this phase)
     - `--dates YYYY-MM-DD,...` skips calendar scan and searches exact dates
     - receipts now include `phase`, `search_dates`, `quote_calls`
   - `tools/tutu_calendar_verify.py`:
     - `--dates YYYY-MM-DD,...` searches an explicit candidate list, including
       dates whose calendar observation was unavailable/failed or absent
     - receipts include `selected_dates`; lightweight `tutu_calendar.py` remains
       the explicit cheap calendar-only phase
   - tests cover zero-search calendar-only, exact-date filtering, invalid
     combinations, and unattached explicit-date searches
   - benchmark DB projection (Jan 2027 AYT→TLL has 9 flight dates): planner
     yields 18 first-leg candidates, skipping 13 of 31 Tutu search dates;
     at measured 2670.8s / 31 dates this saves ~18m40s (~42% of Tutu
     verification) before OCR changes
3. **Wire MOW→AYT→TLL playbook — DONE (orchestrator/CLI)**
   - `src/farm/travel/orchestration.py`: generic PhaseRequest/PhaseOutcome/
     PhaseExecutor protocol and `orchestrate()` engine. Runs calendar-capable
     sources anchor-leg first, converts outcomes to AvailabilityEvidence,
     calls route_plan, then executes search-date groups with fail-fast phase
     failures and Home-park safety checks. No app/OCR/subprocess imports.
   - `tools/orchestrate_route.py`: YAML/JSON playbook loader, generic
     `AppAdapter` registry (Pegasus/Tutu/Wizz built in), subprocess phase
     executor reading append-only receipts, JSON plan manifest and receipt.
     Receipt outcomes are JSON-safe including tasks, skips, evidence times,
     phase statuses and errors.
   - `docs/playbooks/mow_ayt_tll.yaml`: first declarative playbook.
   - Added all-no-flight month guard in `source_calendar_verify`: a month with
     zero flight markers is downgraded to ambiguous instead of persisting
     all-no-flight evidence.
   - Live benchmark completed and verified (see step 4); persistent
     negative-route store remains the next database/graph step.
4. **Benchmark seat 1 again — DONE**
   - fresh orchestrated seat-1 Jan 2027 run on separate benchmark DB
     `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z`:
     4 phases, exit 0, all phases parked Home, wall **37m45s**
     (Pegasus calendar 102s, Tutu calendar 76s, Tutu search 18 dates 1531s,
     Pegasus search 9 dates 556s). Planner skipped 13 of 31 Tutu dates.
   - live run exposed Q4: Jan 6 missing direct chip caused early return after
     page 1 (1 offer instead of 9-10). Fixed pagination fallback + regression
     test; targeted seat-1 Jan 6 rerun took 1m50s and restored 17 viable
     departure dates, top Jan 13 11h50 11,865 RUB, Jan 6 11h50 26,373 RUB.
   - effective end-to-end with correction ~39m35s vs ~62m46s baseline
     (~23m saved, ~37%); a fresh fixed run skips the extra retry.
5. **P0/P1 speed batch**
   - done: Q2 all-no-flight month guard, Q4 missing-direct-chip pagination
   - remaining: Q1 Cyrillic `Р` ruble regex, paging `stop_reason`,
     snapshot reuse, settle crop, tiny OCR benchmark
6. **Tiny OCR host benchmark + adoption if parser equality holds**
7. **Measure again; then consider synchronous pipeline/state-key work from PR #175**

## Owner-ordered next steps (26 Dec)

### A. Route availability / negative-evidence store with scope + expiry

Make route graph knowledge persistent and queryable instead of living only in
Markdown notes or `builtin_adapters()`:

- Add append-only DB records for route availability/negative evidence:
  source, origin, destination, direct_only mode, status
  (`available` / `no_service` / `no_direct_offer`), observed_at, scope
  (month/date range), expires_at/TTL, evidence receipt/run reference.
- Planner/orchestrator reads fresh in-scope evidence and skips proven dead
  ends; stale, expired, out-of-scope or mode-mismatched evidence falls back to
  normal probes.
- Seed known verified dead ends with scope/expiry:
  - Pegasus direct `ESB→TLL` none in Jan 2027 (14 `no_direct_offer`,
    17 `no_flight`, ~30m scan)
  - Pegasus direct `SAW→TLL` none on Jan 13 probe
  - `MOW→IST` Tutu arrives IST, Pegasus Istanbul departs SAW (airport mismatch)
- Keep observed ad-hoc calendars and negative evidence separate; record
  provenance and never silently reuse stale negative facts.

### B. Build February 2027 MOW→AYT→TLL calendar — DONE

- Ran generic orchestrator on seat 1 against isolated benchmark DB
  `var/benchmarks/feb2027_seat1_orchestrated_20261226T181611Z` for
  `2027-02-01..2027-02-28`.
- Pegasus flight dates confirmed: `3,6,10,13,17,20,24,27`; 16 Tutu candidate
  dates `D ∪ D−1`; no fallback.
- Main run 47m04s; targeted retries: Pegasus failed dates 3/6/10/13 6m51s,
  Tutu Feb 24 1m36s; effective total 55m31s.
- Final statuses: 16/16 Tutu verified, 8/8 Pegasus verified, 20 no-flight,
  0 failed; all 16 direct-filter coverage notes active/not truncated.
- 16 viable departure dates, 30 ranked itineraries; cheapest Feb 19 16,957 RUB
  (22h20), fastest cheapest Feb 6 21,073 RUB (12h20); DME viable Feb 12/26.
- Report: `docs/FEB2027_ORCHESTRATED_FLIGHT_OPTIONS_REPORT.md`; Home verified,
  both seats idle.

## Knowledge capture

Durable repo records:
- `docs/decision-memo.md` - append-only decisions C183..C213
- `docs/NEW_APP_ONBOARDING.md` - failure classes/checklist for future apps
- `docs/NEXT_WORK_PLAN.md` - active plan + validated dead ends
- accepted PR docs under `docs/` (agent-android borrowing, pipeline design,
  updated vision proposals)
- live fixtures under `tests/vision/fixtures/live/`
- benchmark logs/artifacts under ignored `var/benchmarks/` and
  `var/log/receipts/`

This document records the accepted two-track speed/route-playbook plan.
