# Speed + Route-Playbook Plan

Status: Step 1 implemented (pure route planner + unit tests); next step is
splitting calendar scan from offer search.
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
   - expected Tutu verification dates: 17 instead of 31 for January 2027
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
   - deferred to step 2: wiring adapters and CLI to the planner
2. **Split calendar scan vs offer search**
   - add explicit calendar-only phase and explicit date-list search to CLI/tools
3. **Wire MOW→AYT→TLL playbook**
   - Pegasus anchor calendar first; Tutu candidate dates D/D-1; generic fallback
   - add negative evidence entries for ESB/SAW/Istanbul mismatch with TTL
4. **Benchmark seat 1 again**
   - target: 17 Tutu verification dates, fresh build <=~42m without OCR changes
5. **P0/P1 speed batch**
   - Q1/Q2 correctness, paging stop reasons, snapshot reuse, settle crop
6. **Tiny OCR host benchmark + adoption if parser equality holds**
7. **Measure again; then consider synchronous pipeline/state-key work from PR #175**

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
