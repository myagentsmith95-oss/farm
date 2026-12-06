# Seat-3 enrollment runbook: new phone, own nuances

Readiness as of V2.02: the rig accepts a third phone **by config, not code**.
Per-seat file carries RES, touch-comp, display size and modes; the console
wires UVC or screencap streams and HID and/or ADB backends per seat; the
router picks per action; templates gate enrollment by score. A different
model is expected to fail closed (video yes, taps refused) until calibrated.

## 0. Decide the seat class first

- HDMI video out present (DP-alt-mode)? → HID standard seat (this checklist).
- No video out? → ADB-only seat instead (screencap + `AdbBackend`,
  needs an ADB exception; this checklist does not apply).

## 1. Hardware

- Phone + self-powered USB-C hub + HDMI cable + UVC capture card +
  ESP32-S3 board + power supplies.
- Phone prep: unlocked, vertical-only, auto-rotate off, stay-awake on,
  English locale, Pointer Location ON (owner fingers, for calibration).

## 2. Cable (phone is USB host)

- Phone USB-C → hub. ESP32 native USB → hub downstream port.
- ESP32 bridge USB → farm host. HDMI → capture card → host.
- Host check: one new `1a86` (note serial), one new `534d` (note card).

## 3. Identity (never videoN)

- Record by-id/by-path + board serial. `videoN` renumbers on USB reset
  (observed 2→3, 4→6). Enrollment matches by-id/by-path only.

## 4. Firmware (new board only)

- Flash touch-fw-3.3 on the new board only. `VERSION` check.
- 51/51 golden vectors on the new board.

## 5. Console entry

- Add seat-3 to the seats file: video dev, board serial, guessed RES from
  specs, display size, `input_modes: [hid]`. No touch-comp yet.
- Boot: expect LIVE video. Taps will misland — normal, not a failure.

## 6. Offset calibration (owner eyes, C122 protocol)

- Fixed-Y sweep across X with crosshairs; record alive band.
- Derive XTranslate/XScale (Y usually offset-free) → store touch-comp.
- Re-verify: compensated edge tap lands (Recents opens).

## 7. Nav check (screenshot)

- 3-button vs full-screen gestures? Button order swapped?
- Dead glyphs (`|||`/`<` ignored like Samsung)? 5-minute sweep decides.
- Pick the macro set; never enroll a fluke (C123 rule).

## 8. Seed corpus for this model

- `record_corpus` drawer/home/recents (+close_all) full frames with area.
- Label regions (eyeballed-v1), eval must go green at threshold.
- S9+ templates do NOT transfer (icon pack, DPI). Refusal = success.

## 9. Enroll

- Matcher + clean-park proven live on seat-3, park Home.
- Soak seat-1 untouched throughout; verify seat-1 LIVE after console restarts.

## Edge cases seen before (check each)

- DeX auto-launch on HDMI → external viewport again; prefer mirror mode.
- EDID surprise (phone picks 4096×2160) → pin 1080p if the card allows.
- Lock screen / OTA popups poison corpus frames — verify idle state first.
- Sustained NO_SIGNAL on seat-1 fails the soak window — keep restarts short.
- TEXT charset is US-subset; non-English locale breaks typing vectors.
