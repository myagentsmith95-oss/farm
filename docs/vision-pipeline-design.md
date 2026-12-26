# Design: a reusable synchronous vision pipeline for farm

Status: design proposal, read-only analysis, not yet implemented.
Date: 2026-12-26
Related: `docs/agent-android-borrowing-proposal.md` (PR #174,
https://github.com/myagentsmith95-oss/farm/pull/174) - this document designs
the orchestration layer that proposal's Phases 1-2 assume.
Reference implementation: https://github.com/minpeter/agent-android
(`crates/agent-android-vision/src/dag.rs`, v0.11.0); patterns only, no code
copied (AGPL boundary as recorded in PR #174).

## 1. Question and answer

Can farm have a vision pipeline that is reusable (across seats, devices and
apps), synchronous (deterministic, caller-blocking, no async machinery), and
generic (app vocabulary stays out of the core)?

Yes - and farm is already most of the way there. The recognition core is
generic and synchronous today. What is missing is one layer above it: the
orchestration (fetch -> settle -> recognize -> fuse -> state -> confirm ->
guard) currently lives inside `AppSession` and is re-hand-rolled per app flow.
This document proposes extracting that layer into a small declarative,
sequentially executed pipeline, without changing engines, adapters, parsers
or the tap path.

## 2. Current state (evidence at HEAD `ba1e3ff`)

Already generic and worth keeping untouched:

- `Recognition.resolve(target, frame) -> list[Detection]` with Target as data
  (Template/Text/Feature/Color/AllOf/AnyOf), one `Engine` protocol, and two
  working engines: in-process `OpenCVTemplateEngine` and `MaaProcessEngine`
  (LGPL subprocess over stdio). Adding an engine (e.g. a future ONNX detector)
  requires no caller changes.
- `Detection` carries box, score, text, label, engine and `latency_ms`;
  `FrameImage` decodes once; `FrameView` owns capture->display geometry, so
  the pipeline never needs to know seat calibration.
- `AppSession.snapshot()` fetches once and OCRs once, then many queries reuse
  the detections. Forbidden-screen guards, receipts, and fail-closed misses
  (`[]`, never a guess) are established behaviour.

Not yet a pipeline (the problems this design addresses):

- Orchestration is scattered: `AppSession.wait_for/snapshot/tap_*`, a second
  settle in `capture/settle.py` beside `vision/settle.py`, and duplicated
  snapshot loops in `pegasus_flow.py`, `tutu.py`, `wizzair_flow.py`
  (~20 direct `session.snapshot()` call sites).
- `wait_for` polls the expensive primitive: every poll is a full Maa OCR
  round-trip (fetch -> decode -> JPEG encode -> base64 -> stdio -> OCR),
  capped by attempt count rather than by cost. Cheap signals (frame signature,
  local template) are never tried first.
- Regions are static rects on a Target. There is no relative ROI ("search
  near the anchor found in the previous step"), no fallback chain (a local
  template miss does not escalate to Maa feature matching), and no
  cross-frame confirmation (first single-frame hit wins).
- Settled-ness is whole-frame mean difference over a squashed 160x90
  signature, status bar included: small spinners dilute into "settled",
  ticking clocks can block settling.

## 3. Design

### 3.1 Principles

1. Synchronous from the caller's side: one blocking call returns a result
   object or raises a typed timeout, exactly like `wait_for` today. Polling
   happens inside the executor, single-threaded, against an injected
   clock/sleep seam (preserves deterministic corpus-replay tests).
2. Sequence, not graph: a named list of steps with fallback lists and
   relative ROIs. This deliberately stops short of agent-android's full
   VisionDag (arbitrary next/on_error edges, `dag.rs` ~3,300 lines), which
   becomes a second programming language to debug. The value we need -
   staged cheap-to-expensive recognition with ROI inheritance - does not
   require arbitrary edges.
3. The pipeline ends at detections: it never taps. Action stays with the
   runner/HID adapters, preserving farm's detect-then-act separation and
   the guarded-tap flow.
4. App vocabulary stays out: the core knows steps, targets, regions,
   fingerprints and coverage. Anchors, labels, OCR model/language, forbidden
   texts and all result parsing (calendar cells, prices) are supplied by the
   app layer as data or downstream code.
5. Observable by construction: every step appends attempts and per-engine
   latency to the result/receipt trace. A failure must be explainable from
   the trace alone.

### 3.2 Stages

Each stage is a pure synchronous function/screen over a `FrameImage`; the
executor composes them per step spec.

1. Fetch - capture adapter `grab()` -> `FrameImage` + cheap signature
   (existing `vision/settle.py` signature, computed from already-fetched
   frames; no extra grabs for settle checks).
2. SettleGate - signature diff with status-band ignore and a localized-churn
   veto (small fast-changing region = spinner/loading, never settled;
   pattern after agent-android `widgets.rs` `detect_spinner_motion`).
   Replaces the three duplicate settle implementations.
3. RecognizeStep - one Target plus:
   - roi policy: `Full | Fixed(rect) | FromPreviousMatch(name)`. Rects are
     declared in phone-display normalized space and mapped through
     `FrameView` by the executor (one mapping point, instead of today's
     per-call conversions in session code).
   - fallback chain: ordered targets tried on miss within the same ROI
     (local template -> Maa feature -> OCR text), each stamped separately.
   - signature-keyed cache: same (frame signature, target, roi) returns the
     cached detections at ~zero cost, so repeated steps on an unchanged
     screen are free.
4. FuseStep - pure transform over detection lists: status-bar chrome drop,
   wrapped OCR line merging, horizontal-row confidence relaxation, badge
   separation (pattern after agent-android `fusion.rs`
   `fuse_text_and_icons`, about detection lists only - no AX tree exists on
   the HDMI path).
5. StateStep - canonical fingerprint of the fused set (sorted normalized
   texts/labels, transient clock/battery band excluded; pattern after
   `diff.rs` `canonical_element_key`) plus coverage ratio -> generic verdict
   Settled / Loading / Blank / Unknown. Apps map fingerprints to their own
   state names outside the core.
6. ConfirmStep - require the same anchor and fingerprint on N consecutive
   settled frames; N is per-step data (1 for read-only waits, 2 before
   consequential taps).
7. GuardStep - forbidden anchors evaluated on the same snapshot before any
   hit is returned (existing behaviour, made an explicit stage).

### 3.3 Spec and result shapes (sketch, names indicative)

    Step(name="calendar-anchor",
         target=TemplateTarget("calendar_tab"),
         roi=Full, confirm=1, timeout_s=10)
    Step(name="departure-chip",
         target=TemplateTarget("chip_direct"),
         roi=FromPreviousMatch("calendar-anchor"),
         fallback=(FeatureTarget(...),),
         confirm=2, timeout_s=8)
    Step(name="results-ready",
         target=TextTarget("results"),
         roi=FromPreviousMatch("calendar-anchor"),
         cheap_first=TemplateTarget("results_banner"),
         confirm=1, timeout_s=15)

    PipelineResult(status=hit|miss|timeout|forbidden|unknown,
                   detections={step_name: Detection, ...},
                   snapshot=ScreenSnapshot,
                   trace=[StepTrace(step, attempts, engine_latency_ms, ...)])

`cheap_first` encodes the polling order inside a step: signature-changed ->
settled -> cheap local target -> expensive target. The executor owns the
deadline (`timeout_s`, monotonic clock) and the poll cadence; callers stop
reasoning about attempt counts.

### 3.4 Where it sits in farm's layering

- New module under `vision/` (e.g. `vision/pipeline.py`) beside
  `recognition.py`; depends only on types already imported by recognition
  (`Target`, `Detection`, `FrameImage`, `FrameView`) plus the capture
  protocol. No import from `apps/` or `adapters/` (layering rules enforced
  by `lint-imports` remain intact).
- `AppSession` becomes a thin adapter: `snapshot()` = pipeline with a single
  full-frame OCR step (signature-cached); `wait_for()` = pipeline with
  SettleGate + GuardStep + anchor step(s); `tap_target` runs the pipeline,
  then the existing guarded HID tap. Public session API and all app flows
  keep working unchanged during migration.
- `runner/loop.py` expectations (`expect_present/absent/...`) can delegate
  to the same executor instead of maintaining a second polling loop.
- Parsers (`pegasus.py`, `tutu_calendar.py`, `wizzair.py`, `pixels.py`
  measurements) are untouched: they consume `Detection`s and snapshots
  exactly as today.

### 3.5 Reuse matrix

| Axis | What changes | What stays |
|---|---|---|
| Seat / device | capture adapter, calibration (`FrameView`), template library path | pipeline, steps, parsers |
| App | step specs (anchors, regions, OCR model), forbidden texts, parsers | executor, stages, engines |
| Engine | new `Engine` implementation behind `Recognition` | pipeline, steps, flows |

## 4. Alternatives considered

- Full agent-android VisionDag (graph edges, next/on_error): rejected -
  complexity and debuggability cost (~3,300 lines upstream) for capability
  the flows do not need; Maa pipelines remain available inside the service
  for recognizer composition.
- Async/event-driven pipeline: rejected - seats are sequential by nature
  (tap -> wait -> tap), the Maa subprocess is stdio-synchronous, and blocking
  execution is what makes corpus replay deterministic. Process-per-seat
  isolation already provides parallelism where it matters.
- Daemon observe service (agent-android's model): rejected - IPC failure
  modes bought with nothing, while the seat loop is in-process and sync.
- Maa pipeline JSON only: insufficient - it composes recognizers inside the
  service but leaves fetch/settle/guard/confirm/tap coordination ad hoc in
  the flows, which is where the current bugs and latency live.
- Status quo: rejected - `AppSession` keeps absorbing per-app orchestration;
  each new flow re-pays the polling, confirmation and settle bugs.

## 5. Migration plan (incremental, behaviour-preserving per step)

1. Extract executor + SettleGate + GuardStep; reimplement
   `AppSession.wait_for` as a pipeline of existing operations. Existing
   tests unchanged; receipts gain per-step traces.
2. Add `FromPreviousMatch` ROI and fallback chains inside
   `Recognition.resolve` (target routing gains an ordered engine list; the
   Target/Detection types do not change).
3. Cheap-first polling and signature-keyed snapshot cache inside the
   executor; `poll_s` semantics preserved at the API boundary.
4. StateStep fingerprint + ConfirmStep; enable confirm=2 only for steps
   guarding consequential taps, validated on corpus.
5. Optional future `DetectTarget`/ONNX engine: slots behind `Recognition`
   with zero pipeline changes (per PR #174 Phase 3 gate).

Each step lands behind existing seams with the current test suite as the
acceptance gate, plus the labelled-state corpus from PR #174 Phase 0 for
steps 3-4.

## 6. Risks and anti-goals

- Over-generalization: the step vocabulary stays at the seven stages above.
  If a step needs an if-statement about flights, it belongs in the app
  parser, not the pipeline.
- Hidden latency: Maa round-trips remain the floor for OCR steps; the
  pipeline makes them rare (cheap-first, ROI crop-before-encode, caching),
  it does not make the engine faster. Per-step latency stamps are mandatory.
- A step spec language that grows conditionals, loops or variables becomes
  the rejected full-DAG design by accretion; spec changes should be
  reviewed against this document's section 3.1.
- Synchronous blocking means one misbehaving step blocks the seat loop;
  bounded by per-step `timeout_s` and total pipeline deadline, both required
  fields (no unbounded waits).

## 7. Open questions

- Should `FromPreviousMatch` ROI expand by a margin (pixels or fraction),
  and should margin be per-step data? (Proposal: fraction, default 0.25.)
- Does `StateStep` fingerprint belong in `ScreenSnapshot` (session layer) or
  as a pure function in `vision/`? (Proposal: pure function in `vision/`,
  snapshot exposes it cached.)
- ConfirmStep default for existing `wait_for` callers: keep 1 to preserve
  behaviour, opt-in 2 per step? (Proposal: yes.)

## 8. References

- farm: `src/farm/vision/recognition.py`, `src/farm/vision/settle.py`,
  `src/farm/vision/maa_adapter.py`, `src/farm/capture/settle.py`,
  `src/farm/apps/session.py`, `src/farm/runner/loop.py`,
  `services/maa_service/maa_engine.py`.
- agent-android: https://github.com/minpeter/agent-android -
  `crates/agent-android-vision/src/dag.rs` (VisionDag, RoiInheritance,
  RecognitionSpec), `diff.rs` (frame_diff_ratio, canonical keys),
  `widgets.rs` (spinner motion), `fusion.rs` (fuse_text_and_icons).
- Companion proposal: PR #174 `docs/agent-android-borrowing-proposal.md`.
