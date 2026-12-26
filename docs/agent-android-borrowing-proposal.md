# Proposal: borrow proven patterns from agent-android for farm vision speed and reliability

Status: proposal, not yet implemented.
Date: 2026-12-26
Reference implementation: https://github.com/minpeter/agent-android (v0.11.0, commit
`1071e8c` at time of writing), specifically its `crates/agent-android-vision` crate.

## 1. Why agent-android, and what its licence means for us

agent-android is a pure-Rust CLI/MCP server that observes and controls a real
Android phone. Its perception half is hybrid: an on-device accessibility (AX)
tree fused with local ONNX vision (AetherUI detector, PP-OCRv5, DINOv2 icon
classification) plus pure-Rust template/feature matchers. The AX/ADB half is
irrelevant to farm: our seats are HDMI-capture + ESP32 HID, no ADB, no root.
The vision crate, however, is pure frame-in / elements-out code, and that is
the shape farm already uses.

Licence boundary (important):

- agent-android code is AGPL-3.0-only. Copying its Rust code into farm would
  oblige us to open-source the combined work or buy a commercial licence.
- The models it downloads are permissive: AetherUI ONNX (Apache-2.0),
  PP-OCRv5 ONNX (Apache-2.0), DINOv2-small (Apache-2.0), OmniParser
  `icon_detect_v3` re-export (MIT).
- MaaFramework (already isolated in `services/maa_service/`, LGPL) stays as is.

Therefore this proposal borrows **patterns and permissive models**, reimplemented
in farm's Python stack behind farm's existing seams (`Recognition`, `Engine`,
`Detection`). It does not vendor agent-android code.

Reference paths in agent-android (all under `crates/agent-android-vision/src/`
unless noted):

| Farm need | agent-android source | Borrow |
|---|---|---|
| Skip OCR on unchanged screens | `diff.rs` `frame_diff_ratio` | Pattern |
| Cheap-first staged recognition, ROI inheritance | `dag.rs` (VisionDag) | Pattern |
| Template match in ROI, batched, OCR cache | `matcher.rs` | Pattern |
| Scale/rotation-tolerant feature match | `feature_match.rs` (FAST-9 + BRIEF + RANSAC) | Pattern (Maa SIFT already covers) |
| Spinner / loading detection | `widgets.rs` `detect_spinner_motion` | Pattern |
| Widget states (switch, checkbox, disabled, badge, keyboard) | `widgets.rs` `detect_widget_states`, `detect_soft_keyboard` | Pattern |
| Text+icon fusion rules (chrome drop, row relaxation, wrapped-line merge) | `fusion.rs` `fuse_text_and_icons` | Pattern |
| Screen-state fingerprint / stability tiers | `diff.rs` `canonical_element_key`, `structural_skeleton_key` | Pattern |
| Coverage verdict (Unknown vs Empty) | `quality.rs` (adapted from AX coverage) | Concept |
| Element detector boxes | `onnx_vision.rs` (AetherUI v6 ONNX manifests) | Model (Apache-2.0) |
| OCR detection+recognition, batched crops | `onnx_ocr.rs` (PP-OCRv5 DBNet+CRNN) | Model (already via Maa) |
| Numbered-box diagnostic overlay | `som.rs` | Pattern |
| Banner / blank / call guards | `guards.rs` | Pattern (subset) |
| Coordinate spaces (pixel/dp/normalized/VLM-1000/HID) | `coordinates.rs` | Pattern (farm already has FrameView mapping) |

Explicitly not borrowed: the AX helper DEX (`android/helper/.../AgentHelper.java`),
ADB/scrcpy transport, the Rust core/MCP layers, OmniParser's Florence-2 caption
stage, DINOv2 icon classification (adopt only if corpus shows icon naming is a
real failure class).

## 2. Diagnosis of farm today (evidence at HEAD `ba1e3ff`)

### 2.1 Speed

1. `AppSession.wait_for()` polls `snapshot()` (default `poll_s=0.5`), and every
   snapshot is a full Maa OCR round-trip: UVC `refresh()` (drains buffered
   frames, decodes 1080p JPEG) -> JPEG re-encode -> base64 -> stdio ->
   decode -> CPU PP-OCR. `session.py` itself notes: "OCR snapshots are slow;
   cap both the poll count and wall time so a missing anchor times out near
   timeout_s instead of N*OCR_time." Polling the most expensive recognizer as
   the wait primitive is the dominant latency.
2. `services/maa_service` adapter encodes the full frame
   (`maa_adapter.py`, `cv2.imencode(".jpg", frame.bgr)`) even when the target
   carries a `region`; the ROI is only passed as a Maa `roi` parameter. Encode,
   transfer, decode and OCR all pay full-frame cost.
3. `vision/find.py._load_template()` reads the template PNG from disk on every
   call; no cache. Matching is single-scale grayscale NCC.
4. Settle logic exists three times (`vision/settle.py` 160x90 signatures,
   `capture/settle.py` `MeanDiffSettleChecker` + `wait_until_settled`,
   `session.py` wait loop). Each settle poll re-grabs and fully decodes a frame
   to build a thumbnail; `stable_for=3` pairs means a minimum of 4 frames
   (~0.8 s at `poll_s=0.2`) even for an instantly settled screen.
5. No frame-change gating: a snapshot whose relevant ROI is pixel-identical to
   the previous snapshot still pays a full OCR round-trip (clock/status-bar
   ticks aside).

### 2.2 Reliability of screen-state detection

1. `wait_for()` returns on the first single-frame hit. There is no cross-frame
   confirmation, so one OCR flicker or template false positive becomes an action.
2. Settled-ness is mean absolute difference over the whole squashed 160x90
   signature, status bar included. A small spinner is diluted in the mean and
   can pass as settled while loading; a ticking clock can block settling.
3. `Recognition.resolve()` hard-routes `TemplateTarget` to the local OpenCV
   engine only. A brittle NCC miss (HDMI scaler/resolution variance between
   seats) has no escalation to Maa feature matching, although `FeatureTarget`
   already exists in farm's target types.
4. Parsers infer "cell empty / no flight" from absence of detections. Absence
   of evidence (OCR missed it) is indistinguishable from evidence of absence.
   There is no coverage/Unknown verdict on snapshots.
5. Toggle/filter verification is text-based in places. `docs/NEXT_WORK_PLAN.md`
   already records that the Tutu direct chip needs pixel-state verification,
   not OCR text alone.

### 2.3 Baseline health

- CI at `ba1e3ff`: 1,223 passed, 1 failed - flaky
  `tests/travel/test_store.py::test_concurrent_writers_serialize_with_wal`
  (sqlite database locked). Previous commit was green. Fix before building on
  this baseline (`ruff`, strict `mypy`, `lint-imports`, `pytest`).

## 3. Proposed work, phased

### Phase 0 - Baseline and measurement (no behaviour change)

- Fix the flaky store test; restore green CI.
- Add per-segment latency stamps alongside `Detection.latency_ms`: capture
  fetch, settle polls, JPEG encode, Maa round-trip, OCR inference. Emit into
  receipts for one seat. (Pattern: agent-android `bench`/`latency` reporting.)
- Extend `corpus/seed-v*` with labelled HDMI frames per screen state (home,
  calendar, results, loading/spinner, dialog, keyboard visible) and score
  state classification with the existing `vision/eval.py` harness. This corpus
  is the acceptance test for Phases 1-3.

Acceptance: green CI; one seat's receipts show where snapshot time actually goes.

### Phase 1 - Speed quick wins (patterns from `dag.rs`, `diff.rs`, `matcher.rs`)

1. Template cache in `vision/find.py` (keyed by path + mtime; warm in
   `OpenCVTemplateEngine.__init__`).
2. Maa adapter: crop the target ROI (with small margin) before JPEG encode;
   offset returned boxes by the crop origin (`maa_engine` already supports
   `roi_offset`). Full frame only for full-frame targets.
3. Cheap-first `wait_for`: poll in order (a) frame signature changed in the
   anchor ROI, (b) settled, (c) local template anchor hit - all millisecond
   operations. Escalate to a Maa OCR snapshot only when settled-and-changed
   and the cheap anchor missed. Preserve current semantics and timeouts.
4. Collapse the three settle implementations into one checker operating on
   signatures of already-fetched frames: ignore the status-bar band (cf.
   `diff.rs` `ignore_top_ratio`), add a localized-churn veto (small region
   changing fast = spinner/loading, never settled; cf. `widgets.rs`
   `detect_spinner_motion`), default `stable_reads=2`.
5. Snapshot reuse: cache the last `ScreenSnapshot` keyed by ROI-weighted
   signature hash; `wait_for` reuses cached detections when the anchor ROI is
   unchanged.

Acceptance: corpus eval shows no accuracy regression; p50 wait_for latency and
OCR round-trips per wait drop measurably on the instrumented seat.

### Phase 2 - Reliability (patterns from `widgets.rs`, `fusion.rs`, `diff.rs`, `quality.rs`)

1. `ScreenSnapshot.state_key()`: sorted normalized detection texts/labels with
   transient regions (clock/battery band) excluded - cf. `diff.rs`
   `canonical_element_key` / `structural_skeleton_key`.
2. Risk-tiered confirmation: read-only waits accept 1 hit; taps on
   consequential controls require the same anchor + fingerprint on 2
   consecutive settled snapshots before acting.
3. Widget-state detectors in `vision/pixels.py` (already the semantics-free
   measurement home) over `Detection` boxes: switch/checkbox/radio state,
   disabled-by-contrast (WCAG ratio), unread badge, soft-keyboard-visible
   bottom band gating text entry. Cf. `widgets.rs`.
4. Recognition fallback chain inside `Recognition.resolve`: TemplateTarget miss
   -> Maa FeatureTarget in the same ROI -> clean miss, keeping per-engine
   latency stamps. (Cf. `dag.rs` `on_error` edges.)
5. Coverage verdict on snapshots: fraction of frame area explained by
   detections; parsers receive explicit Unknown vs Empty instead of inferring
   from absence. Validate against calendar no-flight classification on corpus
   before trusting it (cf. `quality.rs` blind-area concept, adapted).

Acceptance: corpus false-state rate (wrong screen declared) drops; no regression
in Tutu/Pegasus/Wizz Air app tests.

### Phase 3 - Detector fusion (models only; patterns from `onnx_vision.rs`, `fusion.rs`, `som.rs`)

1. Add `DetectTarget` and an ONNX engine adapter (new adapter module per
   farm layering; `onnxruntime` dependency) running AetherUI v6-fast ONNX
   (Apache-2.0, pinned revision + SHA-256 like agent-android's model manifest).
   Benchmark on corpus frames vs current template+OCR paths before adopting.
2. Port `fuse_text_and_icons` as pure Python over `Detection` lists:
   status-bar chrome/glyph-noise drop, horizontal-row confidence relaxation
   for icons, wrapped OCR line merging, counter badges kept separate from
   icons. Both current engines already return `Detection`, so fusion sits at
   the existing seam; no flow changes required.
3. Numbered-box (Set-of-Mark) overlay on evidence frames in the existing
   console overlay (cf. `som.rs`) to speed up false-state review.
4. Keep Maa for OCR/feature/colour (LGPL isolation already works; GPU path
   hangs on this host per `maa_engine.py`). Do not migrate engines wholesale:
   Maa + OpenCV already cover what agent-android's Rust reimplementations do.

Acceptance: detector adopted per-screen only where corpus shows it beats the
incumbent on accuracy at acceptable latency; otherwise Phase 3 stops at the
benchmark report.

## 4. Mapping summary

| Phase | Farm files touched | agent-android reference | New deps |
|---|---|---|---|
| 0 | `tests/travel/test_store.py`, receipts, `corpus/`, `vision/eval.py` | `bench.rs` (core) | none |
| 1 | `vision/find.py`, `vision/maa_adapter.py`, `apps/session.py`, settle modules | `dag.rs`, `diff.rs`, `matcher.rs` | none |
| 2 | `apps/session.py`, `vision/pixels.py`, `vision/recognition.py` | `widgets.rs`, `fusion.rs`, `diff.rs`, `quality.rs` | none |
| 3 | new adapter, `vision/recognition.py`, console overlay | `onnx_vision.rs`, `fusion.rs`, `som.rs` | `onnxruntime` |

## 5. Risks and ordering rationale

- Phase 1 attacks the fleet bottleneck first: at 50 seats, per-seat CPU OCR
  round-trips per poll dominate. Cheap-first polling plus ROI-before-encode is
  likely worth more than any new model.
- Phase 3 is deliberately last and gated on corpus evidence. A detector that
  cannot beat enrolled templates + Maa OCR on our own HDMI frames earns nothing.
- HDMI-specific calibration remains farm's own problem: agent-android assumes
  screenshot pixels equal display pixels. Templates must be enrolled through
  the HDMI capture chain per seat geometry (already handled by calibration/
  FrameView), and feature matching is the tolerance layer when scalers differ.
- All new recognizers must keep the fail-closed contract: clean miss (`[]` /
  None) below threshold, never a guess. This matches both farm's existing rule
  and agent-android's outcome contract (`done` / `not_sent` / `unknown`).

## 6. References

- farm: `src/farm/vision/recognition.py`, `src/farm/vision/find.py`,
  `src/farm/vision/maa_adapter.py`, `src/farm/vision/settle.py`,
  `src/farm/capture/settle.py`, `src/farm/apps/session.py`,
  `src/farm/adapters/uvc_cv2.py`, `services/maa_service/maa_engine.py`,
  `docs/NEXT_WORK_PLAN.md`, `docs/ARCHITECTURE.md`.
- agent-android: https://github.com/minpeter/agent-android -
  `crates/agent-android-vision/src/{dag,diff,matcher,feature_match,widgets,
  fusion,quality,guards,som,coordinates,onnx_vision,onnx_ocr}.rs`,
  `crates/agent-android-vision/THIRD_PARTY_NOTICES` (model licences).
- Models: https://huggingface.co/minpeter/aether (AetherUI ONNX, Apache-2.0);
  PP-OCRv5/v6 via the existing Maa bundle.
