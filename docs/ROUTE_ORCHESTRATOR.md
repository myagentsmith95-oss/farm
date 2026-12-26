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

1. Scans cheap calendars (anchor leg first) for sources declared as
   calendar-capable; failed calendar scans become uncertainty, never pruning.
2. Calls `farm.travel.route_plan.plan_route` with collected evidence and the
   playbook to derive explicit tasks and skip decisions.
3. Groups tasks by leg and source declaration order; runs one explicit
   `search_dates` phase per source/leg. Search failures stop remaining work.
4. Requires each phase receipt to report `parked_home: true` before moving to
   the next app; otherwise stops safely.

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

## Safety rules

- One seat, one app phase at a time; no concurrent live seats.
- Search-only: never log in, book, or pay.
- A non-Home-parked phase aborts the run.
- No-flight month guard: a month with zero flight markers is downgraded to
  ambiguous/unknown rather than trusted as all-no-flight.
- No credentials/PII in manifests, receipts, logs or git; artifacts stay
  under `var/`.
