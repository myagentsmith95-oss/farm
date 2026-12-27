# Two-Seat Parallel Run Checklist (Reproduce / Avoid)

Use this before the next two-seat orchestrated flight-calendar run.

## Reproduce these steps

1. **Start clean and isolated**
   - Run read-only preflight:
     ```bash
     .venv/bin/python tools/check_seat_isolation.py
     ```
   - Run live preflight with concurrent board handshake + Home:
     ```bash
     .venv/bin/python tools/check_seat_isolation.py --live-handshake --live-home
     ```
   - Require `ok: true`, no errors, distinct board/card mappings, fresh frames,
     matching visual hues.

2. **Dismiss known permission dialogs before the run**
   - Pegasus on a fresh seat/model can show an Android location permission
     dialog. `tools/pegasus_quote._prepare_pegasus` now handles it by tapping
     `Deny & don't ask again`, else `Deny`.
   - Warm each seat's Pegasus app through launch/prepare once if permissions or
     onboarding state are unknown.

3. **Warm Tutu so both seats are in the target month**
   - Before a new target month, ensure each seat's Tutu form/date picker is not
     left on a different month from a prior run. A prior Feb 19/20 smoke left
     both seats on February; the next January run produced early date-selection
     failures until seats were warmed/recovered to January.
   - A quick one-date Tutu probe (or equivalent warm-up) per seat is preferable
     to risking a full failed month.
   - In the valid v2 run, seat1 was warmed to Jan 1 and seat2 had Jan 31; both
     then completed their split January dates with 0 final failures.

4. **Use isolated per-seat storage**
   - Always use `--run-dir` for multiple seats:
     ```bash
     .venv/bin/python tools/orchestrate_route.py \
       --playbook docs/playbooks/mow_ayt_tll.yaml \
       --seats seat1,seat2 --max-parallel 2 \
       --run-dir var/benchmarks/<run> \
       --manifest var/benchmarks/<run>/plan_manifest.json \
       --start 2027-01-01 --end 2027-01-31
     ```
   - This keeps `<run>/seat1/travel.db` and `<run>/seat2/travel.db` separate,
     plus per-seat calendars and receipts.

5. **Validate the orchestrator result before ranking**
   - Require `exit == 0`, `manifest.ok == true`.
   - Require **`plan.fallback_used == false`** and plan tasks expected
     (`Tutu 18 / Pegasus 9` for Jan 2027 MOW→AYT→TLL).
   - Every phase must have `ok: true` and `parked_home: true`.
   - Check latest statuses: Tutu all 18 verified, Pegasus all 9 verified (plus
     no-flight days), 0 final failed.
   - Check every Tutu search receipt/coverage note:
     `direct_filter=active`, `truncated=False`.

6. **Combine per-seat DBs for ranking**
   ```bash
   .venv/bin/python tools/rank_multileg.py \
     --origin MOW --hub AYT --destination TLL \
     --start 2027-01-01 --end 2027-01-31 \
     --db var/benchmarks/<run>/seat1/travel.db \
     --db var/benchmarks/<run>/seat2/travel.db \
     --out var/benchmarks/<run>/calendars/benchmark_MOW_AYT_TLL_2027-01.md
   ```

7. **Park and verify both seats after the run**
   - Park each seat clean (recents + close-all + HOME x2).
   - Re-run read-only isolation preflight; both visual hues should be `ok` and
     both seats Home/IDLE.
   - Save the manifest, summary JSON, calendar report, and receipts under the
     benchmark directory.

## Avoid these failure modes

- **Do not continue a run after `fallback_used: true`** silently. The first
  invalid Jan attempt had the Pegasus anchor calendar fail, then fell back to
  searching all 31 Tutu/Pegasus dates and spent ~1h52m with many failures.
  If the anchor scan fails or fallback triggers, stop and fix/retry the phase
  first (or let automatic retry land in Step 2).
- **Do not run parallel while an Android dialog/app modal blocks one seat.**
  Pegasus location permission was the v1 root cause; always verify reachable
  search form on each seat.
- **Do not leave seats on different/stale app months** between smoke and full
  run; especially Tutu date picker/state after previous-month probes.
- **Do not use `max_parallel > 2` on the current 8-core host without measuring.**
  Two parallel Tutu searches already slowed per-date OCR substantially
  (valid v2: 34m06s vs single 37m45s; only ~10% main-run saving). Parallelism
  is safe after preflight, but OCR is the bottleneck.
- **Do not compare against an old calendar without checking live price/offer
  drift.** Examples: Jan 5 Southwind was 22,590 RUB in the v2 run vs 22,500
  earlier; Jan 13 was NO CONNECTION in v2 because the captured Tutu offers
  lacked the early 01:50 arrival that had produced 11h50/11,865 RUB in the
  earlier single-seat run.
- **Do not assume two seats give 2x.** Expect wave barriers and OCR
  contention; next speed gains require Step 2 retry/requeue, freshness cache,
  and OCR/paging optimization.
- **Do not omit DME in reports.** The full ranker includes DME options (Jan 1,
  15, 22, 29 in the v2 merged result); keep the report table and DME section
  complete.

## Known valid reference run

- Dir: `var/benchmarks/jan2027_twoseat_orchestrated_v2_20261226T222523Z`
- Parallel wall: **34m06s**
- Calendar wave **2m17s**; Tutu 18 dates split 9/9 **20m10s**; Pegasus 9 dates
  split 5/4 **11m33s**
- 16 viable departure dates, 46 ranked itineraries
- Jan 16 15,120 RUB (12h20) fastest-cheapest; Jan 12/15 10,565 RUB (30h40)
  cheapest overall
- Report: `docs/JAN2027_TWOSEAT_FLIGHT_CALENDAR.md`
