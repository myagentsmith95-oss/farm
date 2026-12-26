# Route Calendar Orchestrator

Generic cheap-first orchestration for multi-app flight calendar builds.

## Pieces

- `src/farm/travel/orchestration.py` — pure, app- and phone-free engine:
  - `PhaseRequest` (`calendar_scan` or `search_dates`)
  - `PhaseOutcome` (ok, Home-parked status, calendar statuses, summary/error)
  - `PhaseExecutor` protocol
  - `orchestrate(request, executor)` → `OrchestrationResult`
  - `OrchestrationResult.to_manifest()` — JSON-safe plan/skip/phase record
- `tools/orchestrate_route.py` — CLI + subprocess adapter registry:
  - loads a YAML/JSON `RoutePlaybook`
  - runs cheap calendar-capable sources anchor-leg first
  - converts calendar outcomes to planner evidence
  - runs only planner-selected `(leg, source, dates)` search phases
  - writes `var/plans/<playbook>_<start>_<end>.json` and a receipt
- `docs/playbooks/mow_ayt_tll.yaml` — example MOW→AYT→TLL playbook.

## Example

```bash
.venv/bin/python tools/orchestrate_route.py \
  --playbook docs/playbooks/mow_ayt_tll.yaml \
  --seat seat1 \
  --start 2027-01-01 \
  --end 2027-01-31 \
  --db var/travel.db \
  --out-dir var/calendars \
  --manifest var/plans/mow_ayt_tll_2027-01.json
```

The engine:

1. Scans cheap calendars for sources declared as calendar-capable; runs
   independent scans in parallel waves when multiple seats are configured.
2. Calls `farm.travel.route_plan.plan_route` with collected evidence and the
   playbook to derive explicit tasks and skip decisions.
3. Scans are grouped by leg/source and, with multiple seats, search dates are
   split into balanced per-seat chunks scheduled into waves with one phase per
   seat. Search failures stop remaining work.
4. Requires each phase receipt to report `parked_home: true` before releasing
   the seat; otherwise stops safely.

Multi-seat example:

```bash
.venv/bin/python tools/check_seat_isolation.py --live-handshake --live-home
.venv/bin/python tools/orchestrate_route.py \
  --playbook docs/playbooks/mow_ayt_tll.yaml \
  --seats seat1,seat2 --max-parallel 2 --run-dir var/benchmarks/run1 \
  --start 2027-02-01 --end 2027-02-28 \
  --manifest var/benchmarks/run1/plan_manifest.json
# combine per-seat DBs during ranking:
.venv/bin/python tools/rank_multileg.py --db var/benchmarks/run1/seat1/travel.db \
  --db var/benchmarks/run1/seat2/travel.db --origin MOW --hub AYT --destination TLL \
  --start 2027-02-01 --end 2027-02-28
```

## Adding another application

Register an `AppAdapter` for the source, either by extending
`builtin_adapters()` or passing `adapters={...}` to `tools.orchestrate_route.main`:

```python
AppAdapter(
    source="newapp",
    supports_calendar=True,          # cheap calendar scan available?
    build_calendar=my_calendar_argv, # (request, context, log, session) -> argv
    build_search=my_search_argv,     # explicit `request.dates` search argv
)
```

Each command must:

- accept the phase route/range and, for search phases, an explicit date list;
- append a JSON receipt to its `--log` path with `ok` and `parked_home`;
- for calendar phases, either emit `calendar_days` (`flight`, `no_flight`,
  `ambiguous`) and `observed_at`, or write calendar observations to `--db`
  that the manager can load for that source/route/range.

The playbook is source-agnostic: another app can be swapped into a leg by
changing `sources` in the playbook once its adapter is registered.

## Live verification (seat 1, Jan 2027 MOW→AYT→TLL)

- Orchestrated full build on a separate benchmark DB:
  `var/benchmarks/jan2027_seat1_orchestrated_20261226T163224Z`.
- 4 phases, exit 0, all phases parked Home, wall 37m45s:
  Pegasus calendar-only 102s; Tutu month calendar 76s; Tutu search on
  18 planned dates 1531s; Pegasus search on 9 flight dates 556s.
- 13 of 31 Tutu dates were skipped by the planner.
- After the Q4 missing-direct-chip pagination fix, a targeted Jan 6 rerun
  restored 17 viable departure dates and benchmark ranking parity.
- Effective end-to-end with the correction: ~39m35s vs ~62m46s baseline.

## Safety rules

- One app phase per seat at a time. Concurrent live seats require a passing
  `tools/check_seat_isolation.py --live-handshake --live-home` preflight and
  distinct board/capture devices; no two phases share a seat.
- Search-only: never log in, book, or pay.
- A non-Home-parked phase aborts the run.
- No-flight month guard: a month with zero flight markers is downgraded to
  ambiguous/unknown rather than trusted as all-no-flight.
- No credentials/PII in manifests, receipts, logs or git; artifacts stay
  under `var/`.
