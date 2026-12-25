# Hardware diagnostics runbook

Commands and fixes from bringing the two-seat test stand up. Keep this next to
`ARCHITECTURE.md`; the hardware facts live there, the operational fixes live here.

## Essential commands

```bash
# One authoritative check: boards, cards, signal, crop, topology changes.
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/diagnose_topology.py

# Same, with a baseline snapshot (created on first run, compared on later runs).
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/diagnose_topology.py --snapshot var/topology.json

# Deliberately reset any board that does not answer PING, then re-PING and re-send RES.
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/diagnose_topology.py --recover --resolution 494 1019

# Prove both boards' HID gadgets reach a phone: swipe up then swipe down on each.
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/diagnose_topology.py --check-hid --resolution 494 1019

# Live HDMI preview, one card at a time.
ffplay -f v4l2 -input_format mjpeg -video_size 1920x1080 -i /dev/video0
ffplay -f v4l2 -input_format mjpeg -video_size 1920x1080 -i /dev/video4

# Both streams at once (two windows; the shell waits for both to close).
ffplay -f v4l2 -input_format mjpeg -video_size 1920x1080 -i /dev/video0 & ffplay -f v4l2 -input_format mjpeg -video_size 1920x1080 -i /dev/video4 & wait

# Single-shot frame from a card.
ffmpeg -hide_banner -loglevel error -f v4l2 -input_format mjpeg -video_size 1920x1080 -i /dev/video0 -frames:v 1 -y var/card.jpg

# Rig doctor: card table (pin -> node -> seat) + one verdict + one fix.  --json for machine output.
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/rig_doctor.py --seats-file seats/rig.yaml
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/rig_doctor.py --seats-file seats/rig.yaml --json

# Dry-run / apply a pin rewrite when a single card moved to a new USB port.
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/rig_doctor.py --repin --seats-file seats/rig.yaml
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/rig_doctor.py --repin --apply --seats-file seats/rig.yaml

# One watchdog tick (what the systemd timer runs every minute).
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/rig_watch.py --seats-file seats/rig.yaml

# Individual probes.
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/probe_esp32.py
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/probe_capture.py

# Three screenshots per paired device: shade closed → open → closed.
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/capture_evidence.py --evidence evidence --resolution 494 1019 --settle 1.0 --between 0.8 --drain 5
# Override the board↔card pairing if the wiring changed:
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/capture_evidence.py --map 5C63001367=<card-by-path> --map 5C63002523=<card-by-path>
# Or capture evidence from inside the full diagnostic:
cd /home/agent-smith/Documents/farm && .venv/bin/python tools/diagnose_topology.py --evidence var/evidence --resolution 494 1019
```

`diagnose_topology.py` exits 0 only when every discovered board answers READY and
every discovered card has a stable active-area crop. With `--snapshot`, a previously
known device that disappears makes it exit 1; the baseline is not overwritten while
something is missing, so the failure stays visible until acknowledged. `--check-hid`
is opt-in because it injects a 500 ms swipe up then a 500 ms swipe down per board;
`DONE` for both means the HID gadget reaches a phone, `ERR usb send failed` means it
does not. The vertical pair also exercises movement and can wake a sleeping screen —
it brought the second seat back to ACTIVE during bring-up. `--recover` resets a
hung board and re-sends `RES` when `--resolution` is supplied — without it the caller
must re-sync the coordinate space before injecting touch.

## Rig doctor and the watchdog

`tools/rig_doctor.py` is the one-verdict diagnostic built after the December
controller-death and renumbering incidents. It prints the card table first
(node, by-path pin, seat, missing pins), then a single verdict and the one
fix. Layers in order: `CONTROLLER_DEAD` → `CARD_GONE` / `PIN_STALE_*` →
`NODE_BUSY` → `CONSOLE_DOWN` → `NO_SIGNAL` → `FROZEN` → `POWER_RISK`
(advisory); first failed layer wins. Verdicts are hypotheses until directly
observed — for `NO_SIGNAL` look at the phone screen first, then `ffplay` the
listed node, and only then touch the cable. Exit 0 only for `ALL_OK` and
`POWER_RISK`.

- `--repin` dry-runs a pin rewrite; `--repin --apply` writes it only when
  exactly one stale pin matches exactly one unmatched card. Anything else is
  `ambiguous` (identify seats by wallpaper, edit `seats/rig.yaml` by hand).
- `--json` prints one machine-readable line for the watchdog.
- `tools/rig_watch.py` is one watchdog tick, run every minute by
  `ops/systemd/farm-rig-doctor.timer`: it writes `var/rig-status.json` each
  tick, appends `var/log/rig-doctor.jsonl` only when verdict or detail
  changes, and tries `notify-send` when entering a non-`ALL_OK` verdict.
  Enable once on the host:
  ```bash
  sudo cp ops/systemd/farm-rig-doctor.service ops/systemd/farm-rig-doctor.timer /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable --now farm-rig-doctor.timer
  ```
  It only reads sysfs/kernel log and the console HTTP API — it never touches
  phones.

**Console service**: `ops/systemd/farm-console.service` runs the console at
boot (`farm.app --port 8000 --raw --seats-file seats/rig.yaml`, user
`agent-smith`, `Restart=on-failure`, output appended to
`var/log/console-current.log`). Enable once after stopping any manual console
on port 8000:
  ```bash
  fuser -k 8000/tcp   # if a manual console is running
  sudo cp ops/systemd/farm-console.service /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable --now farm-console.service
  systemctl status farm-console.service
  ```
  With the console service plus the rig-doctor timer, a reboot leaves the
  console running and the watchdog alerting if anything is wrong.

**End-to-end flow**: `tools/e2e_flow.py --seat seat2 --app facebook` does
Home -> drawer swipe -> find enrolled icon -> tap -> verify `changed` ->
park Home; receipts append to `var/log/receipts/e2e_<seat>_<app>.jsonl`.
No blind taps: a resolver miss stops the flow and parks Home. Proven live
on both seats (seat-2 0.9999, seat-1 0.9867, both changed on first try).

**Seat tool**: `tools/seat_ctl.py --seat seat1 tap 540 1110` (display
pixels 1080x2220) or `tap-full 960 540` (full-frame pixels mapped through
the fresh frame's `X-Frame-Area`), plus `swipe ...` and `key HOME|BACK|ENTER|DEL`.
It fetches a fresh console frame first, requires the console up, then opens
the seat's board from `rig.yaml` and re-handshakes/re-sends RES. `--dry-run`
shows the normalized action without touching the board; `--verify-change`
fails if the frame did not change after the action.

**Recognition seam**: `farm.vision.recognition.Recognition` is the one
caller-facing recognition interface — `resolve(Target, FrameImage)` where
Target is `TemplateTarget` (enrolled OpenCV template, local/fast),
`TextTarget` (OCR), `FeatureTarget`, `ColorTarget`, or `AllOfTarget`/`AnyOfTarget`
composites (Maa subprocess via `MaaProcessEngine.from_repo_root(root)`). Returns
`Detection` (full-frame box, score, text/label, engine, latency) or `[]` on a
clean miss. `FrameImage` decodes once to BGR + gray (`from_gray_or_view` uses
the snapshot's own JPEG when present so color/OCR see real pixels). Callers:
`RecognitionResolver` (any target as a `run_flow` resolver; metadata flows into
receipts), `TemplateResolver` compatibility name, `expect_target`/
`expect_target_absent`, `expect_present`/`expect_absent`, `closed_tap`. Own
the subprocess lifecycle and always `recognition.close()` (see
`tools/e2e_flow.py --text`). For Russian/Cyrillic UIs, `TextTarget` takes
`model="ru"` (PP-OCRv5 Cyrillic in `var/maa/bundle_v6/model/ocr/ru`); Cyrillic
queries route to `ru` automatically — use explicit `model="ru"` for
Latin/regex full-screen scans of Russian screens (`TextTarget(".", mode="regex",
model="ru")`).

**OCR text flow example**: `.venv/bin/python tools/e2e_flow.py --seat seat2
--text "Tap for weather info" --settle 4 --tries 1` — Home -> poll OCR target
-> `run_flow` tap + changed proof (receipt includes text/engine/latency) ->
park Home; closes Maa process. Live-proven on both seats (seat-2 weather
0.9994, seat-1 "East London" 0.9997).

**Tutu quote smoke**: `.venv/bin/python tools/tutu_quote.py --seat seat2
--origin MOW --destination AYT --date 2027-03-12 --direct` launches Tutu from
the Home drawer, waits for its search form, runs `TutuQuoteSource` behind the
generic `AppSession` seam with forbidden fare/payment guards, prints normalized
offers + coverage and appends `var/log/receipts/tutu_quote_<seat>_<date>.jsonl`
plus action receipts in `tutu_session_<seat>_<date>.jsonl`, then parks Home.
`--already-open` skips launch when the search form is already visible. Never
books or pays; fare/payment screens fail closed. Live-proven on seat-2 for
12 Mar 2027 MOW→AYT direct (Pegasus 14,623 RUB), parked Home.

**Pegasus quote smoke**: `.venv/bin/python tools/pegasus_quote.py --seat seat2
--origin MOW --destination AYT --date 2027-02-15 --direct` launches Pegasus
guest mode from the Home drawer, dismisses launch promo modals, normalizes the
Home scroll / recovers from known results, calendar or route screens, runs
`PegasusQuoteSource` behind `AppSession` with forbidden booking/payment guards,
prints normalized offers + coverage and appends receipts
(`var/log/receipts/pegasus_quote_<seat>_<date>.jsonl` plus action receipts in
`pegasus_session_<seat>_<date>.jsonl`), then parks Home via two separated HOME
presses. Never signs in, books or pays. Before querying, `PegasusQuoteSource`
ensures the app preferences are English language + EUR currency through
More → Settings (idempotent when already set); the parser accepts EUR/€ prefix
or suffix prices (and EUR/TRY/USD variants). Live-proven on seat-2 for 15 Feb
2027 MOW→AYT direct (two Pegasus 6,948 offers, 04:10→08:45 and 15:20→19:55),
parked Home; seat-2 app Settings verified `Language Selection: English`,
`Currency: EUR`.

**Wizz Air quote smoke**: `.venv/bin/python tools/wizzair_quote.py --seat seat2
--origin TLL --destination WAW --date 2027-01-15 --direct` launches Wizz Air
from the Home drawer, dismisses first-run cookie/location dialogs, recovers to
the Flights search form, runs `WizzAirQuoteSource` behind `AppSession` with
forbidden booking/payment guards, prints normalized offers + coverage and
appends receipts (`var/log/receipts/wizzair_quote_<seat>_<date>.jsonl` plus
action receipts in `wizzair_session_<seat>_<date>.jsonl`), then parks Home.
Wizz Air's route picker is searchable, its calendar shows availability rather
than prices, and result cards show `HH:MM-HH:MM`, travel time and `from N EUR`;
the MVP supports Wizz's Tallinn network (TLL plus TIA/BOJ/BUD/FCO/ROM/VCE/VNO/
GDN/KRK/WAW/LTN/LON). Never signs in, books or pays. Live-proven on seat-2 for
TLL→WAW one-way: 15 Jan 2027 09:45→10:25 €23.39 and 12 Feb 2027 09:45→10:25
€69.99 (both basic fare, no checked bag), parked Home verified. Moscow is not
a Wizz Air origin/destination (no route result). Recovery was live-tested from
route-picker, date-picker, results and prefilled-form states; grey calendar
dates fail cleanly (`WizzAirAutomationError`), and the same query was live-proven
on seat-1 (including first-run location permission deny).

**Tutu fare-calendar scan**: `.venv/bin/python tools/tutu_calendar.py --seat
seat2 --origin MOW --destination HEL --start 2027-01-01 --end 2027-02-28`
launches Tutu, picks one-way directed route, scrolls the date-picker grids,
parses visible day/price cells into append-only `calendar_price_observations`
in `var/travel.db` (schema v2), and exports Markdown + CSV under
`var/calendars/`. Unavailable cells are distinct from failed/not-seen dates.
Live-proven: initial seat-2 `MOW→HEL` pilot (12 observed, 47 unavailable,
1m34s) and seat-1 `HEL→MOW` pilot (14 observed, 45 unavailable, 1m51s),
both seats verified Home. After
the C189 performance pass, seat-2 `MOW→HEL` runs in 1m16.7s with two
consecutive scans producing identical observations (10 observed, 49
unavailable at that time; Tutu market prices refreshed between pilots).

**Tutu calendar verification**: `.venv/bin/python tools/tutu_calendar_verify.py
--seat seat2 --origin MOW --destination EVN --start 2027-01-15 --end
2027-01-17 --retries 1` reads the latest calendar observations from
`var/travel.db`, verifies observed dates with real one-way searches
(`--all` includes unavailable/failed dates), appends linked
`calendar_verifications` rows (including failed attempts), reuses the open
route/date picker between dates, and refreshes Markdown + CSV with verified
prices, deltas, flight summaries and both timestamps. Tutu scope is limited
to direct `MOW/LED ↔ Armenia/Turkey` markets (`EVN`, `IST`, `SAW`, `AYT`).
Live-proven on seat-2: `MOW→EVN` Jan 15–17 verified 2/2 observed dates in
1m27.94s (~44s/day with reused route), both linked offers 8,827 ₽ VKO→EVN
direct; seat-2 verified Home afterwards.

**Vision/AppSession timing tools**: `AppSession.snapshot(display_region=...)`
OCRs only a phone-display ROI (Maa returns full-frame boxes). On a live Tutu
frame, full-screen OCR measured 3.66–4.17s vs 0.14s for a header ROI (~26×)
and 1.18s for a month ROI (~3.1×). `wait_settled()` checks cheap frame
signatures instead of sleeping blindly; `wait_for(settle_first=True)` waits
for a stable frame before OCR; `tap_text(snapshot=...)` and
`guard_snapshot=` reuse the latest verified snapshot instead of running
redundant OCR. Seat-2 Tutu one-day quote time measured 1m18.8s vs 1m43.9s
baseline (24.2% faster). Calendar prices are displayed "from" fares, not
verified checkout quotes; always verify cheapest dates with a real one-way
search.

**Seat visual identity (HDMI-only)**: `rig.yaml` carries an optional
`visual_id` per seat — expected dominant screen hue (circular mean over
saturated phone pixels, OpenCV 0..179), tolerance and minimum saturation
fraction. `rig_doctor` measures it from the current HDMI frame and reports
`IDENTITY_MISMATCH` when a seat shows the other phone's wallpaper (e.g.
seat-1 hue ~11 orange vs seat-2 ~159 dark red), which catches crossed HDMI
cables on boot, after recovery and on every watchdog tick. Unmeasurable
frames (app open, dark, unsupported) are unknown — fail-open; ADB is only a
confirmation fallback when the screen cannot answer.

**USB autosuspend**: the NEC USB3 controller died on 2026-12-13 (xHCI host
controller not responding). The kernel parameter `usbcore.autosuspend=-1` is
set in GRUB (`/etc/default/grub`, `update-grub`); per-device
`autosuspend_delay_ms` reads `-1000` (disabled). The old udev rule did not
stick across reboots — the kernel parameter is the durable fix. `POWER_RISK`
fires only when `power/control=auto` **and** the per-device delay is positive.

## Symptom → cause → fix

| Symptom | Cause | Fix |
|---|---|---|
| Card shows **colour bars** | No HDMI source at all | Check that phone is on, unlocked, mirroring; check cable and hub port |
| Card shows **solid black** | HDMI linked but phone screen off/locked | Wake/unlock; enable stay-awake (D-4 means no power control) |
| `cannot open /dev/videoN`, OpenCV warning `backend is generally available but can't be used to capture by name` | Another process holds the card (ffplay or a probe) | Close the other process, e.g. `pkill -f 'ffplay -f v4l2'`, then retry |
| Card appears after ~4 s of bars and ~2 s of black | Normal HDMI lock delay | Already handled: `refresh()` retries up to 20 s |
| Crop differs by a few pixels between runs | Normal jitter | Already handled: coverage-based detection + `stable_area()` |
| Board answers **no PING at all** but its USB bridge exists | Firmware hang (observed on `5C63002523`) | Run `diagnose_topology.py --recover`, or power-cycle the board. It then prints `BOOT touch-fw-2` and answers READY |
| Unexpected `BOOT` banner during a session | Board reset | Re-handshake and re-send `RES`; firmware resets its coordinate space |
| `ttyACM0` / `ttyACM1` swapped after replug | Kernel numbering is not stable | Always use `/dev/serial/by-id/...` from discovery |
| by-path changed (`usb-0:1.3.1.1` → `.2` etc.) | Card moved to another physical port | Run `rig_doctor.py --repin --apply` (single card) or fix the cabling; use `--snapshot` to see added/removed ids |
| `ERR usb send failed` on TAP | Board's HID gadget not attached to a phone | Check the phone-side USB connection, not the host serial |
| Two capture cards failing together | Shared host controller / hub bandwidth (R8) | Put each card on its own USB controller and use powered hubs; both cards currently work simultaneously after external hub power |

## Hard-won rules

- Never open the ESP32 serial port with default pyserial settings — DTR/RTS can
  reset the chip and detach its HID gadget from the phone. Use `open_esp32_no_reset()`.
- A **deliberate** reset is acceptable only as explicit recovery (`--recover`),
  never during normal session startup.
- Never hardcode `/dev/videoN`; on this host `/dev/video2` is the webcam. Use
  by-path discovery, which also skips metadata nodes.
- Do not run ffplay and a probe on the same card at once — one V4L2 node allows
  one opener.
- The second card was unstable until its USB hubs got external power; after that
  both cards streamed simultaneously without conflict. Concurrent capture was
  **not** the cause of the colour bars.
- Typing into a freshly focused field loses the first keystrokes (up to most of
  the string) while the IME/input connection establishes. Always focus, settle
  ~1.5 s or verify the cursor, then `TEXT` — see "Typing into a text field"
  below.
- Setup steps may only use actuators that are already proven — never navigate
  with the thing under test. To reach a known screen, use only actions whose
  effect was already seen on that seat (today: the calibrated nav-bar taps, each
  followed by a screenshot confirming the result). Do not use a `KEY`, `TEXT`,
  swipe or macro to get into position while that same feature is what the
  experiment is verifying. Precedent: `KEY HOME` sent to reach Home moved one
  phone to its app home and left the other in search results (`DONE` on both) —
  the setup silently became a second, uncontrolled experiment. `DONE` means the
  board transmitted; whether the phone obeyed depends on hidden state. If a
  step's purpose is setting up, its tools come from the proven list; if its
  purpose is testing, capture the result and expect it to fail.
- To go back, use the nav-bar Back tap (`TAP 380 990` under `RES 494 1019`),
  never `KEY BACK`: on 4 December the tap popped history (`"weather Tallinnhi"`
  → `"weather Tallinn"`) on seat 2 while `KEY BACK` answered `DONE` three times
  with zero visible change. Consumer AC Back (0x224) is evidently not identical
  to the system's back action on this launcher; the key stays a feature under
  test.
- In any unclear situation the default recovery is: nav-Home tap, a short wait
  for the whole hardware path to warm up (HDMI re-lock, capture pipeline
  settle, phone display pipeline), then a screenshot to confirm — only then
  proceed. Capturing immediately after a state change risks a stale or
  not-yet-locked frame, the same class of false signal as pre-lock colour bars.

## Screenshot evidence

`tools/capture_evidence.py` writes a timestamped folder under `evidence/`
(gitignored). Each **device** — one ESP32 board paired with one capture
card — gets one folder containing the three states in sequence:

```
evidence/<timestamp>/
  README.txt, manifest.json
  device-<board-serial>--card-<vendor>-<product>-<usb-port>/
    01-current.jpg
    02-after-swipe-1.jpg
    03-after-swipe-2.jpg
```

### Why this layout

The earlier version scattered screenshots across `before/`, `up/` and `down/`
folders and captured every card for every board. That made it hard to answer the
simple question: "what did this one phone screen do when I swiped its board?"
The device folder keeps the complete before/after/after sequence together, with
file names that say exactly which moment they show.

Folder names use stable hardware identities, never `/dev/videoN` — those numbers
swap between cards after a replug. The board serial comes from by-id, the card
part comes from vendor:product + by-path, so a moved card gets a different folder
and the change is visible.

### How the pairing is decided

Frame differencing was tried first and rejected: during bring-up one board's
swipe produced a 50.15 mean grey change on a card, while another board produced
0.00 on both — a swipe can legitimately change nothing visible, so a diff is not
an authority. The pairing is therefore **explicit**, taken from the experiments
repo `hil-rig/devices/rig-*.yaml`:

```
5C63001367 -> pci-0000:00:1d.0-usb-0:1.3.1.1:1.0  (/dev/video4)
5C63002523 -> pci-0000:0a:00.0-usb-0:1:1.0        (/dev/video0)

These were re-verified on 1 December 2026 after the rig was re-cabled. The previous
map had the boards swapped and an obsolete port path. The verification used a
**causal** test, not a static frame diff: a long swipe was injected from one board
while both cards were captured; the card that changed (61.1 or 67.45 mean grey
difference, ~0 on the other card) showed the app drawer. Re-run this test whenever
cables move. `/dev/videoN` numbers are never identities and can swap again.
```

These are the tool defaults. `--map SERIAL=CARD_KEY` overrides them when the
wiring changes; `CARD_KEY` can be a full by-path/by-id or a unique fragment.
`README.txt` and `manifest.json` record the mapping actually used. `--keep N`
(default 5) prunes old runs.

### Idea behind the code

The frame writer depends only on the `Frame` contract (`Frame.data`) and the
swipes use the canonical `Swipe` model. When the ADB path is built later, an ADB
`CaptureSource` and `InputBackend` plug into the same runner — the folder layout,
naming and three-state sequence do not change. Only the source/binding code is
new, exactly as the LGPL and seam decisions require.

### Why the three frames were identical, and the fix

Two causes were found, both in the capture path, not in HID:

1. OpenCV buffers frames. `read()` could return an image captured **before**
   the swipe, so all three screenshots were byte-identical. `refresh()` now
   discards `drain - 1` stale frames before storing the newest one; `--drain`
   defaults to 3 and 5 works well on this host.
2. The starting screen may not be what the previous run left. The sequence now
   begins with a mid-screen swipe, then reverses it, then repeats it. On this
   launcher that pair toggles the **app drawer**, so the frames are home screen →
   app drawer → home screen. This is *not* the notification shade — that needs a
   swipe from the top edge (y≈30→900) and was a separate live test.

Verified live: the app-drawer frame differs from the home-screen frames by
about 67 (board `5C63001367`) and 61 (board `5C63002523`) mean grey levels.

### Key ideas, findings and traps

This was a long debugging session. The traps were mostly about *false signals* —
measurements that looked like answers but were not.

| Trap | What it looked like | What was actually true |
|---|---|---|
| `DONE` from firmware means the phone acted | Every swipe returned `DONE`, so the evidence should show a change | `DONE` only means the ESP32 sent a HID report. The phone's reaction is a separate fact and must be observed on the screen |
| Identical screenshots mean the gesture failed | All three files byte-identical, so we tried new gestures, longer waits and `RES` sync | HID was working (a top-edge swipe visibly pulled down the notification shade; the evidence pair toggles the app drawer). OpenCV's `read()` was returning a frame buffered *before* the swipe |
| Waiting longer fixes stale frames | 1–2 s waits made no difference | The buffer still held old frames. The fix was to *discard* `drain - 1` frames, not to wait more |
| A fresh capture per screenshot is cleaner | Each state opened a new `UvcCaptureSource`; timing was hidden inside `start()` (2 s settle + 15 warm-up frames) | Re-opening made timing uncontrolled. One source stays open per device; explicit `settle`/`between` waits govern the sequence |
| The first frame is a neutral baseline | `01-current.jpg` could show whatever the previous run left on screen | The sequence must establish a known state: first swipe, reverse, repeat — and the writer must not *name* the state without looking at the image |
| Frame diff can pair boards with cards | A 50.15 diff on one card suggested a pairing; 0.00 on both suggested none | A swipe can legitimately produce no visible change. Pairing is explicit from `hil-rig/devices/rig-*.yaml`, not inferred from pixels |
| `/dev/videoN` identifies a card | The experiments hardcoded `/dev/video2` | On this host `/dev/video2` is the webcam; the card was `/dev/video0`. Nodes swap after replug. Use by-path/by-id identities |
| Two capture cards cannot run together | One card failed to open while another tool held the device | Concurrent capture works; the failure was a busy V4L2 node (ffplay). One opener per node, plus external hub power |
| A visual glance is enough to compare frames | Frames "looked the same" | Compare SHA-256 hashes and mean grey difference. Identical hashes prove the capture is stale, not that the UI is static |
| A large diff identifies the UI element that changed | A 67-level diff was labelled "notification shade" | The images showed home screen → app drawer → home screen. A diff proves *something* changed, not *what*. Always open the frame before naming the state |

Key ideas that came out of it:

1. **Separate the three claims**: report sent (`DONE`), phone reacted (watch it), frame captured (hash/diff). Never infer one from another.
2. **A V4L2 capture source is a buffer, not a snapshot.** `VideoCapture.read()`
   can return an older buffered frame, so drain stale frames before storing one.
3. **Establish initial state before evidence.** "Current" must mean a defined state, not whatever was left behind.
4. **Use stable identifiers everywhere** — board serial and card by-path — in folder names, manifests and pairings.
5. **Keep contract-only code in the evidence path** so the future ADB screencap implementation is a drop-in, not a rewrite.

## Milestone tag: `w2-pipeline-ready`

The git tag `w2-pipeline-ready` marks this verified state of the test stand:

- contracts, registry, serial protocol v1, no-reset ESP32 adapter, stable
  hardware discovery, UVC capture adapter and fake-serial tests;
- `diagnose_topology.py` with expected-topology enforcement, `--recover`,
  `--check-hid` and `--evidence`;
- evidence capture with explicit board↔card pairing and three frames per device;
- 495 green tests, mypy strict, ruff, lint-imports and a clean repo audit;
- memo V1.37, change log through C61.

It is an annotated tag, so `git show w2-pipeline-ready` records why it exists.
To roll back to this exact state:

```bash
git fetch --tags
git checkout w2-pipeline-ready
```

That produces a detached HEAD. To work from it, create a branch:

```bash
git switch -c work-from-w2-pipeline w2-pipeline-ready
```

## Flashing firmware (N-board)

`arduino-cli` is installed user-local at `~/.local/bin/arduino-cli`, with the
Espressif core `esp32:esp32` 3.3.12 and FQBN `esp32:esp32:esp32s3`. The firmware
source of truth is `firmware/esp32_seat/hil_touch_updated.ino`.

```bash
# Compile once and flash every discovered board, verifying each with PING.
.venv/bin/python tools/flash_firmware.py --all --log var/flash.jsonl

# Flash only named seats, in the order given.
.venv/bin/python tools/flash_firmware.py --serial 5C63001367 --serial 5C63002523
```

The tool never uses a `/dev/ttyACM` number: each port comes from `enumerate_esp32()`
and is the board's by-id symlink. Uploads and verifications are sequential, one
board at a time. Each run appends a JSONL record with the binary SHA-256, board
serial, by-id port and per-board result — the first durable log of a flash event.

The first real flashes happened on 1 December 2026: both seats were flashed with
`touch-fw-3`, each reported `upload=OK verify=OK`, and a JSONL record with the binary
SHA-256 was appended. The SHA-256 identifies the exact uploaded artifact; it changes
between builds because ESP-IDF embeds a build digest, so it is not a source-version ID.
Use the board's `VERSION` reply for that.

## Golden vectors against a real board

The 33 protocol cases are driven against the firmware by:

```bash
.venv/bin/python tools/run_golden_vectors.py --serial 5C63001367 --timeout 20
```

The runner opens the port with `open_esp32_no_reset()` (never toggles DTR/RTS),
re-PINGs until READY, then sends each host line from `protocol/serial_vectors.json`
and compares the board's reply verbatim. It re-sends `RES <w> <h>` whenever the case's
coordinate space differs from the current one — needed because `RES 65535 65535`
changes the space, which would otherwise make the out-of-range TAP/SWIPE cases pass
for the wrong reason. An unexpected `BOOT` fails that case and all later ones.

This is a protocol check, not a physical one: `DONE` still only means the HID report
was sent. Verified **26/26** on both `5C63001367` and `5C63002523` on 22 November 2026
with `touch-fw-2`, then **27/27** on both seats on 1 December 2026 with `touch-fw-3`,
**33/33** after the composite-key extension, **37/37** after the TEXT fix, and
**40/40** after counted `KEY DEL n` (3 December 2026).
The extra cases are `VERSION`, `KEY HOME/BACK/ENTER/DEL/APP_SWITCH` and `TEXT hello`;
`boot_banner` now expects `BOOT touch-fw-3 reset=<token>` but passes by absence of an
unexpected BOOT. A deliberate reset on `5C63001367` produced
`BOOT touch-fw-3 reset=POWERON`.

**Physical key effects are not yet confirmed.** `DONE` means the HID report was sent,
not that the phone acted. The board↔phone↔card pairing is now re-verified (section
above); what remains is coordinate calibration against a named landmark before the
§15 key/text checks can be signed off.

## Wire-capture playbook for silent HID failures

Symptom: the board answers `DONE` but the phone does nothing — and the cause is
not in the serial protocol (vectors green), the pairing (verified above) or the
coordinates (tap lands, or the field is provably focused). At that point stop
guessing from the host side. The one measurement that decides it is a USB-level
capture of what the board actually emits.

**Setup.** Move the board's USB OTG lead from the phone to a USB host port of
the rig PC. The serial link to the PC must stay available so commands can still
be sent. You need `usbhid-dump` and `evtest` on the rig PC, plus
`hid_desc_check.py` (kept outside the repo next to the analysis notes).

**Step 1 — dump and check the descriptor.**

```bash
for d in /sys/kernel/debug/hid/*303A*; do
  sudo cat "$d/rdesc" > "descriptor_$(basename "$d").bin"
done
python3 hid_desc_check.py --dump descriptor_*.bin
```

A descriptor error (`REPORT_ID_SHARED`, `KEYBOARD_IN_TOUCH_REPORT`, keyboard
usages outside a Keyboard application) means the layout is the cause — fix the
descriptor, re-run the gate test (`tests/tools/test_hid_desc_gate.py`), reflash.

**Step 2 — capture reports and key events.** Start `sudo evtest` in one terminal
(pick the entry named like the board), `sudo usbhid-dump` in a second terminal,
then send commands from a third:

| Command over serial | `usbhid-dump` must show | `evtest` must show |
|---|---|---|
| `TEXT h` | `01 00 00 0B …` then `01 00 00 00 …` | `KEY_H` press, then release |
| `KEY ENTER` | `01 00 00 28 …`, then release | `KEY_ENTER` press, then release |
| `KEY HOME` | `04 23 02`, then `04 00 00` | `KEY_HOMEPAGE` press, then release |
| One tap | Report with the touch report ID | `BTN_TOUCH` + absolute axis events |

Save the dump and run `python3 hid_desc_check.py <descriptor> --wire capture.txt`:
it decodes every keyboard report at the offsets the descriptor declares and
flags an undeclared/doubled ID, a wrong length, a nonzero reserved byte, or a
stuck key.

**Step 3 — decide by the table.**

| Result on the PC | Conclusion | Action |
|---|---|---|
| Checker reports a descriptor error | Layout is the cause | One report ID per collection (§7 fix pattern); re-run the gate test |
| Descriptor passes, but no/unparseable reports on the wire | Send path is the cause | Check `SendReport` return values; answer `ERR`, never silent `DONE` |
| Reports correct, `evtest` silent | Not expected from a matching descriptor | Verify dump and descriptor came from the same build; repeat |
| `evtest` shows the key events | Board is correct; loss is on the phone side | Try a commercial USB keyboard on the phone; check field focus and IME |

A commercial USB keyboard on the PC is the positive control — it must produce
the same `evtest` events. This playbook was written after the December 2026
keyboard investigation, which was solved empirically (stock `USBHIDKeyboard`)
without ever taking this measurement. Next time, take it first.

## Typing into a text field: focus, settle, then type

Proven 4 December 2026 on seat 2 (`5C63002523` / `/dev/video0`), and consistent
with every earlier typing session on both phones.

**Symptom.** `TEXT hello world` answers `DONE`, but the field shows a truncated
string. The clearest case: after HOME → open Google app → tap the search box →
`TEXT` immediately, the field showed only `"orld"` — 7 of 11 characters lost.
The field's own history showed the same signature: `"ellohello worlda-b,c.d=e"`,
where the very first string is missing its `h` and every later string is whole.

**Cause.** The first keystrokes after a field freshly gains focus go nowhere
while the IME/input connection establishes. All reports are sent (`DONE` every
time), so this is phone-side, not firmware. Once the field is established in
edit mode, typing works even with no delay.

**Rule.** Focus tap → settle ~1.5 s (or visually verify the cursor) → `TEXT`.
Controls from the same session: with the settle delay the full `"hello world"`
appeared; without it, on a fresh focus, only `"orld"`. The golden-vector runner
can never check this — it has no screen awareness — so it is a
physical-procedure rule: never trust a `TEXT` that follows a focus tap without
a settle or a cursor check. The mechanization is `wait_until_settled()` in
`farm.capture.settle`: poll the card until consecutive frames stop changing
instead of sleeping a fixed delay (fixed sleeps are still the fallback where no
screen check is possible).

## Next after `RESULT: OK`

Golden vectors are done. The next step is the no-ADB acceptance checklist in
`ARCHITECTURE.md` §15, followed by the firmware extension (which needs a flashing
toolchain decision).
