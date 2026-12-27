# N-Seat Isolation + Scheduler Plan

Status: Step 1 implemented and validated on both current seats (no Docker).
See `docs/TWO_SEAT_RUN_CHECKLIST.md` for the reproduce/avoid checklist before
the next live run.

## What existed before Step 1

- Two seats in `seats/rig.yaml` with distinct board serials, capture cards,
  touch calibration and visual identities.
- `AppSession`, `seat_ctl.open_backend_for_seat()` and phase CLIs were already
  seat-generic (`--seat`, `--console`).
- Per-phase Home parking, receipts and backend/OCR child processes existed.
- `TravelStore` uses SQLite WAL + busy timeout.
- The orchestrator was single-seat and sequential:
  - `PhaseRequest` had no seat
  - `OrchestrationRequest` had no seat pool/parallelism
  - CLI had one `--seat`, one DB/out-dir/receipts path
  - no date splitting, scheduler or parallel wave execution
  - `rank_multileg.py` read one DB.
- Historical `SerialException` on a prior parallel attempt made concurrent
  live seats unsafe until explicitly revalidated.

## What Step 1 added

### Pure seat-aware scheduling (`farm.travel.orchestration`)

- `PhaseRequest.seat` (normalized) and `seat` in phase manifest records.
- `PhaseWave`, `normalize_seats()`, `split_search_phase()`,
  `schedule_phases()`, `split_and_schedule_search()`:
  - balanced contiguous date chunks across worker seats
  - deterministic waves with one phase per seat
  - `max_parallel` bound
  - every search date assigned exactly once
  - forced seat conflicts deferred to a later wave
- `OrchestrationRequest.seats`, `max_parallel`, `split_search_dates`.
- `orchestrate()` now:
  - runs independent calendar scans across seats in waves
  - splits search date groups across seats when enabled
  - accepts executors exposing `run_wave()` while remaining compatible with
    single-request `PhaseExecutor.run()`
  - preserves Home-park and fail-fast semantics.

### Multi-seat tool executor (`tools/orchestrate_route.py`)

- CLI accepts repeatable `--seat` or `--seats seat1,seat2` (generic N seats).
- `--max-parallel` (default 2), `--no-split-search-dates`, `--run-dir`.
- Per-seat `ToolContext`:
  - with `--run-dir`: `<run>/<seat>/travel.db`, `<run>/<seat>/calendars`,
    `<run>/<seat>/receipts`
  - multi-seat without `--run-dir`: derived per-seat DB/out/receipt paths
  - single-seat keeps legacy paths.
- `SubprocessPhaseExecutor` supports a context map, resolves seat on each
  request, and `run_wave()` executes wave phases concurrently via
  `ThreadPoolExecutor`, preserving request order.
- Phase receipt filenames include seat id; manifest records `seats`,
  `max_parallel`, `seat_contexts`, and per-phase `seat`.

### Isolation preflight (`tools/check_seat_isolation.py`)

- Read-only default:
  - unique `device_id`, board serials, video keys, ADB serials
  - board/card resolution and duplicate resolved nodes/serials
  - console `/api/seats` presence/freshness/errors
  - frame fetch + configured `visual_id` hue identity (mismatch = error,
    unknown = warning)
- Optional controlled live checks:
  - `--live-handshake`: opens all seat boards concurrently, handshake + RES
  - `--live-home`: additionally sends `KEY HOME` twice per seat concurrently,
    sleeps, re-checks console/frames/visual identity
- Emits JSON with `ok`, errors, warnings, topology/console/live details.

### Combined per-seat ranking

- `tools/rank_multileg.py --db` is repeatable and unions offers from multiple
  per-seat SQLite DBs before normal dedupe/connection ranking.

## Validation results

1. Unit/CI: full suite **1275 passed**; ruff/mypy/lint-imports clean.
2. Read-only isolation preflight:
   - seat1 board `5C63001367` -> `/dev/serial/by-id/...`; card `/dev/video2`
   - seat2 board `5C63002523` -> `/dev/serial/by-id/...`; card `/dev/video0`
   - both frames fresh, status IDLE, visual hue match (`10.6` / `159.2`) -> ok
3. Live isolation preflight (`--live-handshake --live-home`):
   - both boards opened/handshaked concurrently, no SerialException
   - both seats received HOME keys concurrently
   - post-home frames fresh and visual identity still ok -> exit 0
4. Two-seat live scheduler smoke:
   - benchmark `var/benchmarks/twoseat_smoke_20261226T194738Z`
   - range 2027-02-19..2027-02-20, seats seat1+seat2, max_parallel 2
   - orchestrator exit 0, all phases ok + Home parked
   - calendar wave ran Pegasus seat1 + Tutu seat2 concurrently
   - Tutu candidate dates split across seats (`Feb 19` seat1, `Feb 20` seat2)
   - Pegasus search ran on seat1
   - `rank_multileg --db seat1/travel.db --db seat2/travel.db` combined both
     DBs successfully: Feb19 16,957 RUB / 22h20, Feb20 28,723 RUB / 12h20
   - note: smoke wall was 18m21s because one seat's Tutu attempt failed once and
     retried; no serial errors. Automatic retry/requeue remains Step 2.
   - both seats Home parked and visually verified after the smoke.

## Next speed steps

1. Two-seat isolation + generic scheduler — **DONE (Step 1)**
2. Automatic retry/requeue for failed or truncated date chunks
3. Freshness cache / incremental refresh
4. Local OCR tiny-model benchmark gated on parser-output equality
5. Snapshot/template reuse and cheaper settle/waits
6. Tutu paging step/overlap/stop-reason optimization
7. Route negative-evidence store with TTL (dead-end prevention)
