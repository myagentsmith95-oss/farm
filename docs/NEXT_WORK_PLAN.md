# Next Work Plan — Tutu Hardening + Multi-Hub Routes

Saved for the next session. Read-only research is complete; start here when ready
to implement.

## Current state

- Stable rollback anchor: tag `anchor-c208` (`4d9d25c`).
- Latest head before this plan: `5df26d1` (onboarding checklist C210).
- Live probes completed and artifacts saved under
  `var/probes/tutu_weakspots/` (local, ignored):
  - Tutu long result list pages `deep_page*.jpg/json`
  - Tutu direct filter before/after pages
  - Pegasus ESB calendar initial/scrolled pages
  - route probe frames for Ankara/Istanbul.
- No code/DB changes from probes; both seats verified Home.

## Validated findings

- Tutu top chip `Прямой` works: active state with `X`, connecting and
  separate-ticket cards removed across 5 scrolled pages.
- Tutu route matrix:
  - `MOW→AYT` direct offers exist; top visible card misses most options.
  - `MOW→ESB` route exists with direct `AJet 05:30→09:55 VKO→ESB`.
  - generic `MOW→IST` arrives IST / `Стамбул-Новый`, not SAW.
- Pegasus routes:
  - `SAW→TLL` has calendar flights (validated 2027-01-13 and 2027-02-03).
  - `ESB→TLL` route picker uses row `Ankara`; calendar shows
    `ESB — TLL listed with prices EUR` with flight markers.
  - `ESB→TLL` month centering currently fails with
    `delta=306.2px after 14 attempts`; needs no-progress/alternate-swipe fix.

## Implementation order

### 1. Small reusable movement/pixel primitives (targeted, no broad refactor)

- Do **not** move app-specific calendar/parser/recovery code into `farm.vision`.
- Extract only low-level pixel measurement helpers (e.g.
  `farm.vision.pixels`) from `PegasusCalendarSnapshot`: bbox crop,
  background/ink ratio, patch difference, highlight/color check.
- Add `swipe_with_progress` in app layer using existing
  `vision.settle.frame_signature` / `frame_difference`:
  - swipe -> settle -> compare frame signatures
  - retry unchanged swipes with alternate anchor/duration
  - return moved/before/after.
- Add tests; reuse for Tutu result scrolling and Pegasus calendar centering.

### 2. Tutu date-selection reliability

Files: `src/farm/apps/tutu_calendar_view.py`, `src/farm/apps/tutu.py`.

- Extend `TutuCalendarSnapshot.locate_day` with weekday-column geometry so a
  price token / same-number token in another column cannot be selected.
- After tapping a day, wait for settled selection state before tapping
  `Выбрать` (do not treat existing `Выбрать` button as confirmation).
- After returning to form, parse the form date near `Когда` and verify it
  matches the requested date; reopen picker and retry bounded times if not.
- In `_search_day`, on results-date mismatch, return to form and reselect date
  rather than only retrying a fresh screenshot.
- Tests: ignored first day tap, wrong-column collision, stale form date,
  results header mismatch.

### 3. Tutu direct filter activation

Files: `src/farm/apps/tutu.py`, optional result-page helper.

- When `query.direct_only` is true, activate top-bar `Прямой` chip.
- Verify active state with pixel/template/ROI check (adjacent `X` or selected
  chip style), not OCR text alone.
- Wait for actual list reload/settled frame; detect already-active filter when
  persistent across dates.
- Keep local `filter_offers()` safety net; assert no parsed `stops>0` or
  separate tickets are accepted for direct-only queries.
- Fixtures/tests: `route_ayt_before_filter.jpg/json`,
  `route_ayt_after_direct_chip.jpg/json`.

### 4. Tutu complete-card parser hardening

File: `src/farm/apps/tutu_results.py`.

- Replace fixed `dep_cy - 80` card window with boundaries from card gaps,
  CTA/price rows, and next/previous departure rows.
- Parse only complete cards with required fields; skip partial viewport-edge
  cards instead of filling defaults.
- Require explicit Moscow airport label (`Внуково`/`Шереметьево`/`Домодедово`);
  never silently fall back to VKO.
- Canonicalize known carrier OCR aliases (`5Southwind`, `SSouthwind`, `AAJet`,
  etc.); never accept arbitrary labels (`Чартер`, `за одного`, random letters)
  as carrier.
- Match specific airport labels first (`сабиха` before `стамбул`); support
  `Стамбул-Новый` -> IST, `Стамбул-Сабиха` -> SAW.
- Detect `Раздельные билеты` from card header; preserve separate-ticket flag.
- Keep baggage fare variants distinct; dedupe overlapping pages by stable
  flight + fare identity; prefer complete/higher-confidence card on merge.
- Promote probe pages into `tests/vision/fixtures/live/` and add regression
  tests before live collection.

### 5. Tutu safe result pagination

File: `src/farm/apps/tutu.py` (results collection) + shared movement helper.

- Scroll from safe gutter (`x ≈ 0.12–0.15 * display_w`), never over
  `Выбрать билет`.
- Verify movement via frame difference; retry unchanged first swipe with
  alternate coordinates/duration.
- Parse complete cards per page; merge/dedupe across overlap.
- Bounded max pages/time budget; stop on unchanged page after retry or
  consecutive no-new-offer pages; record `truncated` and pages in
  `Coverage.notes`.
- Full-frame guard snapshot before each swipe; search-only, forbidden-screen
  guards stay active.

### 6. Route/place mappings and airport feasibility

Files: `src/farm/apps/tutu.py`, `tutu_results.py`, `pegasus.py`.

- Add Tutu `ESB` place: search `Ankara`, display `Анкара`; parser labels
  `Анкара`/`Эсенбога` -> ESB.
- Add Pegasus `ESB` place: search/display `Ankara`, fallback airport ESB.
- Confirm whether Tutu has direct `MOW→SAW`; if not, either use Pegasus
  `MOW→SAW` as first-leg alternative or exclude Istanbul from same-airport
  routing unless airport-change risk is explicitly allowed.
- Keep same-airport connection rule enforced in ranking.

### 7. Pegasus ESB calendar centering

Files: `src/farm/apps/calendar_viewport.py`, `pegasus_flow.py`.

- Add no-progress detection + alternate swipe retry.
- Validate Dec+Jan two-month content bounds and safe viewport behind
  `Confirm Date`.
- Fixture: `pegasus_esb_tll_calendar_initial.jpg/json`.
- Retest `ESB→TLL` month-level classification and record flight/no-flight
  statuses.

### 8. Validation and collection (only after parser/date/filter fixes)

- Run ruff, mypy `src tools/source_calendar_verify.py`, lint-imports, full
  pytest.
- Live smoke on seat 2 with search-only flows:
  - Tutu `MOW→AYT` direct-only multi-page capture for one date;
  - Tutu `MOW→ESB` direct-only one date with correct date header;
  - Pegasus `SAW→TLL` and `ESB→TLL` calendar day classification.
- Verify both seats Home before/after.
- Only then consider backfilling January 2027 `MOW→AYT` direct offers and
  rebuilding multi-hub ranking.
- Record decisions in `docs/decision-memo.md` and update
  `docs/NEW_APP_ONBOARDING.md` if new failure classes appear.

## Do not repeat (already validated / dead ends)

- **Do NOT rerun Pegasus direct-only scans for `ESB→TLL` or `SAW→TLL` in January 2027 without a new reason.**
  - Pegasus `ESB→TLL` Jan scan took **30m 04s** and confirmed **0 verified direct offers**: 14 `no_direct_offer`, 17 `no_flight`.
  - Pegasus `SAW→TLL` direct check (Jan 13) took **3m 13s** and returned **0 direct offers**.
  - Those routes may have connecting offers via Pegasus, but direct-only second legs are unavailable; do not spend another 30-minute scan unless connecting second legs are explicitly requested or the schedule changes.
- **Ankara hub direct ranking is currently empty:** Tutu `MOW→ESB` has 30 verified direct dates (Jan 2 `no_direct_offer`), but Pegasus `ESB→TLL` has no direct offers. Do not rebuild expecting ESB direct itineraries.
- **Istanbul hub is not same-airport usable yet:** Tutu `MOW→IST` direct offers arrive IST / `Стамбул-Новый`, while Pegasus Istanbul departs SAW. Do not pair them without collecting a verified `MOW→SAW` first leg or explicitly allowing airport-change risk.
- **January 2027 first-leg backfill is already done:** Tutu `MOW→AYT` has 31/31 verified dates with 197 deduped latest-run direct offers; `MOW→ESB` has 30 verified + 1 no-direct. Do not rerun unless fresh prices are requested.
- **Parallel live seats require isolation preflight:** current rig has distinct board serials/video devices, and `tools/check_seat_isolation.py --live-handshake --live-home` passed on 2026-12-26 with a generic multi-seat scheduler smoke. Do not skip the preflight; an earlier parallel attempt with a contended serial path caused `SerialException: write failed: [Errno 5] Input/output error`. Scheduler enforces one phase per seat.
- Latest outputs already generated:
  - `var/calendars/multihub_MOW_TLL_2027-01-01_2027-01-31.md/.csv`
  - `var/calendars/multileg_MOW_AYT_TLL_2027-01-01_2027-01-31.md`
  - `var/calendars/tutu_MOW_AYT_2027-01-01_2027-01-31.md/.csv`
  - `var/calendars/tutu_MOW_ESB_2027-01-01_2027-01-31.md/.csv`

## Guardrails

- Search-only: never log in, book, pay or tap CTA buttons.
- No credentials/PII in git, chat, logs or screenshots; live artifacts under
  `var/` only.
- Always park and verify Home before/after live work.
- Full-frame snapshot required before guarded input; ROI snapshots are
  read-only.
- Keep app-specific semantics in adapters; shared modules only for proven
  reusable primitives.
