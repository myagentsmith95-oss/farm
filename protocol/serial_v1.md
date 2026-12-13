# Serial protocol v1 — farm host ↔ ESP32-S3

**Status:** [proven] base commands from `stop-esp32-s3-to-reboot` @ `c29950e`
(`hil_touch_updated.ino`, `FW_NAME touch-fw-2`); [designed] hardening is listed at the end.
**Golden vectors:** `serial_vectors.json` — the same cases must pass on the Python
encoder and on the firmware. Hardware facts come from `docs/ARCHITECTURE.md` §§5–6.

## 1. Transport

- UART0 on the board, reached through the USB-serial bridge (`1a86`), **115200 baud**.
- The S3's native USB is the **phone-facing HID gadget** and is never a serial port here.
- One ASCII line per message, terminated by `\n`. `MAX_LINE = 96` characters; a longer
  line gets `ERR line too long`.
- **Strict lockstep:** one command in flight. The firmware blocks while executing and
  answers exactly once. Do not pipeline.
- Board log lines begin with `#` and are ignored by the host.

## 2. Command set (proven)

| Host → board | Board → host | Meaning |
|---|---|---|
| `PING` | `READY` | Handshake. Repeat until READY; also covers a board still booting. |
| `VERSION` | `OK <fw> <protocol>` | Identity at handshake, e.g. `OK touch-fw-3.3 serial_v1`. |
| `RES <w> <h>` | `OK` / `ERR bad resolution` | Declare the coordinate space, 1..65535 per axis. |
| `TAP <x> <y> [hold]` | `DONE` / `ERR ...` | hold defaults to 200 ms, valid 20..5000. |
| `SWIPE <x1> <y1> <x2> <y2> <ms>` | `DONE` / `ERR ...` | `ms` valid 16..10000. Straight line only. |
| `KEY <NAME> [count]` | `DONE` / `ERR unknown key` / `ERR out of range` | HOME/BACK = consumer 0x223/0x224; ENTER/DEL = keyboard RETURN/BACKSPACE. Count defaults to 1, valid 1..32; repeats execute atomically with one reply. APP_SWITCH is not a HID key (D-7). |
| `TEXT <payload>` | `DONE` / `ERR bad text` | US-layout keyboard. Charset: letters, digits, space, `-`, `=`, `,`, `.`; max 91 payload chars ("TEXT " + 91 = MAX_LINE 96). Spaces are typed via usage 0x2C; unsupported chars give `ERR bad text`. |
| `PATH <x1> <y1> <x2> <y2> <ms> <hold>` | `DONE` / `ERR out of range` | Swipe, then hold the end point, then lift (e.g. recents: swipe up + hold). `ms` 16..10000, `hold` 0..5000. Touch-only; the board sends no keys. |
| `PINCH <x> <y> <spread> <ms>` | `DONE` / `ERR out of range` | Two fingers part horizontally from the center; `spread` 10..1000, `ms` 16..10000, both endpoints must stay on screen. |
| `HB` | `OK` | Heartbeat: proves the host is alive and resets the contact watchdog. |
| `STOP` | `DONE` | Release every contact (touch + keys) now; no-op when idle. Not mid-gesture preemption: counted repeats stay atomic (C74) and the lockstep host cannot have a second command in flight — see §7. |

Board-initiated lines:

- `BOOT <name> reset=<token>` on **every** restart. `touch-fw-3.4-pinch` reads
  `rtc_get_reset_reason(0)` and emits a compact token (`POWERON`, `SW_CPU`,
  `BROWNOUT`, watchdog variants, `UNKNOWN`), so a crash, a brownout and a deliberate
  recovery can be told apart. An unexpected `BOOT` during a session still means the
  board reset: re-handshake, re-send `RES`, and surface a health event. The host does
  **not** see a udev event — the serial bridge stays attached (architecture §3.2).

Error replies: `ERR bad resolution`, `ERR out of range`, `ERR usb send failed`,
`ERR unknown command`, `ERR line too long`.

## 3. Coordinates

`RES` declares the space that TAP/SWIPE coordinates live in. The proven flow sets it to
the **HDMI capture active-area crop size** (example: 494×1019 at offset (713,0)). The
firmware maps each coordinate into the digitizer's logical range with
`x · 32767 / screenW`, clamped to 0..32767, and Android auto-scales that to display
pixels. `RES 32767 32767` is a raw/identity mode, reserved for diagnostics.

The farm adapter converts contract coordinates (normalized 0–1) to crop pixels with
half-up rounding and clamping to `0..width` / `0..height`, then sends them unchanged.
There is no tap-grid calibration (architecture §8).

## 4. Timing (proven)

- TAP re-sends the contact roughly every 20 ms during the hold.
- SWIPE takes `steps = ms / 8` steps, one report per step at roughly 8 ms cadence,
  with up to 5 retries when the USB endpoint is busy. Values below 8 ms previously
  caused a divide-by-zero and chip reset; the protocol minimum is now 16 ms.
- Lift-off is always attempted hard (25 retries) so a finger is never left down.
- A prior bug fixed in the base is documented in the vectors; do not reintroduce it.

## 5. Opening the port without resetting the board

Dev boards use a two-transistor auto-reset circuit driven by DTR/RTS. The fatal state is
`DTR=0, RTS=1` (EN held low). The host must never pass through it:

1. OS-level pre-open with `O_RDWR|O_NOCTTY|O_NONBLOCK`; set `CLOCAL`, clear `HUPCL`; close.
2. Open with pyserial, `dsrdtr=False`.
3. Drop **RTS first, then DTR**.
4. Keep the port open for the whole session — one open means zero resets.
5. Drain stale input once when the session opens, **not** inside the handshake, so a
   READY already queued is not discarded.

Implemented as `open_esp32_no_reset()` in `farm.adapters.esp32_serial`.

## 6. Golden vectors and the Python side

`serial_vectors.json` carries 58 cases: handshake, firmware/protocol `VERSION`, `KEY` (single, counted x5, zero/too-many rejected, APP_SWITCH), `TEXT` (single word, spaces, punctuation, max-length 91, bad char, too long), `HB`/`STOP`, `PATH` (recents shape, bad dur/hold rejected), `PINCH` (valid, bad spread/duration/endpoint rejected), trailing-garbage rejection, `RES`
boundaries, TAP/SWIPE boundary coordinates and min/max durations, invalid inputs, the
unknown-command and line-too-long errors, and the boot banner. Each case has a structured `command`, the exact `host` line,
and the expected `board` reply, so the encoder and the firmware can be checked against
the same data.

Python implementation: `farm.adapters.esp32_serial` (`encode_command`, `decode_reply`,
`Esp32SerialBackend`). Tests drive a fake serial, so no hardware is needed. `perform()`
blocks until `DONE`, as required by the InputBackend seam (N4). All action kinds
are supported (Tap, Swipe, Key incl. counted repeats, Text, PATH swipe-hold,
HB/STOP housekeeping); only APP_SWITCH stays a touch macro (D-7).
The adapter also runs the reusable `InputBackendContract` suite.

The third leg — the real firmware — is checked by `tools/run_golden_vectors.py`. It
opens a board without resetting it (`open_esp32_no_reset`), handshakes with PING, and
sends all 51 vector lines, comparing each reply verbatim. Before a case it re-declares
`RES` whenever the required coordinate space differs from the current one; this is
essential after `RES 65535 65535` succeeds, or the out-of-range TAP/SWIPE cases would
pass for the wrong reason. A `BOOT` banner during the run fails that case and every
case after it. Run: `.venv/bin/python tools/run_golden_vectors.py --serial 5C63001367`.
Verified 26/26 on both seats on 22 November 2026 with `touch-fw-2`, and 27/27 on both
seats on 1 December 2026 after flashing `touch-fw-3`, then 33/33 on both after the
composite-key extension, 37/37 after the TEXT fix, 40/40 after counted `KEY DEL n`,
45/45 after `HB`/`STOP`/`PATH` on `touch-fw-3.2`, and 51/51 after receive-side
strictness (trailing-garbage rejection) on `touch-fw-3.3`, and 58/58 with the
`PINCH` vectors on `touch-fw-3.4-pinch`. The `boot_banner` vector's reset
token varies, so that case passes by observing **no** unexpected BOOT, not by matching
the string verbatim.

Host-side hardening (all covered by tests):

- The deadline for one command is `timeout_s + gesture duration` — a 10 s swipe must not
  be declared failed while the board is still moving. A late reply would otherwise be
  consumed by the next command and report a false success.
- Swipe duration is validated host-side to 16..10000 ms, matching the firmware.
- `handshake()` re-PINGs every 0.5 s until READY; one PING is not enough for a cold boot.
  It then sends `VERSION` and records the firmware/protocol identity. A mismatch is
  stored in `version_mismatch` and only raises when the backend is constructed with
  `strict_version=True` — a staged rollout can run mixed firmware without outage.
- `sync_resolution(w, h)` updates the adapter's coordinate size, so rotation and re-crop
  convert subsequent actions with the size the board was actually told about.
- On a timeout the port is drained and `needs_rehandshake` is set; `perform()` then
  refuses further work until `recover()` drains, re-handshakes and re-sends `RES` (the
  firmware resets its coordinate space on restart). An unexpected `BOOT` does the same.
- Inbound bytes are accumulated until LF, so a partial pyserial read cannot split a
  `DONE` reply into fragments. A bare `ERR` is classified as an error, not ignored.

The backend assumes a single caller; the supervisor must not drive one port from
multiple threads. Normalized 1.0 maps to the crop size (one past the last pixel index),
which the firmware clamps — harmless by design.

## 7. Hardening & extensions (shipped incrementally: 3.2, then 3.3 below)

- Heartbeat and watchdog release: the host sends `HB` (any command resets the
  1500 ms silence timer); if the link goes quiet while a contact is still down,
  the board releases everything and logs `# WDOG release`. `setup()` also
  releases on boot, so a reset mid-gesture cannot leave a stuck finger.
  Unsolicited `#`-comment lines are skipped by the host's lockstep reader, so
  the heartbeat never desynchronizes replies.
- `STOP` releases all contacts (touch lift + `releaseAll`) and answers `DONE`;
  a no-op when idle. This is the stuck/recovery path, not mid-gesture
  preemption: counted `KEY DEL n` (and any future multi-press) executes
  atomically on the board with no host supervision, and the lockstep host
  cannot have a second command in flight — a `STOP` arriving mid-loop cannot
  interrupt it in the current firmware (C74). Explicit `BUSY` plus true
  preemption stay future work for the runner era.
- Dedup is host-side at-most-once: strict lockstep (one command in flight),
  no auto-retry (the host refuses work after a timeout until `recover()`
  re-handshakes and re-sends `RES`), and stale-buffer drain on recovery. The
  firmware executes each received line exactly once. Action IDs for a retrying
  runner are future work (W4).
- `PATH x1 y1 x2 y2 ms hold` swipes, holds the end point `hold` ms (0..5000),
  then lifts — the recents-gesture shape.
- Since the base: `KEY`, `TEXT`, consumer `HOME`/`BACK`, `PINCH`
  (touch-fw-3.4); version in the `BOOT` banner (settles O6).

### touch-fw-3.3 deltas (review v6 F6/L14)

- Contact tracking is tip-truthful: `contact_count` is derived, never stored,
  and the lift is attempted with confirmation. Only an *unconfirmed* lift arms
  the watchdog (`# WDOG release` vs the previous always-fire log), and a
  release that itself fails logs `# WDOG release failed` and retries.
- Strict command shapes: trailing garbage after RES/SWIPE/TAP/PATH/KEY fields
  is rejected (`ERR unknown command`) instead of silently ignored.
  Five golden vectors pin the rejection.
