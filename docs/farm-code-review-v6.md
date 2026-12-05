I've reviewed this repo before (v5 review was recorded Dec 3).︌ Let me pull the current tree and the newest changes so the review focuses on what's updated.︍
The sandbox has network access — I downloaded the full repo tarball,︅ so I can review the actual code locally and even re-run the gates.︆ Allow me to unpack and see what changed since the v5 review.⁬
Now let me set up a Python 3.︋12 environment to actually run the repo's gates (tests, ruff, mypy, import-linter) against this code.︇
I reviewed the updated `main` (head `da85429`,⁭ merge of PR #84) against the v5 baseline (`c2bb39d`) — all 74 commits / ~50 changed files,﻿ plus the firmware,⁤ protocol, memorandum and architecture docs.︊ CI is green at head on both 3.‎11 and 3.‌12 (verified via the checks API).‍ I couldn't re-run the five gates locally this session (the analysis sandbox kept resetting its filesystem mid-install),⁮ so the findings below are from a full static read plus an executed arithmetic repro for F1;‍ the appendix gives ready-to-run scripts so you can confirm each one in your own venv.︊

Here's the complete file,⁣ ready to copy-paste as `docs/farm-code-review-v6.md`:

```markdown
# Code Review v6 — External review of `main`

**Review date:** 5 December 2026. **Head reviewed:** `da85429` (merge of PR #84,
`feat/tools-console-snapshots`). **Baseline:** review v5 @ `c2bb39d`.
**Method:** full read of the 74-commit diff since v5 (console streaming + overlay,
wake-on-DARK, always-on pump, vote-then-freeze crop, HTTP snapshot seam, touch-fw-3.2
HB/STOP/PATH, the new `runner`/`control`/`capture` cores, and the tool changes),
cross-checked against `protocol/serial_v1.md`, `serial_vectors.json`,
`docs/decision-memo.md` (V1.76) and `docs/ARCHITECTURE.md`. CI is green at head on
3.11 and 3.12 (checked via the commit checks API). The five gates were **not** re-run
locally for this review (analysis sandbox could not hold a 3.11+ venv); every finding
is from code reading, and the appendix carries small scripts to reproduce the
behavioral ones in the repo venv. A pattern sweep (eval/exec, shell=True, broad
excepts, mutable defaults, wall-clock in logic) stayed clean.

## Verdict

The streaming slice is built with the same discipline as the rest of the repo: the
layering holds, the pump is a clean one-opener/many-readers seam, the crop latch and
the snapshot client are thoughtful and well tested, and v5's three substantive
findings (TEXT truncation, newline injection, dead VERSION) are all genuinely fixed.
The new defect cluster is at the **edges between layers that were each tested in
isolation**: the host serial reader vs. the firmware's log echo (F1), the
"single-writer" event log vs. the multi-threaded composition root (F2/F3), and the
diagnostic/evidence tools vs. the no-reset/RES discipline they bypass (F4/F5). None
is caught by the current suites because each suite mocks the other side. Two are
high severity for the features they belong to; the rest are medium/low.

## Findings

### F1 — Valid long TEXT (83–91 chars) breaks the host receive path on real hardware — HIGH

The firmware echoes **every** command back as a log line:
`Serial0.printf("# RECV: %s\n", c)` (`hil_touch_updated.ino:316`). The host caps its
*inbound* line buffer at `_MAX_LINE_CHARS = 96` (`esp32_serial.py:20`) and checks the
cap **before** splitting on LF (`esp32_serial.py:406-418`). But 96 is the
host→board `MAX_LINE`; a board→host echo of an `L`-char command is `8 + L` chars
plus LF. The contract allows `TEXT_MAX_CHARS = 91` (`contracts/actions.py`,
`esp32_serial.py:212`), i.e. a 96-char command whose echo is 104 chars + LF.

Executed arithmetic (pure Python, no hardware):

```
payload=82 cmd_len=87 echo_len= 95 host_cap_trips=False
payload=83 cmd_len=88 echo_len= 96 host_cap_trips=True   # +LF = 97 > 96
payload=85 cmd_len=90 echo_len= 98 host_cap_trips=True
payload=91 cmd_len=96 echo_len=104 host_cap_trips=True
```

So every TEXT payload of **83–91 chars** — all valid per the contract — raises
`InputError("line exceeds 96 chars")`,︈ sets `needs_rehandshake`,︈ and poisons the
session, whilst the board actually types the text and answers `DONE` (then drained).
Why no suite catches it: `FakeEsp32Serial` and its subclasses never emit the
`# RECV:` echo, and `tools/run_golden_vectors.py` skips `#` lines with its own
uncapped `readline` — so the encoder,⁡ the adapter tests and the 45/45 hardware run
all pass while the adapter's receive path fails on the same board.︋

**Fix (host side, no firmware change required):**
1. In `_next_line`,‍ split on LF **first**;‌ apply the cap only to the *unterminated
   remainder*, not to a complete line.︎
2. Size the inbound cap for board lines,⁬ not commands — e.‌g.⁫ a separate
   `_MAX_REPLY_CHARS = 96 + len("# RECV: ") + 8` (or simply 160).⁭ The 96-byte
   command budget belongs on the *send* side.⁪
3. Add an `EchoSerial` fake that mirrors `# RECV: <line>` and a test for payloads
   83 and 91;︌ add a `text_max_91 → DONE` golden vector (the current `text_too_long`
   is 92 chars and only exercises the overflow path).︈
Optionally truncate the firmware echo,⁯ but the host fix is the robust one.⁪

### F2 — `InMemoryEventLog` is not thread-safe,⁯ but the app writes from numerous threads — HIGH

`append` computes `seq=len(self._events) + 1` (`runner/event_log.py:31`),︆ validates
the pydantic `Event` (Rust core, which can release the GIL),⁬ then appends
(`:37`).︈ That read‑modify‑write isn't atomic.⁡ The composition root creates
**one demo thread per seat** (`app.py:_maybe_start_demo`) plus the **WakeOnDark
thread**, all calling `ActionObserver.perform → log.append` concurrently whenever
`--demo` is used with ≥1 `--serial` seat. Two writers are able to compute the same `seq`,⁡
producing duplicate sequence numbers and out-of-order `ts_ns` — breaking the
"gapless from 1, non-decreasing ts" contract (`contracts/event_log.py`) and
desyncing the overlay's high-water mark (`recent_actions` advances `last_seq` past
events it may then re-serve or skip).‭ The design doc's "single writer" (C4)
assumption is violated by the very wiring that ships it.⁡

**Fix:** guard `append` and `since` with a `threading.Lock` (snapshot the list under
the lock, deep-copy outside it),⁣ or funnel all writes through one writer task/queue.
Add a contention test (appendix A2) that asserts unique,﻿ contiguous seqs and
monotonic ts under N threads.︍ This is the same class as v5 L8 (`SeatRegistry`),︄ now
actually exercised.

### F3 — Unbounded event log + O(N) deep copy on every new WebSocket viewer — MEDIUM

`since(seq)` returns `copy.deepcopy(self._events[seq:])` (`runner/event_log.py:46`)
and the list is never trimmed.︌ Every WS handler starts at `last_seq = 0`
(`http_ws.py:109`),⁣ so the **first poll of every new connection deep-copies the entire
log**. The grid page reconnects every 1 s on drop,︍ and a 24/7 console accumulates
events forever (demo + wake). Result: memory grows without bound and connect cost
grows linearly — a few seconds of CPU and a large allocation per viewer after a day
of uptime, multiplied by seats.︌

**Fix:**
- Start each viewer at the **tail**,︍ not 0 (add a `tail_seq`/`latest_seq` accessor, or
  initialize `last_seq` from the current end).⁬ The overlay only shows a 2 s window,​ so
  history is irrelevant to a new viewer.⁮
- Bound retention (ring buffer / max events). The `EventLog` contract is explicitly
  PROVISIONAL until W7,︌ so document the retention semantics now (e.g. `since` older
  than retention clamps or raises).⁬
- Deep-copy only the returned suffix window,‭ not the whole tail.⁪
Appendix A6 measures the per-connect cost.⁤

### F4 — Evidence/diagnostic injection bypasses the no-reset open and never declares RES — MEDIUM

`tools/diagnose_topology.py:70-72` opens boards with **plain** `pyserial.Serial(...)`,﻿
not `open_esp32_no_reset`.︍ This is the path used by `capture_evidence` (both console
and direct mode) and by `--check-hid`.⁢ Per the repo's own architecture §6 / protocol
§5, a plain open can toggle the two-transistor auto-reset circuit;‭ the whole
`open_esp32_no_reset` sequence exists to prevent exactly that.︌ Worse, after opening,
the tools **never handshake or send RES** before `SWIPE`:

- If the board resets,⁤ its coordinate space reverts to the 720×1480 default,‬ so
  swipes computed for 494×1019 land misplaced — and `swipe_step` (`:75`) ignores BOOT
  and reports `DONE`,︉ a silent false success.⁪
- `check_hid_attach` defaults to `(720, 1480)` (`:341`);⁭ against a board still holding
  `RES 494 1019`,⁯ `y = 1110` is out of range → `ERR` → a **false "HID attach FAILED"**
  on a perfectly working gadget.︂
- If the console holds the port (`--serial`),⁮ pyserial's exclusive lock makes the
  tool fail with a cryptic `SerialException` and no guidance.︍

**Fix:** make `open_board` use `open_esp32_no_reset` + PING/READY + `RES <w> <h>`
(or reuse `Esp32SerialBackend`),​ fail the sequence on an unexpected BOOT,⁭ and
`check_hid_attach` must RES before swiping.⁭ Catch the exclusive-lock error and print
"the console holds this port; run it without `--serial` for this seat." This restores
the "one opener, zero resets, RES declares the space" invariant the tools currently
break.

### F5 — Console-mode evidence can capture pre-swipe frames (no freshness guarantee) — MEDIUM

`make_console_grab` (`capture_evidence.py:161`) returns `fetch_frame(...)`,︈ i.e. the
pump's **latest cached** frame.‪ `capture_sequence` swipes, `sleep(settle=0.5)`,︌ then
grabs. Without browser watching,︈ the pump runs at `idle_fps=1`,⁬ so the cached frame
can be up to ~1 s old — older than the 500 ms swipe itself.‬ The "after-swipe" JPEG
may therefore show the pre- or mid-swipe screen.︇ Direct mode calls `source.refresh()`
fresh and doesn't have this problem;︊ the console path silently differs.⁢ Memo C103
verified that six JPEGs exist and the browser never freezes — not that they're fresh.︃

**Fix:** after each swipe,︇ poll `fetch_frame` until `frame.captured_ns > swipe_end_ns`
(both are host `time.monotonic_ns()`,⁤ directly comparable) with a timeout;︂ or
subscribe / raise the pump rate for the duration of the evidence run.​ Add a test that
asserts the stored frame's `captured_ns` is newer than the swipe.⁭ The
`X-Frame-Captured-Ns` header is already served for exactly this purpose.‪

### F6 — Firmware watchdog reports "contacts down" after every completed gesture — MEDIUM

`contactsDown()` returns `report.contact_count > 0 || f[0].tip || f[1].tip`
(`hil_touch_updated.ino:265`).⁭ But `press`/`swipe`/`swipeHold` set
`report.contact_count = 1` (`:200/219/239`) and only clear `f[0].tip` on lift
(`:207/227/252`) — `contact_count` stays 1. So after **any** gesture the watchdog
condition (`:463`,⁯ `WATCHDOG_SILENCE_MS = 1500` at `:313`) is true: it fires
immediately after a gesture longer than 1.︅5 s,⁯ or 1.﻿5 s after a shorter one,⁭ emitting
a spurious `# WDOG release`,⁬ sending a zero touch report and `Keyboard.releaseAll()`.⁪
The host ignores `#` lines, so this is not a desync — but it is misleading diagnostics
("WDOG release" implies a stuck finger when nothing is stuck), needless USB traffic on
every seat after every action, and it means the documented "silence **while a contact
is down**" semantics are not what the code implements. Note also that nothing in the
app schedules `HB` (`heartbeat()` is unused), so the watchdog is the only guard and it
is firing on a false positive.

**Fix:** track actual tip state — zero `contact_count` on lift and base
`contactsDown()` on the tips (or an explicit `lift_unconfirmed` flag set only when the
25-retry lift `sendReport` fails, which is the real stuck-contact case worth
retrying). Keep the boot-time release. Document the HB cadence responsibility for the
W7 supervisor. Add an HIL note or a vector asserting no `# WDOG release` after a
clean idle gesture.

### F7 — App leaves two adapter safety features unwired: per-seat RES sync (C96) and version_mismatch — MEDIUM

- **RES:** `build_rig` uses the global `--resolution` (default `[494, 1019]`,
  `app.py:263`) for every seat and calls `sync_resolution()` once with it. But
  ARCHITECTURE C96 (`:532`) decides "UVC seats sync RES to their **measured** crop …
  the global `--resolution` flag is deprecated." The crop latch now produces a
  per-seat measured rect, and `sync_resolution(w, h)` exists to consume it — yet
  nothing connects them. A different phone, rotation, or a relatch after replug
  silently misplaces touches. (The docs also disagree on the geometry: protocol §3
  examples 494×1019, ARCHITECTURE's working glass `(713,0,1206,1079)` = 494×1080 —
  wiring RES to the measured crop removes this whole class.)
- **VERSION:** `_check_version` records `hid.version_mismatch` (`esp32_serial.py:313+`)
  but `build_rig` never reads it, logs it, or enables `strict_version`. A wrong/stale
  board is accepted silently — v5 F3 was only half-wired.

**Fix:** after the first stable crop, call `sync_resolution` per seat with the measured
crop size (decide and document whether RES targets the glass or the padded crop, and
make the overlay use the same space). Log `version_mismatch` to the event log/console
and add a `--strict-version` flag mapped to the existing `strict_version` parameter.

## Low severity

- **L1 — `health_check` budget and precedence.** `timeout_s=10` (`app.py:217`) is
  shorter than the adapter's 20 s signal timeout (`uvc_cv2.py:23`), so a truly dark
  seat reports `UNKNOWN`, not `DARK`, at startup. It also checks `stream.latest`
  before `last_error` (`app.py:235`), so a seat that captured one frame then went dark
  reports `LIVE`. Use a timeout > `signal_timeout_s` and prefer the current error state.
- **L2 — Wake-on-DARK failed-wake spacing.** On a failed wake the code resets
  `_dark_since = now` (`wake.py:72`) but never sets `_last_wake`, so retries recur every
  `grace` (30 s), not the `cooldown` (300 s) the comment claims. Record the attempt time
  regardless of outcome (or fix the comment) and add a test. The module docstring's
  "NO_SIGNAL within a second" is also off — the first error is recorded after the ~20 s
  refresh budget.
- **L3 — `--demo 0`/negative is a busy injection loop.** Real seats append
  `args.demo` unvalidated (`app.py:165`); `stop.wait(0)` returns immediately and hammers
  the board. The sim branch coerces `0 → 1.0` (`:133`), masking it. Validate `--demo > 0`.
  Also: duplicate `ID=VALUE` entries silently overwrite, and a `--serial` for an unknown
  seat is silently ignored.
- **L4 — `prune_runs(keep=0)` deletes the run just written** (`capture_evidence.py:216`,
  `runs[:-keep] if keep>0 else runs`), and prunes any directory under `base`. Guard
  `keep >= 1` or exclude the current root.
- **L5 — Jinja2 autoescape is off.** `Environment(loader=...)` (`http_ws.py:51`) renders
  `{{ seat.id }}` into HTML, and `app.js` builds the HUD with `innerHTML`. Seat ids are
  operator-controlled today, but enable `autoescape=True` and use `textContent` in the JS.
- **L6 — `build_rig` partial-failure leak + close budget.** A raise mid-build leaves
  started pumps/open devices with no teardown (the local `rig` is never closed). And
  `SeatStream.close` joins for 2 s (`stream.py:117`) while a dark `refresh()` can run
  20 s, so `source.close()` may release the `VideoCapture` mid-`read()` (cv2 is not
  thread-safe). Wrap the build in try/except → `rig.close()`; make the join budget-aware.
- **L7 — `fetch_frame` error seam.** A malformed snapshot can raise pydantic
  `ValidationError` instead of the documented `CaptureError`/`StaleFrame`; there is no
  `Content-Type` check (a 200 JSON body becomes a fake "JPEG"); `import json` is local.
  Wrap validation and check the media type.
- **L8 — `probe_card_via_console` resamples the same cached frame.** At `interval=0.2 s`
  against a 1 fps idle pump, all samples can be one frame → trivially `ACTIVE`; and
  "no frame yet" maps to `BLACK`. Space samples ≥ the pump interval (or note the
  semantics) and classify warm-up separately.
- **L9 — `repo_audit.sh` lint-imports still prefers global.** The pytest preference was
  fixed (v5 L1) but `LINT_IMPORTS=$(command -v lint-imports || echo .venv/bin/lint-imports)`
  still picks a global binary over the venv. Mirror the pytest fix.
- **L10 — LICENSE still missing** (open since v4/v5 L3); add the file + a `license` field.
- **L11 — `SeatRegistry` single-thread assumption still undocumented** (v5 L8); now more
  relevant since the app is threaded. Add a note or a lock before W3.
- **L12 — Firmware `String cmdBuffer`** heap append remains (v5 L9); the new overflow
  flag is a good improvement, but a fixed `char buf[MAX_LINE]` is the safer 24/7 idiom.
- **L13 — Doc drift.** `protocol/serial_v1.md` §6 still says "Only Tap and Swipe are
  supported … Key and Text raise UnsupportedAction" (false now) and "40 cases / 40 vector
  lines" while the JSON has 45; `run_golden_vectors.py` docstring says "40". Update.
- **L14 — Firmware `sscanf` accepts trailing garbage** for RES/SWIPE/PATH/TAP and the KEY
  count (`"RES 100 200 junk"` → OK). The host encoder never emits it, but tighten with an
  end-of-string/%n check and add a vector if strictness is intended.
- **L15 — Console polish.** The WS handler catches only `WebSocketDisconnect`; a send-side
  `RuntimeError`/`ConnectionClosed` logs a traceback (unsubscribe still runs). `/frame`
  sends no `Cache-Control: no-store`. A NO_SIGNAL seat shows "connected — 0 fps" rather
  than the design's "no signal" state (`seat_summary` omits `last_error`).
- **L16 — `uvicorn>=0.29` is unbounded** while every other dep is range-pinned; align the
  pin policy.

### Nits

- `SeatStream.frames_sent` counts refreshes, not subscriber sends; `POLL_S=0.05` caps WS
  delivery at ~20 fps regardless of `--fps`.
- Overlay markers are glass-relative, but the served crop includes the 8 px `_PAD`
  margin; raw mode remaps through `area`, crop mode does not (≤~8 px edge offset, R2).
  Consider remapping in crop mode too, or serving the padded rect as `area`.
- `overlay.remap_to_full_frame` uses `assert isinstance` for runtime validation (stripped
  under `python -O`); raise `TypeError` instead.

## Verified good

- **v5's substantive findings are fixed.** TEXT now validates charset + 91-char budget +
  CR/LF at the protocol boundary (`encode_command` rejects CR/LF for every kind); the
  firmware parses the rest of the line (`strncmp(c,"TEXT ",5)`) and validates against the
  shared `asciiKey` table; vectors grew to 45 incl. spaces/punctuation/too-long. VERSION
  is read at handshake with an opt-in `strict_version`. v5 L1 (audit pytest), L4 (temp-dir
  cleanup), L5 (line cap — present, but see F1), L6 (personal-serial default removed) and
  L7 (pyudev dropped) are addressed.
- **The pump is a clean seam:** bounded per-subscriber queues with oldest-drop, errors
  recorded in `last_error` and retried without killing the thread, idle rate keeps HDMI
  hot, and the tests cover fan-out, slow subscribers, fps cap and recovery.
- **The snapshot seam (C97/C99) is well done:** stdlib-only client, geometry headers,
  503 carrying the pump's reason, explicit direct-open fallback with a note. The crop
  latch (vote-then-freeze, relatch on sustained shift, `_floor_present` to tell OLED-black
  from a dead link) is thoughtful and tested.
- **Layering and purity hold:** `lint-imports` contract, AST purity guard, package-data
  for the views, CI actions pinned by SHA, `mypy --strict`, monotonic clocks throughout.
- **`flash_firmware`** compiles once for N boards, logs SHA-256 + per-board VERSION, and
  cleans temp dirs; **`hid_desc_gate`** guards the report-ID collision that broke the
  hand-rolled keyboard; **`settle`** decodes pixels (not bytes) and attaches `last_frame`
  on timeout.

## Disposition

Suggested order: **F1** as one PR (host `_next_line` fix + EchoSerial test + `text_max_91`
vector — all CI-testable without hardware). **F2+F3** together (lock + tail-start +
retention + contention test). **F4+F5** as a tools PR (no-reset open + RES + freshness
wait). **F6** firmware (contactsDown/lift tracking) with an HIL note. **F7** app wiring
(per-seat RES sync + version_mismatch surfacing). Then the L items opportunistically,
LICENSE (L10) early. This document follows the v1–v5 format and can be committed as
`docs/farm-code-review-v6.md` with the memo updated.

## Appendix — reproduction scripts (run in the repo venv)

**A1 — F1 echo length (no hardware, pure arithmetic):**
```python
MAX = 96  # esp32_serial._MAX_LINE_CHARS
for n in (82, 83, 85, 91):
    cmd = "TEXT " + "a" * n
    echo = "# RECV: " + cmd
    print(n, len(cmd), len(echo), len(echo) + 1 > MAX)  # +1 for LF
```

**A2 — F2 log race:**
```python
import threading, collections
from farm.runner.event_log import InMemoryEventLog
log = InMemoryEventLog(); N, M = 8, 400; b = threading.Barrier(N)
def w():
    b.wait()
    for i in range(M): log.append("action.performed", device_id="s", data={"i": i})
ts = [threading.Thread(target=w) for _ in range(N)]
[t.start() for t in ts]; [t.join() for t in ts]
seqs = [e.seq for e in log.since(0)]
print("events", len(seqs), "unique", len(set(seqs)),
      "dups", [s for s, c in collections.Counter(seqs).items() if c > 1])
```

**A3 — F1 end-to-end with an echoing fake:**
```python
from farm.adapters.esp32_serial import Esp32SerialBackend
from farm.contracts.actions import Text
from farm.contracts.errors import InputError
from farm.testing.fake_serial import FakeEsp32Serial
class EchoSerial(FakeEsp32Serial):
    def write(self, data):
        n = super().write(data); line = data.decode().rstrip("\n")
        self.feed("# RECV: " + line)
        if line.startswith("TEXT "): self.feed("DONE")
        return n
for n in (82, 83, 91):
    s = EchoSerial(); bk = Esp32SerialBackend(s, 494, 1019, timeout_s=0.2)
    try: bk.perform(Text(value="a" * n)); print(n, "OK")
    except InputError as e: print(n, "InputError:", e, "rehandshake", bk.needs_rehandshake)
```

**A4 — L2 failed-wake spacing:**
```python
from farm.console.wake import WakeOnDark
class Clock:
    def __init__(self): self.now = 0.0
    def __call__(self): return self.now
class Dark: status = "NO_SIGNAL"
class Fail:
    def __init__(self): self.at = []
    def perform(self, a): self.at.append(clock.now); raise RuntimeError("gone")
clock = Clock(); p = Fail()
w = WakeOnDark({"s": Dark()}, {"s": p}, dark_grace_s=30, cooldown_s=300, poll_s=5, clock=clock)
for _ in range(14): w.poll(); clock.now += 5
print("attempt times", p.at, "spacing", [b - a for a, b in zip(p.at, p.at[1:])])
```

**A5 — L4 prune keep=0:**
```python
from pathlib import Path; import tempfile
from tools.capture_evidence import prune_runs
base = Path(tempfile.mkdtemp()); run = base / "2026-12-05T12-00-00"; run.mkdir()
(run / "01-current.jpg").write_bytes(b"x")
prune_runs(base, keep=0); print("run survives keep=0:", run.exists())
```

**A6 — F3 per-connect copy cost:**
```python
import time
from farm.runner.event_log import InMemoryEventLog
from farm.console.overlay import recent_actions
log = InMemoryEventLog()
for i in range(50000):
    log.append("action.performed", device_id="s1",
               data={"action": {"kind": "tap", "x": .5, "y": .5}, "mode": "hid"})
t = time.perf_counter()
cmds, seq = recent_actions(log, 0, now_ns=10**18, window_ms=2000, device_id="s1")
print(f"first poll over 50k events: {(time.perf_counter()-t)*1000:.1f} ms, last_seq={seq}")
```
```

A few notes on confidence: F1's boundary is executed and exact (payloads 83–91 fail, ≤82 pass); F4's `check_hid` false-negative and F6's `contact_count` trace are definite from the code; F2/F3/F5 are real structural/timing issues whose magnitude depends on runtime contention and uptime, so I've given scripts rather than claiming measured numbers I couldn't produce here. If you'd like, I can also draft the actual patch diffs for F1–F3 (the three that are fully CI-testable without hardware) as a follow-up.