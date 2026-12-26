# Updated vision improvement proposals (supersedes earlier drafts)

Status: proposal, consolidated 2026-12-26. Nothing implemented yet.
Supersedes: `docs/agent-android-borrowing-proposal.md` (PR #174) and
`docs/vision-pipeline-design.md` (PR #175), which remain as background -
where this document and those disagree, this document wins.
Evidence base: measured review `farm_vision_review.md` (26 Dec 2026, Maa
6.0.0 on a 1-core sandbox, fixtures + scratch copy; no live phone/HDMI, no
`ru` recognizer test), cross-checked against farm code at `ba1e3ff`.
Repository: https://github.com/myagentsmith95-oss/farm

## 1. What changed versus the earlier drafts

The measured review corrected three assumptions in PR #174/#175:

1. Image transfer and cropping-to-phone-area before OCR are not worth
   anything (~8 ms transfer; phone-area OCR measured equal to full-frame).
   The dominant cost is OCR passes: full-frame PP-OCRv6 small took
   5.4-7.6 s/frame on 1 core, a top-150px ROI 0.6-1.0 s. "Fewer passes,
   cheaper passes" replaces "faster plumbing" as the speed strategy.
   ROI still wins when the ROI is small - via the existing
   `region=`/`display_region=` snapshot parameters, already available.
2. Detector models (AetherUI, YOLO11) are deferred, not a Phase 3 plan.
   They output boxes without text; farm's parsers need text. Aether's
   figures are self-reported and its format does not fit Maa's
   `NeuralNetworkDetect`; YOLO11 would need fine-tuning on labelled HDMI
   frames plus an AGPL/commercial licence decision. Revisit only if a
   measured icon/switch miss class appears that templates cannot cover.
3. Two data-correctness bugs (Q1, Q2 below) outrank all architecture work.
   The pipeline executor from PR #175 becomes optional hygiene after the
   point fixes, and several of its mechanisms (guard-snapshot reuse,
   area-cropped settle, localized-churn detection) land first as small
   fixes inside the current structure.

Baseline note: the review reports all 1,224 tests passing on `ba1e3ff`;
remote CI at `ba1e3ff` was red only on the flaky
`test_concurrent_writers_serialize_with_wal`. Confirm suite status locally
before starting.

## 2. Priority plan

### P0 - data correctness (immediate, tested by review)

Q1. Accept Cyrillic `Р` as a ruble sign in Tutu price parsing.
`apps/tutu_results.py` `_PRICE_RE` accepts only Latin `P`/`₽`; substituting
Cyrillic `Р` dropped a fixture from 2 offers to 0. `re.IGNORECASE` does not
bridge Latin P to Cyrillic Р. Fix both regexes (`Рр` added to the character
class, keep `₽`) and add a regression test feeding a Cyrillic-`Р` price to
each parser. Effort: ~2 lines + tests.

Q2. Do not store `no_flight` from a price-less calendar month.
`source_calendar_verify` persists `NO_FLIGHT` days from the month scan
without searching them; with December prices painted out of the ESB->TLL
fixture, 1 of 4 flight dates became `no_flight` (settle diff was 0.06 vs
threshold 2.0, so settle cannot protect this). Guard at
`classify_calendar_days` (pegasus_flow): if no day in the month assesses as
FLIGHT, downgrade NO_FLIGHT to AMBIGUOUS so days are searched individually.
Measured: unchanged with prices present (27 no-flight, 4 flight); all 31
ambiguous with prices removed. Known limit: a partly-loaded month is not
caught - that needs two matching readings over time (see P3 confirm
mechanism). Cost: truly flight-less months get searched day by day.

### P1 - settle correctness (small, then live calibration)

Q3. Crop settle signatures to the phone area.
`vision/settle.py` `frame_signature` compares the whole 1920x1080 frame;
the phone occupies about a quarter, diluting real changes ~4x (fixture:
400px blanked cards 1.50 whole-frame vs 5.87 phone-area; direct-filter
switch 0.68 vs 2.81; spinner dot 0.44 vs 1.71, all vs threshold 2.0).
Crop to `view.area` (already on `FrameView`, fail-closed when absent) after
grayscale, keep `SIGNATURE_SIZE` (changing it breaks an existing test).
Then: spinner-sized changes still pass under 2.0 - evaluate the review's
per-tile maximum (`max_tile_difference`, resize abs-delta to 6x10, take
max; fixture: spinner 26.6, identical re-encoded frame 0.0) as an
additional gate with its own threshold.
Required before trusting either: recalibrate thresholds (current 2.0/0.6/
0.3 become more sensitive after cropping) on live HDMI frames, where sensor
noise and blinking cursors exist. Fixture-tested; live-unverified.

### P2 - fewer and cheaper OCR passes

S1. Reuse the just-taken snapshot as the tap guard.
`_clear_field`/`_fill_place` (pegasus_flow) snapshot, then `tap_display`
snapshots again as its guard with nothing in between. Pass the existing
snapshot via the already-supported `guard_snapshot=` parameter
(`session.py` `tap_display`): removes 4 of >=22 OCR passes per route
change. Do NOT drop the later `press_key`/`type_text` guards - the screen
has changed by then and forbidden-screen protection would weaken.

S5. Check cores vs threads before anything else perf-related.
Maa hard-codes 4 OCR threads; on 1 core, 4 threads ran 2.4-3x slower than
1 in the review's ONNX Runtime test. Run `nproc` on each host; if fewer
than 4 free cores per OCR process, run fewer concurrent OCR processes
(fleet concurrency is a deployment knob, no code change).

S2/S3. Benchmark tiny OCR models on the real host (gate, not a change yet).
Measured on 1 core: small+small 5.2-7.0 s, small+tiny 2.3-3.0 s,
tiny+tiny 1.7-2.0 s per frame; small detector -> tiny detector saved
0.5-1.0 s/frame. English v4 was worst (9.5-13.5 s) - avoid.
- S3 (Pegasus, Latin UI): add `model/ocr/tiny/` (det/rec/keys from
  MaaCommonAssets ppocr_v6/tiny, SHA-256 in the review) to
  `bundle_manifest.json`, select `"tiny"` for Pegasus in
  `tools/source_calendar_verify.py`/`tools/quote_live.py` where
  `ocr_model="ru"` is currently set. Fixture accuracy matched small on
  one calendar + one results screen; Wizz untested.
- S2 (Tutu, Cyrillic): swapping only the detector in `model/ocr/ru/` to
  the v6 tiny det.onnx keeps the Cyrillic recognizer; review could not
  test `ru`. Tiny detector may miss/split small text.
Gate for both: run the review's appendix benchmark script on the host
(detection counts + seconds per model), then run each parser on each
model's output and compare offers/calendar dates against the incumbent.
Speed without parser-output equality does not adopt. Tiny has no
Cyrillic - never for Tutu text.

### P3 - Tutu paging completeness (one PR, live-validated)

Q4. Paginate even when the `Прямой` chip is missed.
`_top_direct_chip` needs exact OCR match; on miss the flow assumes
"unavailable" and reads only page 1. Direct offers are also filtered
locally, so collecting pages in both cases is safe; cost is extra OCR on
chip-less routes.
Q5. Record why paging stopped. `_collect_result_pages` can exit without
`truncated=True` (header mismatch = incomplete, must be marked truncated;
no movement = real end-of-list OR lost swipe, indistinguishable today).
Return `stop_reason` (`no_movement|header_mismatch|no_new_offers|
page_limit`) into coverage notes.
S4. Longer paging step: swipe 0.21 of screen height (~230 frame px) vs
fixture card spacing 270-440 px. Try 0.30 (e.g. 0.68 -> 0.38) and require
>=1 repeated offer between consecutive pages; none repeated -> scroll
back slightly or mark possibly-incomplete. Swipe distance != content
movement - verify on the phone. Also: if the end-of-list retry swipe
leaves the frame unchanged, reuse the previous snapshot for its guard
(same trick as S1).

### P4 - architecture (only after P0-P3 measurements)

Re-evaluate PR #175's synchronous pipeline executor with real numbers:
if pass-count reductions (S1, ROI waits, cheap-first via local template
anchors before OCR snapshots) leave wait latency dominated by remaining
OCR passes, the executor's SettleGate/ConfirmStep/cheap-first escalation
is the next lever; Q2's partly-loaded-month limit is the concrete first
consumer of ConfirmStep (two matching readings). Detector adoption
(Aether/YOLO11) stays behind the benchmark gate in section 1.2. The
flaky sqlite concurrency test should be fixed in this phase or earlier.

## 3. Acceptance per step

- P0: new regression tests pass; full suite green; fixture outcomes
  unchanged where prices present.
- P1: existing settle tests pass with cropped signatures; thresholds
  re-derived from live frames documented in the PR (before/after diffs for
  spinner, filter-switch, card-blank cases).
- P2: S1 - pass count per route change drops (receipts); S2/S3 adopted
  only on host benchmark + parser-output equality, recorded in PR.
- P3: `stop_reason` present in coverage notes; paging tested live, offer
  sets vs previous runs compared.

## 4. Explicit non-goals / won't-help list (measured)

- Cropping black bars before OCR for speed (no gain; Q3 cropping is for
  settle sensitivity only).
- Passing `expected` text to Maa for speed (filters after recognition).
- Optimising image transfer (~8 ms).
- Detector swap (Aether/YOLO11) as a near-term speed or quality lever.
- English PP-OCRv4 recognizer (measured slowest).

## 5. References

- Review: `farm_vision_review.md`, 26 Dec 2026 (tested/from-code/suggestion
  labelling; appendix benchmark script to run on host).
- farm code: `src/farm/apps/tutu_results.py:86`, `tutu_calendar.py:43`,
  `pegasus_flow.py` (`classify_calendar_days`, `_clear_field`,
  `_fill_place`), `tools/source_calendar_verify.py:205`,
  `src/farm/vision/settle.py` (`frame_signature`), `src/farm/vision/
  frames.py` (`FrameView.area`), `src/farm/apps/session.py`
  (`tap_display(guard_snapshot=)`), `src/farm/apps/tutu.py`
  (`_top_direct_chip`, `_collect_result_pages`),
  `services/maa_service/bundle_manifest.json` (`model/ocr/ru/det.onnx`).
- Earlier drafts: PR #174 (agent-android borrowing), PR #175 (pipeline
  design); agent-android https://github.com/minpeter/agent-android
  `crates/agent-android-vision/src/{dag,diff,widgets,fusion}.rs`.
