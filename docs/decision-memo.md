# Android Device Farm: Final Decision Summary & Implementation Plan

**Document:** DOC ADF-DEC-V1.92
**Supersedes:** ADF-DEC-V1.91 (V1.0 is the Z.ai Engineering PDF snapshot, November 2026)
**Revision date:** December 4, 2026
**Status:** living baseline. Every change is a git commit with a reason.

---

## Change log

Status tags used throughout: **[settled]** means decided and reflected in the repository; **[proposed]** means a design change pending working code; **[open]** means an unresolved item with an owner and a date still to be set.

| # | Change from V1.0 | Where | Status |
|---|---|---|---|
| C1 | Interfaces: five seams (InputBackend, CaptureSource, LeaseManager, DeviceEvent, Matcher/OcrEngine), not four. Matcher/OcrEngine is one seam holding two interfaces, so there were six interface types (now seven, see C14). | D4, ch. 4, Week 1 | settled |
| C2 | Contracts hold models and interfaces only (stdlib and pydantic). Fakes and the sim device move to `farm.testing`, outside the production import graph. | D4, ch. 4, ch. 8 | settled |
| C3 | Lease authority moves from the registry to the runner's supervisor. Core 2 becomes "Registry"; core 3 becomes "Runner, orchestration and lease authority". Five cores, same count; the same code changes package, so the custom share is unchanged. | ch. 4, Table 4 | settled |
| C4 | The single writer of the event stream is the supervisor. | ch. 6 | settled |
| C5 | MaaFramework ships as its own distribution (`services/maa_service`, separate venv), so the LGPL boundary is enforced by packaging, not only by process separation. | ch. 5 | proposed (W5; directory reserved with .gitkeep) |
| C6 | Dependency direction is enforced by import-linter; every third-party library is imported by exactly one adapter module. | ch. 4A | settled |
| C7 | The ESP32 wire protocol and the farm-to-Maa message surface are specified in `protocol/` with golden test vectors. | ch. 4A | proposed (serial due W2, Maa spec due W5; directory reserved with .gitkeep) |
| C8 | Two seat classes: standard (ESP32 HID + UVC capture, most phones) and ADB-only (ADB control + screencap, a minority). Phones without video out are valid seats. | ch. 2 | proposed |
| C9 | `CaptureSource` gains a second implementation, ADB screencap, with a latency caveat against the 300 to 500 ms budget (unmeasured). | ch. 4, ch. 9 | proposed |
| C10 | Coordinates are normalized at the contract level; each backend owns its conversion to device units. | ch. 2, ch. 4 | settled in contracts (Action, Region, Match); backend conversion pending W2 and W3 |
| C11 | Risk register renumbered R1 to R7 (V1.0 began at R2 with no R1). Three rows and an owner column added. | ch. 9 | settled |
| C12 | Reconciled the 57% coverage and 55% allocation figures, and stated the implied 10% commodity slice as two features. | ch. 3, ch. 4 | settled (wording); see O1 |
| C13 | Scope of the "roughly a third" custom share stated: host software only, firmware tracked separately. | ch. 4 | proposed |
| C14 | `SettleChecker` is its own interface, separate from `Matcher`, because imagehash backs it in both the Maa and the OpenCV case and it runs before every action, so it must stay in-process. Seven interface types in five seams. | ch. 4.1 | settled |
| C15 | Lease semantics fixed: one holder per device; `acquire` on a held device raises even for the same holder; fencing token increases per grant and is unchanged by `renew`; valid while now < expiry; stale `release` or `renew` never affects a newer holder. The InputRouter checks leases; backends never see them. | ch. 4.1 | settled |
| C16 | The `DeviceEvent` seam is carried by a `DeviceEventSource` interface (blocking `events()`, `close()`), with USB vendor and product ids validated as four lowercase hex digits. Distinct from the `Event` log model. | ch. 4.1 | settled |
| C17 | Every seam has a reusable contract suite run against its fake and, later, against the real adapter, so a fake cannot drift from reality unnoticed. | ch. 4.1 | settled |
| C18 | Contract models in code: `DeviceProfile` (device id, ordered non-empty duplicate-free input modes), `Frame` (monotonic capture timestamp, source kind, encoded payload as bytes, to be revisited after the W3 measurements) and `Action` (Tap, Swipe, Key, Text in normalized coordinates, no device id). | ch. 2, ch. 4 | settled |
| C19 | Seat contract models in `contracts/seats.py`: roles (hid_board, capture_card, phone), by-id/by-path `DeviceMatch`, `SeatSpec`, `SeatTable` enrollment with uniqueness rules, and `SeatState`/`SeatChange`. C8 stays proposed until registry resolution and C9 land. | ch. 2.1, ch. 4.2, Table 5 #2 | settled (models); resolution pending |
| C20 | Registry slice: `ProfileStore` (enrollment, duplicate-id rejection) and `SeatRegistry`, which resolves `DeviceEvent` streams against a `SeatTable` into `SeatState`/`SeatChange` transitions using per-role device claims. Virtual attach/detach runs on a fake udev feed in CI. | ch. 4.2, ch. 8, Table 5 #2 | settled |
| C21 | Day-5 dual-client test: the same labelled frame corpus drives `FakeInputBackend` and a stub of Maa's custom-controller callbacks, asserting equivalent actions. The stub imports no `maafw` (C5). Corpus is synthetic pending recorded footage (R9). | D6, ch. 5.1, ch. 8, W1 | settled (shape); corpus provisional |
| C22 | Four CI gates now run: ruff, mypy, lint-imports and pytest. A zero-byte tracked-file test replaces the empty scaffold placeholders with `.gitkeep` markers, and C5/C7 are re-tagged `proposed` because their files belong to W2/W5. | ch. 4.3, ch. 8, PDF recs 3-5 | settled |
| C23 | Sim core (`farm.testing.SimDevice`): a virtual seat emits udev-shaped `DeviceEvent`s with monotonic timestamps through a real `DeviceEventSource`; the production `SeatRegistry` drives virtual attach/detach in CI. This closes the W1 exit demo. | ch. 8 (days 6-7), W1 | settled |
| C24 | Renamed `DeviceRole.HID_CONTROLLER` to `HID_BOARD` (`"hid_board"`). Roles name physical hardware; "controller" collided with MaaFramework's custom-controller callback API. No serialized data exists yet, so the value change needs no migration. | ch. 4.1, Table 4 | settled |
| C25 | M1 (review v3): one `DeviceEvent` whose identifiers match several roles of the same seat is recorded as an ambiguous claim that contests those roles instead of filling them. A single physical device can no longer make a seat READY; the same event may still fill one role in each of several seats. | ch. 2.1, Table 5 #2 | settled |
| C26 | N2 (review v2): `SeatState.ready_modes` records which input modes are usable now, derived from `present ∩ role-requirements`. `SeatStatus` remains an inventory-completeness signal, not a schedulability gate: a dual-mode seat with only the phone attached is usable via ADB while its status is PARTIAL. | ch. 2.1, ch. 4.2 | settled |
| C27 | R1 (review v4): a DETACH releases every claim for the same device across all roles and both claim dictionaries, using identifier agreement where both reports supply a field. An asymmetric detach — fewer matched roles or an omitted optional identifier — can no longer wedge a seat in CONFLICT; a genuinely different claimant is still left alone. | ch. 4.2, Table 5 #2 | settled |
| C28 | R2/R3 (review v4): role requirements are per mode — HID needs both `HID_BOARD` and `CAPTURE_CARD`, ADB needs `PHONE` — and `ready_modes` requires all of them, so a board without a capture card is not schedulable. A CONFLICT removes only the modes whose required roles are conflicted; `SeatState` documents that schedulers must consult `ready_modes`, not `status` alone. The registry test helper now takes `ready_modes` as an explicit literal rather than re-deriving production's formula. | ch. 2.1, ch. 4.2 | settled |
| C29 | N1 (reviews v2 and v4): `DeviceEventSource.events()` must yield a synthetic ATTACHED event for every already-present matching device at iteration start, before live changes (coldplug), so a restarted host discovers its plugged-in seats. The reusable event-source suite pins that ordering, and `SimDevice` gains a `present` mode that drives the production registry to READY without a new physical plug. The real pyudev adapter implements enumeration in W2. | ch. 4.1, ch. 8, C17 | settled (contract + suite); adapter due W2 |
| C30 | CR-6 (review v4, corrected): `EventLog.since()` returns deep copies, so a consumer editing a result cannot change the stored log. `append()` already copied its mapping, and pydantic copied nested values, so no change was needed there. | ch. 6, C17 | settled |
| C31 | CR-2 (review v4, amended): `MODE_ROLES` lives once in `contracts/seats.py` and is shared by enrollment and readiness. Enrollment accepts a seat when at least one declared mode has all its required roles, rather than requiring every mode — a dual-mode seat with no capture card remains a valid ADB seat. A board-only HID seat is rejected. | ch. 2.1, ch. 4.2, C19/C28 | settled |
| C32 | CR-3 (review v4, amended): every physical device gets a stable `by_id` unique to it; serial-less devices such as UVC cards get a synthesized `vendor:product` + USB port path, owned by the udev adapter at the seam. On DETACH, a lone matching claim is released even with omitted optional fields (C27), but when several claims match only an exact field-for-field match is released; otherwise the seat stays CONFLICT until such a detach arrives. | ch. 2.1, ch. 4.1, Table 5 #2 | settled |
| C33 | CR-1 (review v4): `SeatChange` now carries `ready_modes_before` and `ready_modes_after` (default empty), and `apply()` emits a change when the usable mode set changes even if `SeatStatus` does not. A scheduler consuming the change stream can no longer miss a fallback becoming usable or disappearing. The three-field construction stays valid. | ch. 4.2, ch. 6, C26 | settled |
| C34 | CR-9 (review v4): `tests/` and `tests/contracts/` are packages and all five fake suites import their suites as `tests.contracts.<suite>`. The same tests now collect under pytest's default prepend mode and under `--import-mode=importlib`, so the W2 adapter tests can reuse the suites from any directory. An AST guard rejects bare suite imports; `repo_audit.sh` EXPECTED covers the new files. | ch. 4.1, C17 | settled |
| C35 | N3/N4, amended by `docs/ARCHITECTURE.md` §4.4 / D-4 / D-7: `Key.code` is a canonical `KeyCode` StrEnum with exactly five values — `HOME`, `BACK`, `ENTER`, `DEL`, `APP_SWITCH`. HOME/BACK map to consumer usages 0x223/0x224 in composite firmware, ENTER/DEL to keyboard usages 0x28/0x2A; APP_SWITCH has a HID path (usage 0x1a2 → `KEY_APPSELECT` 580 → keycode 187 on common keymaps) that is kernel/keymap-version dependent and not relied on, so the HID backend reports `supports() == False` and scenarios use a touch macro or ADB keycode 187. Power, volume and mute are out of scope (D-4). Uppercase values keep existing `Key(code="HOME")` scenarios working. `InputBackend.perform()` blocks until full injection, and for Swipe until the gesture completes; the Maa stub records the canonical string and notes that real Maa's W6 adapter owns the integer-keycode mapping. | ch. 2.1, ch. 4.1, D6, D-4, D-7 | settled |
| C36 | Task 12: `docs/ARCHITECTURE.md` becomes the hardware source of truth. Corrected in this memo: the ESP32 is a HID digitizer, not a pointer (§12.1); no L1 tap-grid, alignment = active-area crop + `RES` (§12.2); firmware base is `stop-esp32-s3-to-reboot` touch-fw-2, D3 is session ideas only (§12.3); serial is UART0 over the USB-serial bridge with no-reset discipline, not CDC (§12.5); standard-seat ADB fallback is Wi-Fi (§12.6); dual-client proves verb shape only (§12.7); board health is `BOOT`/`PING`, not udev (§12.8). HANDOFF.md was deleted. | ch. 2.2, ch. 4, ch. 7, ch. 10, D3, arch §12 | settled |
| C37 | CR-5 (Task 5): `FakeDeviceEventSource` has a separate preload list; `events()` yields coldplug devices in preload order before any live event, and `close()` seals the feed (buffered events still drain; later `push`/`preload` are ignored). The reusable suite pins ordering, post-close drops, and preload+detach; an anti-vacuity check proved the ordering test fails when preload is aliased to push. The seal is a fake determinism choice, documented as such; real adapters manage their own lifetime. | ch. 4.1, C17, C29 | settled |
| C38 | CR-4 (Task 4): `LeaseManager.is_valid()` now states that it checks the **current grant's** expiry, not the snapshot's own `expires_ns`. `renew()` extends the grant for every same-token snapshot, so a pre-renew lease stays valid until the renewed grant expires. The reusable suite pins this behavior and the docstring. | ch. 4.1, C15 | settled |
| C39 | CR-6 (Task 6): `DeviceProfile.input_modes` and `SeatTable.seats` are tuples, so a frozen model cannot be edited through a mutable list. `SeatRegistry` deep-copies the enrollment table at construction, and `FakeEventLog` deep-copies `data` on append (with `since()` already returning deep copies), so neither can be changed through a caller's nested data. `SeatSpec.devices` stays an unfrozen dict for now; its wrapping cost is revisited with retention at W9 (N8). | ch. 4.1, ch. 6, C18/C19 | settled |
| C40 | Task 9: `mypy` strict mode is on and clean; dev dependencies have upper bounds, `actions/checkout` and `actions/setup-python` are SHA-pinned, and CI runs a Python 3.11 + 3.12 matrix with a 15-minute timeout. | ch. 4.3, ch. 8 | settled |
| C41 | Task 10: README documents purpose, layout, setup, the five gates and the memo links; reviews v1/v3/v4 are committed as markdown summaries (PDFs stay local per `.gitignore`); `HANDOFF.md` is gone; `repo_audit.sh` EXPECTED covers every tracked path including the 14 `.gitkeep` markers, so drift is zero. No LICENSE file is committed by owner decision — the gap is recorded in O9. | ch. 4.3, F6 | settled (LICENSE gap recorded) |
| C42 | CR-8/CR-7b (Task 11): `CaptureSource.latest(max_age_ms)` rejects negative values with `ValueError`; `latest(0)` still accepts a frame stamped at the current clock. `SimDevice.attach()` validates the entire role batch before attaching any, so a rejected batch leaves no queued event and no partial state. | ch. 4.1, ch. 4.2 | settled |
| C43 | `SimDevice.attach()` also rejects a role repeated within one batch, so `attach([HID, HID])` raises before queuing anything. `FakeDeviceEventSource` consumes its preload list on the first `events()` call, so coldplug is never re-delivered; the finite fake may still be iterated again to drain later live events (the incremental `drain()` pattern). The contract and reusable suite document both rules. | ch. 4.1, C29 | settled |
| C44 | CR-10 definition recovered and O17 closed as a recovery item: `SeatRegistry.apply()` constructs two `SeatState` models per seat per event to compare status and modes. Reclassified as a W9 performance item — derive the comparison from claim sets and build `SeatState` only on demand. Deferred deliberately. | ch. 4.2, O17 | settled (definition); work deferred to W9 |
| C45 | Serial protocol v1 is specified in `protocol/serial_v1.md` from the proven touch-fw-2 firmware: UART0 bridge at 115200, LF-framed ASCII lines, lockstep `PING`/`RES`/`TAP`/`SWIPE`, error vocabulary, digitizer coordinate mapping, timing and the no-reset open sequence. `protocol/serial_vectors.json` holds 26 golden cases (boundaries, invalid inputs, boot banner) shared by Python and firmware. | ch. 4A, C7, arch §5–6 | settled (base); hardening designed |
| C46 | First hardware-free adapter slice: `farm.adapters.esp32_serial` provides the encoder/reply decoder, `Esp32SerialBackend` (Tap/Swipe only, normalized→crop-pixel conversion, blocking `perform`, BOOT detection) and `open_esp32_no_reset` with lazy pyserial import. Tests use `farm.testing.FakeEsp32Serial`; no hardware needed. pyserial is now a declared runtime dependency. | ch. 4A, ch. 4.1, C7 | settled (base); no-ADB acceptance pending W2 hardware |
| C47 | Serial hardening B/K/D/E: the per-command deadline includes gesture duration (a long swipe can take up to 10 s host-side); swipe ms is bounded 16..10000 in the host; `handshake()` re-PINGs every 0.5 s for cold boots; `sync_resolution()` updates the adapter's coordinate size; timeouts and `BOOT` drain the port and set `needs_rehandshake`, and `perform()` refuses work until `recover()` re-handshakes and re-sends `RES`. | ch. 4A, C46, arch §5 | settled |
| C48 | Serial hardening C/F/G: inbound bytes are buffered until LF so partial reads cannot split a reply; a bare `ERR` is an error; `Esp32SerialBackend` runs the reusable `InputBackendContract` suite (C17) in addition to the vector tests. The single-caller assumption and the normalized 1.0→crop-size convention are documented. | ch. 4.1, C17, C46 | settled |
| C49 | Final review corrections: if a `BOOT` banner is seen during `handshake()`, the host re-sends `RES` before clearing `needs_rehandshake` — a restart resets the firmware's coordinate space, so skipping this silently misplaces taps. The APP_SWITCH rationale is corrected: HID usage 0x1a2 → `KEY_APPSELECT` 580 → keycode 187 exists but is kernel/keymap-version dependent and not relied on; disposition stays touch macro / ADB 187. `ARCHITECTURE.md` status refreshed to 456 tests / memo V1.25 and the serial adapter marked [built]. | ch. 4A, C35, C47, arch §11 | settled |
| C50 | Host preparation (Stage 0): runtime deps `pyudev`, `opencv-python-headless`, `numpy` and `PyYAML` declared alongside pyserial; `farm.adapters.udev` discovers ESP32 boards by by-id and capture cards by by-path using `VIDIOC_QUERYCAP`, skipping webcams and synthesizing C32 ids; `farm.adapters.uvc_cv2` provides MJPG capture, no-signal detection and active-area cropping behind the CaptureSource seam; `tools/probe_esp32.py` and `tools/probe_capture.py` are host diagnostics. No hardware I/O was performed. | ch. 4A, C7, C32 | settled (software); hardware verification pending |
| C51 | Stage 1 hardware verification and HDMI lock wait. Both ESP32 boards answered PING with READY and **zero** BOOT banners through the no-reset open; board `5C63001367` accepted a TAP, board `5C63002523` reported `usb send failed` (no phone attached). On this host the card shows color bars for ~4 s, then black ~2 s, then a stable crop — so `UvcCaptureSource.refresh()` now retries for up to 20 s (0.5 s interval) before raising `StaleFrame`. Verified live crop `(746, 10, 1202, 1061)` → 457×1052 at `/dev/video0`. | ch. 4A, C50, arch §7 | settled |
| C52 | Topology reliability: `find_active_area()` now uses the fraction of pixels above background+25 per column/row instead of mean luma, so dim screens no longer shift the crop; `stable_area()` majority-votes jittery samples. `tools/diagnose_topology.py` reports every board (PING/READY, BOOT count) and card (NO_SIGNAL / BLACK / ACTIVE with crop and stability) with one exit code. `topology_snapshot()`/`diff_snapshots()` record stable identities so a replug or port move is reported as an added/removed id — readiness for topology changes, though no live pyudev monitor exists yet. | ch. 4A, C50, arch §7/§9 | settled |
| C53 | Hardware runbook and recovery: `docs/HARDWARE_DIAGNOSTICS.md` keeps the diagnostic commands, the dual-HDMI ffplay command and the symptom→cause→fix table from the bring-up (colour bars, black screen, busy V4L node, hung board, by-path churn, ttyACM renumbering). `diagnose_topology.py` gains `--recover`: a deliberate DTR/RTS reset that waits for `BOOT`, re-PINGs and is explicitly an exception to no-reset-on-open. A hung board (`5C63002523`) was recovered this way; a 30 s soak afterwards gave 55/55 READY on both boards. | ch. 4A, ch. 8, C52 | settled |
| C54 | Diagnostic enforcement: a baseline snapshot now fails the run if a previously known board or card disappears (the baseline is not overwritten while missing, so the failure stays visible). Recovery re-sends `RES` when `--resolution W H` is given — required because BOOT resets the firmware's coordinate space. Opt-in `--check-hid` sends one centre TAP per READY board; `DONE` proves the HID gadget reaches a phone, `ERR usb send failed` proves it does not. Verified live: both boards DONE, both cards ACTIVE, RESULT OK; a deliberately stale baseline correctly reported MISSING and RESULT NOT READY. | ch. 4A, C52/C53 | settled |
| C55 | `--check-hid` now performs a 500 ms swipe up followed by a 500 ms swipe down per board instead of a single tap, so the check exercises the digitizer's movement path and can wake a sleeping screen. Live run: both boards `HID attach: DONE`, both cards ACTIVE, `RESULT: OK` — the second seat returned from BLACK after the swipe pair. | ch. 4A, C54 | settled |
| C56 | Screenshot evidence: `tools/capture_evidence.py` captures before / after-swipe-up / after-swipe-down frames from **every** attached capture card, keyed by hardware identity — board folders use the ESP32 serial, card folders use vendor:product + by-path. Timestamped runs under gitignored `var/evidence/`, with `README.txt` and `manifest.json` keeping full identifiers and `--keep N` pruning. The frame writer depends only on the `Frame` contract so a future ADB screencap source reuses it; `diagnose_topology.py --evidence` invokes it. | ch. 4A, ch. 8, C9 | settled (UVC path); ADB reuse designed |
| C57 | Evidence restructured to one folder per **paired device** (board + card), holding `01-current.jpg`, `02-after-swipe-1.jpg`, `03-after-swipe-2.jpg`. Board↔card pairing is explicit (`--map SERIAL=CARD_KEY`, defaults from `hil-rig/devices/rig-*.yaml`) because frame-diff pairing was unreliable: one board's swipe changed a card by 50.15 mean grey, another by 0.00. README and manifest explain why, how and the ADB-reuse idea. Old evidence folders cleared. | ch. 4A, ch. 8, C56 | settled |
| C58 | Evidence capture fixed: `UvcCaptureSource.refresh()` discards `drain - 1` buffered frames before storing the newest one (`--drain`, default 3) because OpenCV `read()` returned pre-swipe frames and made all three screenshots byte-identical. The sequence now uses a three-step swipe pair with explicit waits. Live verification: frame-to-frame mean grey difference 67.3 and 61.1 on the two seats. | ch. 4A, ch. 8, C57 | settled |
| C59 | Screenshot-debugging lessons recorded in `docs/HARDWARE_DIAGNOSTICS.md`: `DONE` is only "report sent", not "phone acted"; a V4L2 capture source is a buffer, not a snapshot; identical hashes prove stale capture; establish a known initial state; frame diff cannot decide pairing; never use `/dev/videoN` as identity; one V4L2 opener per node; compare hashes and mean grey difference, not a glance. | ch. 8, C58 | settled |
| C60 | Correction to C58/C59: viewing the actual frames showed the evidence sequence is **home screen → app drawer → home screen**, not notification-shade open/close. The notification shade needs a top-edge swipe (y≈30→900) and was a separate live test. A large mean-grey diff only proves *something* changed; it does not identify the UI element. Code comments, runbook, memo and saved vocabulary corrected accordingly. | ch. 8, C58/C59 | settled |
| C61 | Milestone tag `w2-pipeline-ready` records the verified state of the test stand: serial v1 adapter, coldplug-safe discovery, full diagnostics and evidence tooling, 495 green tests and a clean audit. `docs/HARDWARE_DIAGNOSTICS.md` documents the rollback commands (`git checkout w2-pipeline-ready`, then `git switch -c ...`). | ch. 4A, ch. 8 | settled |
| C62 | Golden-vector runner added at `tools/run_golden_vectors.py` with 11 hardware-free tests. It opens a board without reset, handshakes with PING, re-declares RES whenever the case's coordinate space differs (needed after `RES 65535 65535`), compares all 26 replies verbatim, and treats an unexpected BOOT as a failed run. Live: **26/26 passed** on both `5C63001367` and `5C63002523`. This closes the protocol-contract leg of O8; the firmware extension and §15 checklist remain. | ch. 4A, §15, O8 | settled |
| C63 | Flashing toolchain ready: `arduino-cli` 1.6.0 (user-local), esp32 core 3.3.12, FQBN `esp32:esp32:esp32s3`; the unmodified firmware compiles clean (392078 B flash / 54832 B SRAM). Added `tools/flash_firmware.py` (12 tests) with `firmware/esp32_seat/hil_touch_updated.ino` as the repo copy of the proven base. It compiles **once**, then uploads and PING-verifies every selected board sequentially, always by by-id port; `--serial` is repeatable and `--all` selects every discovered board. A JSONL log records timestamp, board identity and binary hash per run. No board has been flashed yet. | ch. 4A, O8 | settled |
| C64 | Firmware identity landed: `FW_NAME` is `touch-fw-3`, `PROTO_NAME` is `serial_v1`, and `BOOT <name> reset=<token>` now uses `rtc_get_reset_reason(0)` (`esp32s3/rom/rtc.h`) so a crash, brownout or deliberate recovery can be told apart. New `VERSION` command returns `OK touch-fw-3 serial_v1`, settling the version part of O6. Vectors grew to 27 (`version` added; `boot_banner` updated) with two drift-guard tests tying vector values to the `.ino` defines. **First real flashes:** both seats flashed sequentially with `tools/flash_firmware.py`, each `upload=OK verify=OK`, then **27/27 vectors passed on both**. A deliberate reset on `5C63001367` produced `BOOT touch-fw-3 reset=POWERON`. Binary SHA-256 differs between separate builds because ESP-IDF embeds a build digest — it identifies the exact artifact, not the source version. | ch. 4A, O6/O8 | settled |
| C65 | Composite HID landed: the firmware descriptor now carries keyboard (RID 1) and consumer-control (RID 4) collections alongside the digitizer. `KEY HOME/BACK` uses consumer usages 0x223/0x224, `KEY ENTER/DEL` uses keyboard 0x28/0x2A, and `TEXT <ascii>` types a US-layout string; `KEY APP_SWITCH` correctly returns `ERR unknown key` (D-7). The host encoder and `Esp32SerialBackend` now support Key/Text, with APP_SWITCH excluded from `supports()`. Vectors grew to 33 with six new cases. Both seats flashed in one invocation (compile once → upload twice), **33/33 vectors passed on both**. Caveat: `DONE` proves the HID report was sent, and the *physical* effect of the keys is **not yet confirmed** — after the hardware re-cabling the board↔card pairing changed (board `5C63001367` now drives `/dev/video4`) and the tap coordinates are misaligned, so the §15 physical checks are still pending. | ch. 4A, §15, O8 | settled |
| C66 | Board↔phone↔card pairing re-verified after the rig was re-cabled. A long swipe was injected from one board at a time while both cards were captured: board `5C63001367` changed only `/dev/video4` (61.1 mean grey diff, ~0 on the other card) and board `5C63002523` changed only `/dev/video0` (67.45, ~0 on the other); both changed frames showed the app drawer. This is a causal test, not the rejected practice of guessing pairing from an undirected diff. `capture_evidence.DEFAULT_MAP` and the runbook were updated: `5C63001367 → pci-0000:00:1d.0-usb-0:1.3.1.1:1.0`, `5C63002523 → pci-0000:0a:00.0-usb-0:1:1.0`. Coordinate calibration against a named landmark is still needed before §15 physical checks. | ch. 4A, ch. 8, C65 | settled |
| C67 | Code review v5 recorded at `docs/farm-code-review-v5.md` (head `c2bb39d`, 529 tests green). It found a real TEXT defect cluster: firmware `TEXT %95s` truncates at the first space, host validation misses newline injection, and the only vector is a single word. Also noted VERSION is unused host-side and several small tool issues. Disposition: TEXT fix first (it gates the §15 text check), then tool fixes, then VERSION validation with a staged strict policy. L2 resolved by clarifying that CI runs four code gates and the audit is local; LICENSE stays closed per O9; L8/L9/L10 deferred. | ch. 4A, O8/O9 | settled |
| C68 | Fixed review-v5 F1/F2 (TEXT defect cluster) across all three legs. Firmware now parses the rest of the line with `strncmp(c, "TEXT ", 5)` instead of `%95s`, so spaces are typed; host validates CR/LF, the exact `TEXT_CHARSET` and `TEXT_MAX_CHARS = 91` (5 + 91 = MAX_LINE 96); `encode_command` rejects CR/LF at the protocol boundary for every command. Added pure `TEXT_CHARSET`/`TEXT_MAX_CHARS` to contracts as the single rulebook, four new vectors (`text_hello_world`, `text_punctuation`, `text_bad_char`, `text_too_long`), and drift guards tying vectors and firmware to the contract. Firmware compiles; 542 tests green. | ch. 4A, O8, review-v5 F1/F2 | settled |
| C69 | Applied review-v5 low-severity tool fixes: repo_audit now prefers `.venv/bin/pytest` (L1); `flash_firmware.py` removes both temp dirs in a `finally` (L4); `Esp32SerialBackend._next_line` caps the buffer at 96 chars and flags rehandshake (L5); `run_golden_vectors.py` requires an explicit `--serial`/`--port` instead of a personal-board default (L6); unused `pyudev` dependency dropped (L7). 545 tests green. | ch. 4A, review-v5 L1/L4/L5/L6/L7 | settled |
| C70 | Fixed review-v5 F3: `Esp32SerialBackend.handshake()` now sends `VERSION` after the first READY, parses `OK <fw> <protocol>` via `parse_version_reply`, and records `firmware_version`/`protocol_version`/`version_mismatch`. Default policy is **warn-and-record**; `strict_version=True` fails closed. Staged rollout needs warn until both seats run the same firmware. All adapter fakes answer VERSION; affected command-sequence tests updated. Verified on real hardware: `touch-fw-3 / serial_v1`, no mismatch. 548 tests green. | ch. 4A, O6, review-v5 F3 | settled |
| C71 | Fixed the silent keyboard failure from `docs/KEYBOARD_HID_FINDINGS.md`: the hand-rolled keyboard collection (report ID 1 in the shared digitizer descriptor) enumerated and bound a layout but Android delivered no key events — first as written, then again after adding the standard LED OUTPUT block. The keyboard collection was removed from the custom descriptor and replaced with the proven Arduino `USBHIDKeyboard` class (owns report ID 1); touch (IDs 2-3) and consumer (ID 4) stay custom and `KEY HOME` still works. `KEY ENTER/DEL` use press/release, `TEXT` uses `Keyboard.write()` after `asciiKey` validation so `ERR bad text` semantics hold. Both seats reflashed, 37/37 vectors on both, and `TEXT hello world` visibly typed on both phones. | ch. 4A, §15, O8 | settled |
| C72 | Counted key repeat: `Key` gains optional `count` (1..32, default 1) so single delete is `KEY DEL` and multi delete is one atomic `KEY DEL n`. Encoder omits the count when 1 (existing vectors unchanged); firmware parses `KEY <NAME> [count]` with `sscanf(c + 4, "%15s %d")`, rejects 0 and >32 with `ERR out of range`, and loops the press atomically. Three new vectors (`key_del_x5`, `key_del_zero`, `key_del_too_many`); 40 total. The Maa adapter will map one counted action to N `press_key(67)` calls when W6 lands. | ch. 4A, §15, O8 | settled |
| C73 | Corrected §15/O8 status to match verified reality (review item #1): O8 now records 40/40 vectors and the physically verified items (taps land, HOME, TEXT, counted DEL on both phones); §15 checklist gains a dated verification note. BACK/ENTER report DONE without confirmed visible effect; rotations, recents macro, zero-reset soak, watchdog/STOP remain open. | §15, O8 | settled |
| C74 | Doc drift corrected to 40/40 (ARCH table, runbook + protocol histories, runner docstring, findings §7) and the counted-DEL STOP constraint recorded: repeats are atomic and uninterruptible, `perform()` adds no extra deadline for keys — the STOP design must decide interruptible vs uninterruptible units. | §15, O8 | settled |
| C75 | Review trivia fixed: `encode_command` normalizes every bad KEY count (None, non-numeric, out-of-range) to `ValueError`; flash `_verify` now checks the VERSION banner shape and records firmware identity in the result detail (fails closed on missing/malformed reply); flash log records sketch name + SHA with an ephemeral-build marker instead of a dead temp path. | ch. 4A, review-v5 #4/#7 | settled |
| C76 | Firmware to touch-fw-3.1: the name now distinguishes post-keyboard-fix builds (item #2). Same PR propagates `Keyboard.press/release` results so a failed USB send answers `ERR` instead of `DONE` (#5), calls `releaseAll()` after KEY/TEXT so no modifier sticks (#9), and drops the dead `asciiKey` modifier param (validation-only table). 40 vectors unchanged in count; version/boot vectors follow the new name. | ch. 4A, O8 | settled |
| C77 | Adopted from the external HID analysis: `tests/tools/test_hid_desc_gate.py` pins the custom descriptor report IDs (touch 2,3 + consumer 4; ID 1 forbidden as stock-keyboard property) and fails with a pointer to the checker on any edit; the wire-capture playbook (usbhid-dump + evtest + checker --wire) is now the prescribed next step for silent HID failures in the runbook. Deliberately not adopted: touch rewrite to ID 7, keyboard-first boot protocol. | ch. 8, O8 | settled |
| C78 | Typing rule recorded: first keystrokes after a fresh focus are lost phone-side while the IME connection establishes (observed `"orld"` for `hello world`, 7 of 11 chars). Procedure is focus → settle ~1.5 s or verify cursor → TEXT; already-focused fields need no delay. Vector runner cannot check this — physical-procedure rule in the runbook. | ch. 8, §15 | settled |
| C79 | `wait_until_settled()` in `farm.capture.settle`: poll a capture source until consecutive frames stop changing instead of sleeping blindly, with timeout + `SettleTimeoutError` carrying the last frame. Default `MeanDiffSettleChecker` passes the `SettleContract`; fixed sleeps remain only where no screen check is possible. Typing rule (C78) keeps its 1.5 s because a stable screen does not prove the IME is ready. | ch. 8, vision track | settled |
| C80 | Proven-actuator rule in the runbook: setup steps may only use already-proven actuators, never the feature under test (precedent: `KEY HOME` as a navigation step moved one phone and not the other). `DONE` confirms transmission, not obedience. | ch. 8 | settled |
| C81 | Standing recovery rule: any unclear situation -> nav-Home tap, short warm-up wait for the whole hardware path (HDMI re-lock, pipeline settle), then screenshot to confirm before proceeding. | ch. 8 | settled |
| C82 | Pinned in the runbook: going back means the nav-bar Back tap (380, 990), never `KEY BACK` — same-seat A/B showed the tap popping history while the key answered `DONE` with no effect. AC Back (0x224) vs system back stays an open mapping question; the key is a feature under test, not a navigation tool. | ch. 8, §15 | settled |
| C83 | Action→event path landed: `control/input_router.py` (`ActionObserver`, emits `action.performed` only on success) + `runner/event_log.py` (`InMemoryEventLog`, passes the event-log contract suite). First step of the streaming plan; no callers rewired yet, no new dependencies. | ch. 5, streaming plan ph.1 | settled |
| C84 | Live video console (streaming Phase 1): per-seat frame pump with on-demand start/stop and drop-oldest fan-out, FastAPI browser viewer (grid + focus view + canvas), `--sim` mode; verified with sim and with both real cards (seat 2 streamed live; seat 1 card dark again — flapping hardware, pump reports NO_SIGNAL). No overlay yet; pump is sole driver until W4. | ch. 5, streaming ph.1 | settled |
| C85 | Input overlay (streaming Phase 2): `console/overlay.py` maps action events to draw commands, the seat socket multiplexes JPEG frames with JSON markers, the browser draws fading tap/swipe/key/text markers on a second canvas; `app.py` wires real backends behind `ActionObserver` into one shared log plus a startup HDMI health gate and an opt-in `--demo` loop. Verified live: health gate LIVE/LIVE, real demo taps/swipes produced correct markers next to live frames on both seats; phones parked at Home after. No demo traffic unless `--demo` is passed. | ch. 5, streaming ph.2 | settled |
| C86 | Console landing page is a live grid: both seats stream side by side with markers (shared `watchSeat` viewer, per-seat canvases). | ch. 5 | settled |
| C87 | Console grid polish: landing-page title removed (video-first page), both tiles pinned to equal display height (`72vh`) so different phone crops render level; overlay markers scale with canvases. Source crops still content-dependent (see streaming crop analysis) — display fix only. | ch. 5 | settled |
| C88 | Raw console mode (`--raw`): no limits from the detector — seats serve the whole uncropped 1920x1080 capture (bars/black/phone all visible); detection still runs per frame for the health gate and to attach `Frame.area`; overlay markers are remapped phone-rect -> full-frame server-side so they land correctly. Verified live: both seats LIVE, 1920x1080 frames on both sockets. | ch. 5 | settled |
| C89 | Grid is a flex row: tiles share the row (`flex: 1 1 420px`), canvases scale by width so raw 16:9 tiles sit side by side at equal height; overlay canvas fills its stage so markers stay aligned. | ch. 5 | settled |
| C90 | Glass-floor crop: `find_active_area` detects the backlight floor (`gray > 3`, pillarboxes measure pure 0, darkest glass 4+) instead of brightness coverage, so dark UI no longer amputates; served crop is the glass plus 8px margin, stable across content (both seats 509x1080 on the drawer). OLED true-black fullscreen remains a known blind spot (reads as no panel) — covered by the planned latch. | ch. 5 | settled |
| C91 | Always-on pump: `SeatStream.start()` runs the loop continuously (full fps watched, `--idle-fps` 1.0 unwatched) so the HDMI link stays hot and LIVE/DARK is always fresh; subscribe/unsubscribe only tap the fan-out. Caught in test: sim rig leaked its pump thread (teardown abort) — now closed. | ch. 5 | settled |
| C92 | Wake-on-DARK: `console/wake.py` `WakeOnDark` polls seat status and sends one `Key HOME` through the seat's own observer after 30 s of sustained `NO_SIGNAL` (tunable `--wake-grace`/`--wake-cooldown`, default 300 s cooldown); recovery clears state, failures retry after cooldown. Wired in `build_rig` for serial seats only; the wake lands in the event log like any injection. | ch. 5 | settled |
| C93 | Latch: `UvcCaptureSource` vote-then-freezes the crop (`stable_area` over recent detections, 10-vote sustained shift relatches). A `None` detection with panel floor visible serves the latch (kills the OLED-black false DARK that would misfire wake-on-DARK); true dark still reports DARK. Verified live: both seats steady 510x1080. | ch. 5 | settled |
| C94 | BACK key physically settled on both seats: `KEY BACK` (consumer 0x224) reports DONE but changes nothing (Play splash and drilled-in Connections submenu both unchanged); the on-screen `<-` tap returns correctly, so touch back works and only the HID mapping is ignored by this ROM. Nav-bar Back tap stays the proven actuator. ENTER still open. | ch. 4A, S15 | settled |
| C95 | Vertical-only operation (owner decision Dec 2026): phones never rotate, so rotation/landscape support, per-rotation calibration and the §15 rotation items are dropped. One portrait calibration per phone model stands for the seat's life. | §15, ch. 8 | settled |
| C96 | Per-seat geometry: `RES`/coordinate space belongs to the seat, not the farm. UVC seats sync `RES` to their measured crop, ADB seats use `wm size`; actions/overlay stay normalized 0..1 with per-backend conversion. The global `--resolution` flag is deprecated and dies with the third phone. Calibration rows were already per-seat; a new model just adds one. | ch. 8, C88 | settled |
| C97 | One opener, many readers: V4L2 cards are single-open, so the always-on pump is the only process that opens them. Browser keeps its socket, verification/diagnostics tools move to a new `GET /frame/{seat}` snapshot endpoint (JPEG + geometry + timestamp), vision stays in-process off the pump. Ends the stop-the-server-to-capture freezes. The W4 runner-owned `CaptureHub` reuses the same fan-out. | ch. 5 | settled |
| C98 | Third-phone (ADB) fit, analyzed Dec 2026, no code yet: seams already fit — `InputMode.ADB`, `MODE_ROLES[ADB]={PHONE}`, ADB-only `SeatSpec` validity (C31), `FrameSource.ADB_SCREENCAP`, per-backend normalized conversion, per-seat geometry (C96). Missing when W3 opens: `adapters/adb.py` (adbutils), phone discovery (udev has no PHONE role), app wiring (`--adb`, `wm size`, no firmware handshake), host `adb` binary, Wi-Fi ADB pairing story. First step is the O4 latency measurement, not the adapter. Blocked until W2 exit by standing decision. | ch. 2, W3 | settled |
| C99 | Snapshot endpoint: `GET /frame/{seat}` serves the newest JPEG with geometry headers (`X-Frame-Width/Height/Area/Captured-Ns/Source`); 404 unknown seat, 503 no frame yet. Tools and vision pull pixels over HTTP instead of opening cards, so the pump stays the sole opener. Verified live: 200 + 64KB JPEG + correct headers, decodes to the served crop. | ch. 5 | settled |
| C100 | Firmware touch-fw-3.2: `HB` (answers OK, resets 1500 ms watchdog), `STOP` (release all, answers DONE; idle-safe; no mid-gesture preemption — counted repeats stay atomic per C74), `PATH x1 y1 x2 y2 ms hold` (swipe + end-hold + lift, the recents shape), boot-time release + silence-with-contacts-down auto-release. Dedup stays host-side at-most-once (lockstep, no auto-retry, drain + re-RES); action IDs deferred to the runner era. Flashed both boards (upload OK, VERSION 3.2 verified); 45/45 golden vectors on both; HB/STOP/PATH physically verified live (drawer opens on PATH). Host gains `heartbeat()`, `stop()`, `run_path()` with range validation. | ch. 4A, O8 | settled |
| C101 | Recents macro settled on camera: `PATH` swipe-up-hold opens the app drawer on these 3-button-nav phones (system consumes the gesture), so the enrolled recents macro is the nav-bar `|||` tap at (111, 990) — tapped live, Recents overview with `Close all` confirmed on screenshot, both phones parked at Home after. `PATH` stays as the generic swipe-hold primitive for gesture-nav devices. | §15, O8 | settled |
| C102 | ENTER key physically proven on both seats: drawer search + `TEXT maps` + first `KEY ENTER` moves focus to the Maps result, second `KEY ENTER` launches Maps (onboarding screen on camera). Standard hardware-keyboard focus-then-activate, not a defect. Both phones parked at Home after. | ch. 4A, S15 | settled |
| C103 | Tools read frames over HTTP: `adapters/console_frames.fetch_frame` + `GET /frame/{seat}` snapshot endpoint (verified live: 200 + geometry headers, decodes to the served crop). `diagnose_topology --console/--seat-map` probes cards via snapshots with the same ACTIVE/UNSTABLE/NO_SIGNAL/BLACK verdicts; `capture_evidence --console/--seat-map` grabs evidence the same way (verified: 6 evidence JPEGs both seats, server streaming throughout, zero browser freeze). Unmapped cards fall back to direct open with an explicit note. 503s now carry the pump's reason so tools classify without touching devices. | ch. 5, C97 | settled |
| C104 | Tools migrated to snapshots (F4/F5 live): `diagnose --console/--seat-map` probes cards via HTTP with identical verdicts; `capture_evidence --console` grabs via snapshot with per-shot freshness wait (`captured_ns` newer than the swipe); serial opens use the no-reset path with mandatory PING/RES handshake before any swipe. Verified live with the server streaming throughout: RESULT OK, 0 BOOTs, HID DONE, ACTIVE/ACTIVE. | ch. 5, ch. 8 | settled |
| C105 | Review v6 F1 fixed: the host receive path split on LF first and caps terminated lines at 160 (`_MAX_REPLY_CHARS`) instead of tripping a 96-char budget on the firmware's `# RECV:` echo of valid 83..91-char TEXT. EchoSerial fake + split-delivery test + `text_max_91` golden vector (46 total). | ch. 4A, review v6 | settled |
| C106 | Review v6 F2+F3 fixed: `InMemoryEventLog` is internally locked (gapless unique seqs under 8-thread contention, tested); new viewers start at `latest_seq` instead of replaying history; retention optionally bounded (`max_events`, app uses 10000) with `since()` clamping to the retained suffix. Contract doc records multi-writer + retention semantics. | ch. 4, review v6 | settled |
| C107 | Review v6 F4+F5 fixed: tools open boards with the no-reset path and handshake+RES before any swipe (refusing on BOOT/timeout); console captures wait for a frame newer than the swipe (`capture_fresh`, `require_fresh`). Collects the exclusive-lock hint, the always-RES rule, and the idle-pump freshness caveat in one place. | ch. 8, review v6 | settled |
| C108 | Firmware touch-fw-3.3 (review v6 F6/L14): contact tracking is tip-truthful (`contact_count` derived, never stored; failed hard lifts set an unconfirmed flag), so the watchdog only fires on a real stuck contact — verified on hardware: no `# WDOG` after clean gestures. Command shapes are strict (trailing garbage rejected); 51 golden vectors pass on both boards. 3.3 flashed to both seats, VERSION verified. | ch. 4A, review v6 | settled |
| C109 | App wiring follow-ups (review v6 F7): per-seat RES syncs to the measured crop at startup (verified live: both seats synced to 494x1080), firmware identity + mismatch warnings printed per seat, `--strict-version` fails closed on mismatch. | ch. 5, review v6 | settled |
| C110 | Review v6 L-item sweep: error-first health checks with a 25 s budget; failed wake attempts respect the full cooldown; `--demo` validated positive with duplicate-seat rejection; evidence `keep<1` clamps instead of deleting the run; `GET /frame` sends no-store + validates content-type/payload; seat list exposes `last_error`; Jinja autoescape on with text-node HUD; tool serial opens use the no-reset path with handshake+RES; uvicorn pinned; golden-vector docs updated to 51. Deferred: OLED latch already covers L4-class blindness; LICENSE stays absent (owner); `String` buffer kept (overflow guard suffices at 96 chars). | ch. 4A/5/8, review v6 | settled |
| C111 | Auto-sync gated behind `--resync` (default off): syncing RES to the measured crop at every startup silently invalidated the calibrated 494x1019 tap vectors (6% vertical shift — caught live when nav taps stopped landing). Calibrated coordinates win until per-seat RES has its own config; `--resync` remains for future different-sized seats. | ch. 5, review v6 | settled |
| C112 | Focus settle before typing: `tools/diagnose_topology.tap_then_type` taps to focus, waits 500 ms for the keyboard to raise, then sends TEXT. Verified live: full "maps" string lands with results listed. Caller-side fix; neither firmware nor backend changed. | ch. 8 | settled |
| C113 | W2 exit review: every §15 item now carries photographed proof except the soak (tap lands, HOME, nav-BACK, focus-then-activate ENTER, DEL, TEXT, drawer recents via nav tap, 51/51 vectors on touch-fw-3.3, watchdog/STOP verified idle with no spurious release). Soak watch runs from the 2026-12-05 20:41 UTC diagnose baseline (RESULT OK, zero BOOTs, ACTIVE/ACTIVE); morning check 2026-12-06 clean after ~10 h (~670k frames, no errors, both phones at Home). Rule: 7-day window; any BOOT banner or NO_SIGNAL stretch fails it, and the exit unlocks W3. | §15, O8 | settled |
| C114 | Vision-ahead-of-W3 deviation (owner-approved 6 Dec 2026): corpus, matcher and probe work start before the W2 soak completes. No new hardware touched: seat-1 keeps the unbroken soak, seat-2 is the dev seat; HTTP-only tooling (snapshot endpoint, soak watcher) is soak-safe by construction. ADB device work stays blocked until the W2 exit. | §15, O8 | settled |
| C115 | Soak watcher `tools/soak_watcher.py` (9 tests): polls /api/seats + raw last_error text only, never opens V4L2 or serial. Sustained NO_SIGNAL (HDMI reason) or other capture ERROR past --for (default 120 s) trips FAIL and restarts that seat's window; BLACK never fails; stalled frames_sent trips FAIL:STALL; OK clears the dark timer. State in var/soak.json. Serial BOOT banners are not visible over HTTP yet, so BOOT enforcement stays on the diagnose baseline until a backend boot counter is exposed. | §15, O8 | settled |
| C116 | Seed corpus v1 committed: 6 real phone frames (drawer/home, both seats) copied byte-for-byte from the gitignored 2026-11-22 evidence run via tools/seed_corpus.py, with sha256 manifest + hardware provenance (board serial, card by-path). Human labels.json holds screen state + coarse eyeballed regions (source eyeballed-v1, due for calibration refinement). Loader farm.vision.corpus validates manifest/labels strictly (closed state vocabulary, 0..1 regions). 5 new tests; corpus is the CI subset (474 KB). O7 stays open: states are photographed truth, regions provisional. | vision, O7 | settled |
| C117 | WebP investigated and rejected with numbers: OpenCV webp100 is not bit-exact (no true lossless without Pillow, which is not a dependency); webp90 encode costs 131-523 ms/frame vs JPEG 9-23 ms (10-20x slower, breaks the pump fps budget); on photo-like 1080p webp90 saves nothing over JPEG-90 (1.39 vs 1.44 MB) and PNG explodes to 6.1 MB. Source pixels are already lossy MJPG, so bit-exact archiving preserves card artifacts, not truth. Decision: live path stays JPEG; corpus archival JPEG q95 (PNG for tiny UI crops). | vision | settled |
| C118 | Geometry map `farm.calibration.geometry` (stdlib-only, 6 tests): one tested home for crop/RES/full-frame conversions — inclusive area bounds, crop<->full both directions, half-up pixel mapping, RES-vs-crop scale + mismatch note. Pinned against producers: full-frame map agrees with the overlay remap, pixel mapping agrees with the serial backend, the C111 6% case (RES 494x1019 vs crop 494x1080) trips the note with 5.6%, seed manifest dims match real JPEG dims. Property test pins round-trip identity. | vision | settled |
| C119 | Board pairing re-verified by causal tap 6 Dec 2026 (console briefly dropped --serial to free both boards, frames kept flowing): 5C63001367 drives seat1 (diff 37.4 vs 0.00), 5C63002523 drives seat2 (diff 141.95 vs 0.01) — confirms the by-path DEFAULT_MAP (Dec 1), which is unchanged and correct; C66's /dev/videoN labels are stale node numbering, another case for never using videoN as identity (C59). Probe taps opened Weather on both phones (widget hit); parked back Home with KEY HOME — seat2's first HOME raced the app launch (DONE without effect), re-send + screenshot parked it (diff 0.1 vs Home baseline). Zero BOOT, zero NO_SIGNAL throughout: soak exit criterion intact (seat1's screen changed, no reset/signal loss). Console restarted with --serial seat1 only (01367); seat2's board (02523) is free for dev tools; wake is now provably correct for seat1. | §15, O8 | settled |
| C120 | Full-frame recorder `tools/record_corpus.py` + seed-v2 (console in --raw: full 1920x1080 + area header, both seats). Recorder waits for a post-action fresh frame and saves bytes untouched; injections stay in diagnose (C114 separation). Seed-v2: 3 live dev-seat frames (home-full, drawer-full with nav bar — the truncation fix photographed, chrome-onboarding new state) + full-frame labels (coords full). Loader gains: onboarding state + coords vocabulary. Honest misses: recents attempted 5x via measured nav taps, never opened — C101's (111,990) is likely seat-1-specific, seat-2 recents needs its own enrollment, no recents frame in v2. Anomaly: one KEY HOME from Chrome onboarding left the drawer; second HOME parked (diff 0.0) — retest if Chrome flows become scenarios. 7 new tests. | vision, §15 | settled |
| C121 | Recents macro under investigation (owner-requested deep dive 6 Dec): C101's nav-||| tap (111,990) does NOT reproduce — 5 taps on seat2 (home/drawer/app, RES 494x1080 and exact 494x1019, holds 200/50/1000 ms) + 2 on seat1 (home, drawer) all DONE with zero screen change; nav-< tap also dead on seat2 incl. a clean from-Chrome test; O-circle tap WORKS (Chrome->Home), KEY HOME works, mid-screen taps/swipes work. Eliminated: RES/crop (normalized-identical), hold duration, state, seat (both fail), firmware 3.2->3.3 TAP path (diff is behavior-preserving; mapping untouched). C101's only evidence is seat-1 (recents-s1*.jpg); seat-2 recents was never photographed. Open: lost C101 context vs phone-side change vs ROM ignoring |||/< HID taps (same family as C94's 0x224). Next: kernel-level proof via ADB getevent (W3, needs exception) or enroll alternative macro; HOME-from-app flakiness was a sequencing race (retry parks cleanly). Phones touched only on dev seat + 2 no-op taps on seat1; zero BOOT/NO_SIGNAL. | §15, O8 | open |
| C122 | Joint human-instrument session (owner watching live crosshairs + crop-pixel grid overlay, kept as debug feature): taps register ONLY in a central band x in [~180,~300] (multi-trial both directions, y=700) plus O@(248,1040) and mid-screen; ||| (102-119) and < (383-391) dead on both seats (~15 attempts, DONE each). Long-press O opens Google Assistant (mapping exact). Single (60,1040) success unreplicated. Eliminated: aim, RES, hold, state, seat, firmware path, stale screenshots (live eyes confirm). Mechanism open: below-framework swallowing outside the band. | §15, O8 | open |
| C123 | Tap campaign on both seats (owner-directed): seat-1 (60,1040) RES1080 + (111,990) RES1019, seat-2 (60,1040) x4 + (110,1040) x8 + (<,387,1040) x4 + row sweep — every tap DONE, zero change except ONE seat-2 (60,1040) recents opening (never reproduced: toggle/replication/stack variants all dead). Incidental: out-of-range RES correctly rejected with ERR (protocol guard works). Conclusion: no enrollable HID recents macro on either seat; recents stays parked for W3 ADB keycode 187. Both phones verified at Home after; zero BOOT/NO_SIGNAL; soak intact. | §15, O8 | settled (negative result) |
| C124 | Tap-reliability breakthrough (owner-directed ADB + firmware work 6 Dec): fw-3.4 size-axes on dev board only compiled+flashed OK (VERSION 3.4) but left edge x=60 still dead, middle x=247 alive — size theory falsified, reverted to 3.3 (both boards 3.3, soak untouched). Android 10 has no wireless pairing so one temporary USB recable enabled `adb tcpip 5555` then `adb connect 192.168.0.155:5555` (SM-G965F, seat-2); hub/HID/HDMI restored, WiFi ADB persists. `getevent -lt /dev/input/event9` proves kernel receives BOTH taps (mid raw 3fff=16383, edge raw 0f8b=3979, exact map) — drop is above kernel. `dumpsys input` Device 28 (Test Touch, IsExternal=true) explains it: X motion -1563..2645, XTranslate -1563, XScale 0.128448, SurfaceLeft 1563 (HDMI viewport port=1); raw 12168..20577 maps to display 0..1080 = crop x 183..310, exactly the observed alive band; Y offset 0 so Y was always fine. `dumpsys display` confirms: built-in touch INTERNAL (local:0), HDMI touch EXTERNAL (local:1, 4096x2160, FLAG_PRESENTATION) — USB HID can never be internal without root IDC (`device.internal=1`), so host-side offset compensation is the fix. Proof: compensated TAP (199,1040) opened Recents (photographed, Dev-options card visible) after ~25 dead uncompensated taps; phone parked Home after. Side effect: USB reset renumbered captures (/dev/video2->video3, /dev/video4->video6); console restarted on new paths, both LIVE, seat-1 soak SOAKING, repo clean. Owner decision: seat-2 keeps WiFi ADB as dev aid until W2 done, seat-1 stays no-ADB. | §15, O8 | settled (root cause + workaround proven) |

**Open items carried forward**

| # | Item | Status |
|---|---|---|
| O1 | The itemised rubric behind MaaFramework's 3.30 / 5.00 prior score is not in the memo and must be attached, or the score removed. | open |
| O2 | Week-9 exit criteria must be stated in numbers (seat count, soak hours, lease-acquisition latency percentiles, a measurable bound on failure recovery). | open, before W9 |
| O3 | The feature-by-feature mapping behind the 55 / 10 / 35 split (which of the 20 features sit in which bucket) is not listed. | open |
| O4 | ADB-only seats: measure screencap latency in W3 and decide whether those seats get a looser budget or a lower cycle rate. | open, W3 |
| O5 | Share of ADB-only seats among the fifty, and whether they ever also get an ESP32 and capture card as a fallback. | open |
| O6 | Firmware/protocol versions at handshake are now reported by `VERSION` (C64); ADB screencap (C9) stays proposed until W3. Seat resolution and the profile store landed with C20. | open (ADB part only, W3) |
| O7 | The dual-client test uses synthetic labelled frames; seed-v1 (C116) replaces the placeholder with 6 photographed frames + human states (regions eyeballed, provisional) — full recorded-footage corpus still due before the W5 probe (R9). | open, before W5 |
| O8 | Task 13: heartbeat/STOP/dedup, PATH and the architecture §15 no-ADB acceptance checklist. Done: golden vectors (51/51 on both boards, touch-fw-3.3), flashing toolchain + N-board flash tool, version/reset-reason banner, composite KEY/TEXT + counted DEL firmware, per-seat RES sync (gated), no-reset/RES tool discipline, focus-settle typing, soak watcher (C115). Physically verified on both phones: taps land, `KEY HOME` returns home, `TEXT` types visibly, `KEY DEL` deletes, `KEY ENTER` focuses then activates (C102), nav-BACK works (0x224 ignored, C94), recents via nav tap (C101). Remaining: zero-reset soak on seat-1 only (seat-2 is dev per C114) + recents macro re-proof (C101 not reproducing, C121-C122; single (60,1040) success unreplicated) — watch runs from the 2026-12-05 20:41 UTC baseline (RESULT OK, zero BOOTs), 7-day window, watcher polls /api/seats with BLACK exempt. Exit unlocks W3. Owner TBD, W2. | open, W2 |
| O9 | No LICENSE file is committed by owner decision (22 November 2026). The farm and experiments repositories remain unlicensed until a choice is made; this is a known gap, not an oversight. | open, owner: user |
| O10 | N5: document that `Frame.captured_ns` is host arrival time; measure content-to-input latency for ADB screencap (ties O4/R10). | open, W3 |
| O11 | N6: lease-proxy locality note on the `LeaseManager` seam and a `worker_ipc.md` spec under C7 before the runner. | open, W4 |
| O12 | N7: single owner for enrollment plus persistence; wire `app.py` when the first adapter lands. | open, W2 |
| O13 | N8: event-log retention policy; restate gapless-from-1 as gapless within the retained window. | open, W7 |
| O14 | N9: state that fencing tokens are monotonic per supervisor lifetime and equality-based validity is restart-safe. | open, W7 |
| O15 | N10: registry concurrency model (confine to supervisor thread + lock when the udev listener lands). | open, W2/W8 |
| O16 | CR-7: give `SimDevice` a serial-less capture-card mode for the coldplug/restart scenario. | open, W2 |
| O17 | CR-10 (definition recovered 22 November 2026): `SeatRegistry.apply()` builds two full `SeatState` pydantic snapshots per seat per event just to compare status and modes — O(seats) model constructions. Measured 100 snapshots per event at 50 seats, about 0.82 ms/event locally. Fix: derive status/modes directly from the claim sets and construct `SeatState` only on demand. Reclassified as a **W9 performance item**; no action now. | open, W9 |

---

## 1. Executive Summary: The Agreed Decisions

This document closes the study phase of the Android Device Farm project. The question set was: which open-source repositories cover the farm's feature baseline, should the system be written from scratch or assembled from existing code, can that code be composed as microservices, and which module is built first. Every question has a defended answer. The verdict is a hybrid: one framework adopted behind a decision gate, fourteen commodity libraries sealed behind farm-owned interfaces, and five custom cores that carry the farm's differentiating topology. The ten-week plan in chapter 7 turns those answers into a build order.

| 7 | 14 | 5 | 10 |
|---|---|---|---|
| repositories evaluated | libraries adopted | custom cores to write | weeks, one engineer |

The decisions below are the baseline that any future change proposal must argue against.

**D1: Hybrid build-reuse strategy.** Neither from scratch nor deep reuse. MaaFramework (LGPL-3.0) is adopted as the recognition and pipeline engine, fourteen permissive commodity libraries cover plumbing, and roughly a third of the host software is written by hand because no repository covers the ESP32-HID + UVC-capture + fifty-seat topology.

**D2: MaaFramework behind a week-five gate.** It scored highest of the viable candidates (~57% feature coverage, active, 5.2k stars) but its vision and pipeline semantics must first pass a probe on recorded frames. The probe is cheap precisely because the interfaces exist before the integration code does.

**D3: firmware base is `stop-esp32-s3-to-reboot` (touch-fw-2).** *(Corrected by `docs/ARCHITECTURE.md` §12.)* The working firmware is a two-finger USB HID **digitizer** (usage page 0x0D, usage 0x04), not a keyboard/mouse pointer. It injects absolute touch with no root, no ADB and no app on the phone. `esp32-android-agent` uses the wrong HID layer (keyboard + mouse, per-phone pointer calibration); keep it only for session ideas — heartbeat, cancel, no-replay.

**D4: Contracts first.** The first module is the contracts package: the `Event` and `DeviceProfile` models plus the five seams (InputBackend, CaptureSource, LeaseManager, DeviceEvent, Matcher/OcrEngine). Contracts contain models and interfaces only, with stdlib and pydantic as the sole imports. Fakes live in `farm.testing`. Everything else compiles against contracts; every adoption is sealed inside them. *(Changed in V1.1: C1, C2.)*

**D5: Modular monolith, not microservices.** The farm runs as one deployable with per-device worker processes. The closed control loop is latency-sensitive, frame transport across service boundaries is wasteful at fifty seats, and process isolation already delivers the failure containment and license separation microservices would buy (chapter 6).

**D6: Dual-client interface test on day five.** The same recorded-frame corpus drives both the farm's fake InputBackend and a stub of MaaFramework's custom-controller callbacks, converting the week-five adoption decision from an architecture change into a configuration change.

**D7: Vision stays minimal until the gate.** Custom template matching and OCR work before week five carries a live probability of being deleted by the probe. Vision is built last among the cores, smallest, and only far enough to close the capture→recognise→act→verify loop.

**D8: Streaming is a view, not a core.** Dashboard live views run on the internal event and frame stream (MJPEG over WebSocket). External broadcast to Facebook or YouTube, if ever needed, stays outside the farm: the platforms' native apps cover single-platform casts and PRISM Live Studio covers simultaneous multi-platform pushes.

---

## 2. System Baseline: The Twenty-Feature Mandate

The farm automates interaction with physical Android phones. A decision engine closes a loop: it captures a frame, recognises screen state, chooses an action, injects it, and verifies the result before proceeding. Fifty seats must run this loop unattended, overnight, with a single writer per device enforced by leases.

### 2.1 Seat classes *(proposed, C8)*

Phones differ in what they accept, so a seat is one of two classes:

| Class | Control | Observation | Share |
|---|---|---|---|
| Standard seat | ESP32-S3 HID injection (root-free) | HDMI / UVC capture card | most phones |
| ADB-only seat | ADB | ADB screencap | a minority (exact share open, O5) |

- Each standard seat pairs one ESP32-S3, which injects touch and key input as a USB HID device, with one UVC capture card that observes the phone's screen.
- Some phones refuse ADB; the HID path exists for them, which is why it is root-free and carries the project's biggest hardware risk.
- Some phones cannot feed a capture card or do not accept HID. They remain valid seats through ADB control and ADB screencap.
- A phone may support both backends. Its `DeviceProfile` then holds an ordered preference list; the first usable entry is tried first and the other serves as fallback. Only one backend is active at a time, and the lease enforces it. On a standard seat the USB-C port is occupied by the HDMI hub, so the fallback is **ADB over Wi-Fi** (paired once), not wired ADB.
- A manually operated seat is an operator concern (the dashboard's manual-control path, week 8), not a backend and not an entry in a preference list.

**Device identity (C32).** Every physical device has a stable `by_id` that is unique to it. Devices without a serial, such as a UVC capture card, get a synthesized id from `vendor:product` plus the physical USB port path; the udev adapter owns that synthesis at the seam. Because ids never collide between physical devices, a detach carrying only `by_id` normally identifies one claimant. The registry still guards the ambiguous case: if several claims match, only an exact field-for-field match is released.

Everything above the seams is shared by both classes: vision (matching and OCR), scenarios, queue, retries, leases, the event log and the console.

### 2.2 Normalized coordinates *(C10)*

Scenarios, the decision engine and the runner express positions in normalized coordinates (0 to 1). Each `InputBackend` converts them to its own units. *(Corrected by `docs/ARCHITECTURE.md` §12.)* The ESP32 is a **HID digitizer** with absolute coordinates, not a pointer. There is **no tap-grid calibration**. Alignment is a chain of fixed linear maps: normalized 0–1 → capture active-area crop pixels → `RES`-declared coordinate space → HID logical 0–32767 → Android's automatic display scaling. The "active area" is the portrait phone image inside HDMI pillarboxes, detected in the capture frame; the crop also becomes the touch coordinate space because `RES` is set to the crop size. ADB converts by screen width and height. See §8 of the architecture document.

### 2.3 The twenty-feature baseline

The baseline is the scoring yardstick used throughout the repository study, distilled from the high-level design description and the design review. Every coverage figure in chapter 3 is measured against it.

| Domain | Features in the baseline | Count |
|---|---|---|
| Input | ESP32-S3 HID backend (root-free); ADB backend; unified Action API; per-device input preference list | 4 |
| Capture | UVC / HDMI capture-card path; MJPG with buffer-one and latest-frame freshness; exposure lock | 3 |
| Vision | Template matching with ROI and threshold; OCR; perceptual-hash settle check | 3 |
| Automation | Decision engine with interrupt rules; declarative YAML scenarios; scheduler with queue, retry and timeout; settle-verify closed loop | 4 |
| Farm | Lease with single-writer rule; active-area crop detection and linear normalized-coordinate mapping; dashboard live view with manual control; REST API; WebSocket event stream; fifty-device scaling | 6 |

*Table 1. Sum check: 4 + 3 + 3 + 4 + 6 = 20.*

Two scope notes. First, the loop has a latency budget on the order of 300 to 500 milliseconds from frame to input; that budget drives the architecture decision in chapter 6. Second, live screen display in the dashboard is a consumer of the capture pipeline, never a second writer of device state, the same invariant that keeps the dashboard a view (D8).

---

## 3. Open-Source Landscape: Seven Repositories

Seven repositories were evaluated against the baseline. Each was scored on feature coverage with a 45% adoption threshold, then weighed on activity and health, license, architectural fit and replaceability. Coverage alone never decided anything: the highest-scoring candidate was rejected as a code donor, and one apparently healthy project turned out to be archived.

| Repository | Coverage | Stars | Status | License | Verdict |
|---|---|---|---|---|---|
| LmeSzinc / AzurLaneAutoScript | ~60% | 9.8k | Active | GPL-3.0 | Reference only: game-specific automation, GPL |
| MaaXYZ / MaaFramework | ~57% | 5.2k | Active | LGPL-3.0 | Adopt: vision, OCR and pipeline engine behind W5 gate |
| shenlan-ai / esp32-android-agent | ~52% | 34 | New project | MIT | Reference only for session ideas (heartbeat/cancel). Firmware base is `stop-esp32-s3-to-reboot` touch-fw-2 — a digitizer, not a pointer |
| SonicCloudOrg / sonic | ~50% | n/a | Archived 2025-03 | AGPL-3.0 | Excluded: archived by its maintainers |
| AirtestProject / Airtest | ~45% | 12k | Low activity | Apache-2.0 | Not adopted: at threshold, weaker fit than Maa |
| DeviceFarmer / stf | ~42% | 4.7k | Low activity | Apache-2.0 | Reference only: device-seat topology ideas |
| shamanec / GADS | ~41% | 408 | Active | AGPL-3.0 | Excluded: below threshold and AGPL |

*Table 2. Coverage is measured against the twenty-feature baseline; star counts are as of the survey date (not recorded in V1.0; to be dated on the next survey).*

Three findings shaped everything that follows. First, no repository covers the farm's actual topology: ESP32 HID input, UVC capture routing and multi-seat orchestration appear together nowhere, which is why a composite strategy was inevitable. Second, coverage can lie: AzurLaneAutoScript posts the highest number but is a game-specific automation suite whose GPL-3.0 license would contaminate the whole codebase, so it serves as architecture reading material and nothing more. Third, apparent health can lie too: Sonic presented roughly half the baseline on paper, yet its repositories were archived in March 2025; the study caught this only by checking archival status directly, which is why the adoption checklist in chapter 5 treats project health as a hard gate rather than a star count.

**Coverage versus allocation (C12).** The 57% in Table 2 is raw feature coverage: the share of the twenty features that MaaFramework implements. The 55% in the allocation (Table 3) is the share of the baseline *assigned* to MaaFramework in the build plan. The two measure different things, and the allocation can sit below coverage where a feature that MaaFramework covers is built elsewhere in the plan. The feature-level mapping is not yet listed (O3).

---

## 4. Build vs. Reuse: The Hybrid Decision

With the landscape mapped, the from-scratch question has a short answer. Rewriting the recognition stack (template matching, OCR, pipeline semantics, retry behavior) means owning every bug in the part of the system with the highest iteration cost and the least differentiation, and arriving six or more months later with a worse version of solved problems. Deeper reuse fails at the other end: the remaining candidates are archived (Sonic), license-contaminating (GADS, AzurLaneAutoScript) or below the coverage threshold (stf). The hybrid sits between the extremes.

| Source | Share of baseline | Features (of 20) |
|---|---|---|
| MaaFramework engine (contingent on the W5 gate) | 55% | 11 |
| Commodity libraries and glue (assumes the gate passes) | 10% | 2 |
| Custom farm code (five cores) | 35% | 7 |

*Table 3. Allocation of the twenty-feature baseline. The commodity slice is the remainder, 100 − 55 − 35 = 10%, which is two features. V1.0 left this figure implicit (C12).*

**Scope of the custom share (C13, proposed).** The "roughly a third" figure counts host-software features only. Firmware for the ESP32-S3 seat is tracked separately and is not part of the 35%. This keeps the figure from being silently re-denominated later.

**Moving code between cores does not change the custom share.** The 35% is counted in features. "Lease with single-writer rule" is one custom feature wherever its code lives, so relocating lease authority from the registry to the supervisor (C3) changes the package, not the count.

### 4.1 The seams

Adoption only works because every library arrives sealed behind a farm-owned interface, and those interfaces live in the contracts module. For each adopted component, the table names the interface that isolates it and what a late swap would cost if the seam did not exist. This is the mechanism that makes the week-five MaaFramework decision reversible, that keeps a udev library swap internal to the registry, and that lets the ADB and HID input paths stay interchangeable per device profile.

| Seam (`contracts/`) | What it seals | Cost if the seam is missing |
|---|---|---|
| DeviceEvent | pyudev device events | Udev event shapes leak into every consumer of attach/detach; a library swap becomes a farm-wide refactor |
| InputBackend | adbutils (ADB path); ESP32 HID (custom) | Input routing forks per backend; per-device input preference collapses into if-else chains |
| CaptureSource | opencv-python-headless (UVC); ADB screencap *(proposed, C9)* | The freshness contract and latest-frame slot get rebuilt around whatever codec path replaces it |
| Matcher / OcrEngine / SettleChecker | MaaFramework or OpenCV (Matcher, OcrEngine); imagehash (SettleChecker, in both cases) | The week-five decision stops being a configuration change and becomes a migration; settle checks would pull a Maa round trip into every action |
| LeaseManager | Nothing: pure custom core | The single-writer invariant loses its single implementation point |

*Table 4. Five seams, seven interface types: InputBackend, CaptureSource, LeaseManager, DeviceEventSource, and Matcher, OcrEngine and SettleChecker sharing one seam row. Interfaces exist before the libraries arrive, not after.*

`LeaseManager` is a seam in contracts; its implementation lives in the runner's supervisor (C3). Lease semantics (C15): a device has at most one holder; `acquire` on a held device raises `LeaseHeld`, even for the same holder; each grant carries a fencing token that increases per device and is unchanged by `renew`; a lease is valid while the monotonic clock is below its expiry; `renew` of an expired, released or taken-over lease raises `LeaseExpired`; a stale `release` never frees a newer holder's lease. The InputRouter checks `is_valid` before every `perform`, and backends never see leases. The `Event` log model (sequence and timestamp) and the `DeviceEvent` seam (pyudev attach/detach) are different things and live in different contract modules.

**ADB screencap as a second CaptureSource *(proposed, C9)*.** ADB-only seats observe the screen through ADB screencap, which is generally slower and heavier than a UVC frame grab. Its latency has not been measured (O4). The frame type carries a capture timestamp and a source kind, so the freshness contract and settle checks can judge frames from either source, while vision stays identical.

### 4.2 The five custom cores

The custom third of the baseline is not leftover work; it is the product. Five cores carry it, and each is custom for the same reason: no existing repository implements this farm's seat topology.

| # | Custom core | What it owns and why it stays custom |
|---|---|---|
| 1 | Input control | The ESP32 UART0 line protocol over the USB-serial bridge, the HID digitizer descriptor, and the InputRouter that applies each device's input-mode preference. Root-free absolute touch injection is the farm's signature capability. |
| 2 | Registry | Device identity by by-id / by-path rules, seat resolution, inventory, enrollment, and the firmware and protocol versions recorded at handshake. It does not own leases. |
| 3 | Runner, orchestration and lease authority | The supervisor (single writer of the event stream and holder of the leases), per-device workers, the scenario interpreter, the queue, scheduling, retries and timeouts across fifty seats. Scheduling semantics are coupled to the lease and event model. |
| 4 | Capture routing and active-area detection | UVC seat routing, the freshness contract, MJPG capture, no-signal detection, and pillarbox crop detection that defines the touch coordinate space. |
| 5 | Console wiring | The event-stream views, the manual-control path and the dashboard assembly. FastAPI and Jinja2 are commodities; what they display is farm state. Views, never writers. |

*Table 5. The five custom cores (~35% of the baseline, host software).*

Vision is **not** a core. It is the adopted engine (MaaFramework) plus a minimal fallback matcher (D7), the only custom vision code.

### 4.3 Code layout and enforcement *(C6)*

The source tree is `src/farm/`. Dependency direction is enforced by import-linter, highest layer first; a layer may import only from layers below it:

```
testing
adapters
console
runner
control | registry | vision      (siblings: may not import each other)
calibration
capture
contracts
```

- `app.py` is the composition root, directly under the root package and outside the layers. It is the only importer of `adapters`.
- `farm.testing` and `farm.adapters` sit above everything, so production code cannot import fakes and cannot reach a third-party library except through the composition root.
- Each third-party library is imported in exactly one adapter module (`udev.py`, `adb.py`, `esp32_serial.py`, `uvc_cv2.py`, `maa_client.py`, `http_ws.py` for the console's server stack). This makes the seams table a property of the code.
- The calibration layer detects the phone's active area in the captured frame and converts normalized coordinates; it receives the `InputBackend` interface by injection and does not import control. It performs no tap-grid calibration. Control checks leases through the `LeaseManager` interface from contracts, not through the runner.
- Contracts are checked by an AST allowlist test: stdlib, pydantic and `farm.contracts` only. A dependency added later is rejected by default. The test has self-tests proving the guard can fail.
- Cross-process contracts live in `protocol/`: `serial_v1.md` with golden vectors (`serial_vectors.json`) exercised from both the Python tests and the firmware, and `maa_ipc.md` for the farm-to-Maa message surface (to be written in week 5).

---

## 5. Adoptions and License Strategy

Fourteen libraries carry the adopted share of the baseline. The set was chosen so that every runtime dependency is permissive (MIT, Apache-2.0, BSD-style or MPL-2.0) except the two LGPL components, and those two are held at arm's length by design. Nothing under GPL or AGPL enters the dependency tree; that constraint eliminated three of the seven candidates before fit was even discussed.

| Library | Role in the farm | License |
|---|---|---|
| pydantic | Contracts: Event and DeviceProfile models; validation at every module boundary | MIT |
| pyudev | Registry: udev attach/detach events behind DeviceEvent | LGPL-2.1+ |
| adbutils | InputBackend, ADB path: tap, swipe, key, text; ADB screencap *(proposed)* | Apache-2.0 |
| pyserial | Control: line protocol v1 over the ESP32's UART0 USB-serial bridge (115200), no-reset open discipline | PSF / BSD-style |
| opencv-python-headless | Capture (VideoCapture, MJPG, buffer-one) and the fallback matcher | Apache-2.0 |
| imagehash | Perceptual-hash settle checks in the verify loop | MIT |
| MaaFramework (maafw) | Vision, OCR and pipeline engine behind the week-five gate | LGPL-3.0 |
| FastAPI | REST API surface and dashboard backend | MIT |
| uvicorn | ASGI server for FastAPI | BSD-3-Clause |
| Jinja2 | Dashboard server-rendered views | BSD-3-Clause |
| websockets | Event stream push and manual-control channel | BSD-3-Clause |
| PyYAML | Declarative scenario files | MIT |
| pytest | Test runner behind the CI gate | MIT |
| hypothesis | Property tests for the contracts models | MPL-2.0 |

*Table 6. The fourteen adopted libraries. License families: 5 MIT, 2 Apache-2.0, 3 BSD-3-Clause, 1 PSF/BSD-style, 1 MPL-2.0, 1 LGPL-2.1+, 1 LGPL-3.0 (total 14). Tooling alongside: ruff, mypy, import-linter, SQLite (stdlib). ruff, mypy and import-linter are development tools, not runtime dependencies.*

### 5.1 Keeping LGPL at arm's length

MaaFramework is LGPL-3.0, which permits use in a proprietary system provided the library remains a separate work that the user can replace. The farm satisfies this structurally rather than by legal argument:

- MaaFramework runs as its own operating-system process, driven through its custom-controller interface (connect, screencap, click, swipe, touch down/move/up, press key, input text), which maps one-to-one onto the InputBackend and CaptureSource verbs the farm already speaks.
- **(C5)** The service is its own distribution, `services/maa_service`, with its own `pyproject.toml` and virtual environment. `maafw` is not a dependency of the farm package, so an import from farm code is impossible rather than merely forbidden. The decision is recorded in `adoption/` as: "maa_service is a separate distribution because of the LGPL boundary."
- No farm code links against it statically, and any local modifications to the framework would be published upstream.
- pyudev, the other LGPL component, is used unmodified as a normal Python dependency, which LGPL-2.1+ expressly permits.

### 5.2 The compliance checklist

Four checks run for every dependency, existing or candidate; the archived-Sonic episode explains why the second one exists.

- **License screened:** GPL and AGPL candidates are rejected on sight, however good the coverage. AzurLaneAutoScript and GADS failed this check; Sonic failed the next one.
- **Health verified beyond stars:** archival status, last-commit date and release cadence are checked directly at the source, not through catalogs.
- **Sealed behind a contracts interface before first use,** so a swap touches one module instead of the farm.
- **Modifications policy written down before the first patch:** upstream first, fork only with a dated note in the adoption file.

---

## 6. Architecture: Modular Monolith, Not Microservices

One question from the study remained open until this chapter: can the existing code be composed as microservices, and would that genuinely help? The candidates invited the idea (stf is a modular WebSocket plugin architecture, Sonic was a hub-agent split, GADS runs Node.js workers, and MaaFramework separates pipeline from controller). All four were examined, and the answer is still no.

> **Verdict: a modular monolith with per-device worker processes.** Microservices are rejected: the benefits they would deliver are already bought cheaper by process boundaries, and the costs they add land exactly on the farm's most latency-sensitive path.

Five arguments, in decreasing weight.

1. **The closed control loop.** Each cycle moves a frame from capture through recognition to a decision to an injected action, inside a 300-to-500-millisecond budget. An in-process call costs microseconds; every network hop between services adds serialization, queueing and scheduling jitter measured in tens of milliseconds. Spent five times per loop, per device, that overhead is not marginal; it is the budget.
2. **Frame transport.** A compressed 1080p frame is on the order of 300 KB; at 5 to 10 frames per second across 50 devices, a service-boundary topology moves roughly 73 to 147 MB/s (stated in V1.0 as the order of 75 to 150 MB/s) of image data that an in-process design never copies at all.
3. **Operations.** Fifty seats are one rack, not a fleet: the deployment, discovery and monitoring machinery of a service mesh solves a scaling problem the farm does not have.
4. **Licenses.** The isolation microservices would provide for LGPL code is already provided by running MaaFramework as a separate process behind the custom-controller interface; the same boundary serves both goals.
5. **Failure isolation.** The failure that matters is one device's loop, and per-device worker processes contain exactly that: a vision worker crashing for seat seven never touches seat twelve.

What the farm keeps from microservice thinking is the discipline, not the deployment topology:

- **(C4)** The event stream has a **single writer: the supervisor**, which also holds the leases. Per-device workers send events to the supervisor over IPC, so there is one place where state changes. Every dashboard, logger and API is a consumer: views, never writers.
- MaaFramework stays a separate process at a message boundary.
- Workers scale per device, which is the axis the farm actually grows on. If a future vision pool ever needs independent scaling, the split happens along worker lines, not functional ones.

---

## 7. Step-by-Step Implementation Plan (W1 to W10)

The plan runs ten weeks for one engineer, with vertical slices throughout: every week ends with something real running, and hardware meets code in week two rather than at the end. Third-party libraries are named per week, and nothing enters the build that is not on the adoption table.

| Week | Focus and deliverables | Third-party libraries | Exit criteria |
|---|---|---|---|
| W1 | Contracts slice (Event, DeviceProfile, the five seams); `farm.testing` fakes and sim device; registry on a fake udev feed; import-linter and purity-guard CI gates; dual-client interface test on day 5 | pydantic, pyudev, pytest, hypothesis, ruff, mypy, import-linter | Virtual device attaches and detaches in CI; pytest and lint-imports green; dual-client test passes |
| W2 | Control on real hardware: line protocol v1 over the UART0 bridge with golden vectors; no-reset serial open + `BOOT` health monitoring; active-area crop + `RES` sync; InputRouter with per-device preference; extend touch-fw-2 with composite keyboard/consumer keys | pyserial, adbutils | First real tap through the ESP32 on a real phone; HID acceptance verified on a no-ADB phone; architecture §15 acceptance checklist |
| W3 | Capture closed loop: VideoCapture over UVC, MJPG, buffer-one, exposure locked; latest-frame slot with freshness contract; **measure ADB screencap latency (O4)** | opencv-python-headless | Frame-to-tap round trip on one device within the latency budget |
| W4 | Active-area crop detection and `RES` sync (no tap grid); runner v1 with SQLite queue; scenario interpreter v1; dashboard v0 as views on the event stream | PyYAML, FastAPI, Jinja2, uvicorn | First unattended overnight run on one device |
| W5 | MaaFramework probe gate: Python binding driven on the recorded-frame corpus; scored against coverage, activity, license, fit and replaceability (prior score 3.30 / 5.00, rubric to be attached, O1); write `protocol/maa_ipc.md` | maafw | Adopt-or-reject decision recorded; either branch is a configuration change |
| W6 | Integration branch: Maa custom-controller adapter (connect, screencap, click, swipe, touch, key, text), or on rejection a minimal matcher with ROI restriction | maafw or opencv-python-headless | Settle-verify loop closed with vision in the loop |
| W7 | Decision-engine hardening: interrupt rules, lease-held steps, settle-verify parameters; event-log discipline (seq, ts monotonic) | None (custom core) | Interrupt and recovery paths pass fault-injection tests |
| W8 | Dashboard live: WebSocket event stream, manual control path, complete REST surface | websockets, FastAPI, uvicorn | Operator observes and overrides a running device from the dashboard |
| W9 | Farm scaling: registry seats, lease contention, soak from ten toward fifty devices; health monitoring; retry and timeout tuning | None (custom core) | Overnight soak at target seat count with bounded failure recovery (**numeric criteria to be defined before W9, O2**) |
| W10 | Hardening: failure injection across all cores, license audit of LGPL boundaries, documentation, full CI gates | pytest, hypothesis | Beta: ten weeks end with the farm running unattended at scale |

*Table 7. The ten-week plan.*

### 7.1 The four milestones

**Week two** exists to retire risk, not to add features. Until a tap sent over HID lands on a real phone, ideally a phone that refuses ADB, every interface in the contracts module is untested against physics. One ESP32-S3, one capture card and two phones (one no-ADB) are all the hardware the week needs.

**Week four** proves the farm can be left alone. The overnight run exercises the runner, the queue, retries and the lease together, and its failure log becomes the input for week seven's interrupt rules.

**Week five** is the pivot of the plan: the probe replays a recorded-frame corpus through MaaFramework's Python binding and scores the results. Because the dual-client test ran in week one, either outcome, adopt or reject, lands as a configuration choice rather than a rewrite.

**Week nine** is where the fifty-seat promise is tested: lease contention under soak, worker process counts, and the point at which per-device processes stop being cheap. This is the plan's most optimistic single assumption for one engineer; see R6 and the recommendation to split the ramp from the soak.

---

## 8. Week One in Detail

Week one is scripted to the day, because it is the week that makes every later adoption cheap. Its exit demo is deliberately modest: a virtual device attaches and detaches through the real registry path in CI, pytest and lint-imports are green, and the contracts models reject malformed events. What the demo quietly proves is bigger: the interfaces speak the same verbs MaaFramework's custom controller expects.

- **Days 1 and 2, contracts.** The `Event` model, the `DeviceProfile` model with its input-mode preference list (non-empty, no duplicates), and the five seams. Property tests with hypothesis pin the invariants: profiles reject empty input-mode lists; event sequence numbers and timestamps are monotonic across a stream. Because monotonicity is a property of a stream rather than of one model, it is checked by a sequence checker, and the supervisor is its writer (C4).
- **Days 3 and 4, registry.** The pyudev listener lands behind `DeviceEvent` and is tested against a fake udev feed so CI never needs hardware. The device profile store arrives here too.
- **Day 5, the dual-client interface test.** The same recorded-frame corpus drives both the farm's fake InputBackend and a stub of MaaFramework's custom-controller callback shape. Half a day, no hardware, and it converts the week-five decision from architecture work into configuration.
- **Days 6 and 7, sim core and CI.** The virtual device attaches and detaches through the real registry path. ruff, mypy, import-linter and the purity test gate every commit, so contract drift is a build failure rather than a review comment.

One caution colors the whole week: **contracts must not grow beyond models and interfaces.** The moment they acquire a serial client, a udev listener or an HTTP server they stop being contracts and become the coupling they exist to prevent. This is enforced mechanically (section 4.3).

---

## 9. Risk Register and Mitigations

The register is the short list that survived the study. Each risk names its mitigation and the week that retires it. Rows R1 to R7 are renumbered from V1.0 (where the first row was labelled R2); R8 to R10 are new in V1.1 (C11).

| ID | Risk | Severity | Mitigation | Retired by | Owner |
|---|---|---|---|---|---|
| R1 | HID input rejected on no-ADB phones | High | Week-two real-hardware test against a no-ADB phone; touch-fw-2 digitizer firmware; Wi-Fi ADB fallback on dual-mode seats | W2 | TBD |
| R2 | MaaFramework probe fails the gate | Medium | Minimal vision path already scoped (ROI-restricted matching, imagehash settle); interfaces make either branch a configuration change | W5 to W6 | TBD |
| R3 | UVC frame freshness and exposure drift | Medium | Exposure locked at capture; buffer-one with latest-frame freshness contract; perceptual-hash settle check before every action | W3 | TBD |
| R4 | OCR accuracy varies across device models | Medium | MaaFramework brings its own OCR stack; scenarios prefer template anchors over free-text reading where possible | W5 to W6 | TBD |
| R5 | License contamination via GPL/AGPL code | High | Adoption checklist screens licenses on sight; GPL/AGPL repositories studied as reading material only, never imported; Maa isolated by process and by packaging | Continuous | TBD |
| R6 | Fifty-seat scaling surprises | Medium | Per-device worker processes; supervisor-held single-writer lease; W9 soak ramps ten toward fifty with contention measurements. The ramp should be split from the soak or a target below fifty stated with a follow-on sprint. | W9 | TBD |
| R7 | Closed-loop latency exceeds budget | Medium | Modular monolith avoids IPC hops on the loop path; settle-verify absorbs jitter; latency budget asserted in W3 exit criteria | W3, W9 | TBD |
| R8 | Hardware supply and USB topology at fifty seats (capture cards on hubs, bandwidth, driver variance across phone models) | Medium | Procurement lead time and hub topology planned before W2; bandwidth per hub measured in W3 | Before W2, W9 | TBD |
| R9 | Probe-corpus quality undermines the W5 decision | Medium | Corpus recorded from target phones from week one, labeled with expected recognitions, reviewed before W5 | W5 | TBD |
| R10 | ADB-only seats miss the latency budget (*proposed, C9*) | Medium | Measure screencap latency in W3; looser budget or lower cycle rate for ADB-only seats | W3 | TBD |

*Table 8. Risk register with retiring milestones. The owner column is new and still unassigned.*

---

## 10. Monday Morning: The First Moves

None of these requires permission, budget beyond pocket-change hardware, or more than one engineer.

- Order the week-two hardware now: one ESP32-S3 board, one UVC capture card, two test phones, one of which refuses ADB. Include hardware supply and hub topology in the plan (R8).
- Initialize the repository with the contracts skeleton and CI running ruff, mypy, lint-imports and pytest from the first commit.
- Port the proven `stop-esp32-s3-to-reboot` touch-fw-2 digitizer and its line protocol into the farm adapters behind the seams; read MaaFramework's custom-controller callback list. Those two documents are the shape of the week-five gate. See `docs/ARCHITECTURE.md` Appendix A.
- Start recording the probe corpus: representative screen footage from the target phones, labeled with expected recognitions, so week five has its replays ready (R9).

Success for the ten weeks is equally concrete: a tap injected through an ESP32 landing on a real phone in week two; an unattended overnight run in week four; a recorded adopt-or-reject decision on MaaFramework in week five; and fifty seats running the loop unattended, observed from the dashboard, by week ten. One rule carries the whole plan: **one backend, one device, one end-to-end action, before anything scales.**
