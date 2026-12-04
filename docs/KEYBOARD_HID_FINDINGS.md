# Keyboard HID findings — physical TEXT verification

**Date:** 3 December 2026
**Context:** W2 exit, §15 acceptance on the no-ADB phones.
**Status:** fixed and verified on both seats (see §6).

This document records what we tried to verify, how we tried it, what we observed,
and our current working hypothesis. It is written so the next session can resume
without repeating the experiments.

## 1. What we wanted to do

Verify physically that the F1 firmware fix works: `TEXT hello world` should type
the whole string, including the space, into a focused text field on a real phone.
This is one of the §15 acceptance items ("ENTER/DEL/TEXT in a text field, English
IME"). The golden vectors already prove the firmware parser and charset are
correct, but `DONE` only proves a HID report was sent — not that the phone acted.

## 2. How we did it

1. Confirmed the rig was healthy: `diagnose_topology.py` reported `RESULT: OK`.
2. Flashed both seats with `tools/flash_firmware.py --all`, compiling once and
   uploading twice to by-id ports. Both seats reported `upload=OK verify=OK`.
3. Re-ran the 37 golden vectors on both seats: **37/37 passed**, including
   `text_hello_world`, `text_punctuation`, `text_bad_char` and `text_too_long`.
   Both seats reported `VERSION touch-fw-3 / serial_v1` with no mismatch.
4. Located the search bar on each phone by capturing frames and tapping with the
   digitizer. The two phones have different screen layouts and different active
   area crops, so coordinates had to be found independently.
5. Focused a search field, sent `TEXT hello world`, and captured the result.
6. Ran control tests with `KEY ENTER` and `KEY HOME`.
7. Opened **Settings → Physical keyboard** on the second phone and read the screen.
8. Toggled **Show on-screen keyboard** off and repeated the typing test, then
   restored the setting to its original state.

## 3. What we got

### Calibration results

- Board `5C63001367` drives the phone on `/dev/video4`; board `5C63002523` drives
  `/dev/video0`. This pairing was established earlier by a controlled swipe test.
- On seat 1, the home-screen Google search bar was focused with a tap near the
  bottom-centre of its calibrated coordinate space.
- On seat 2, `TAP 247 580` opens the Google app; `TAP 247 130` focuses the search
  box on a results page. `y=440` hit a trending card, `y=500` opened the Weather
  app, and `y=700` hit the page-indicator row.
- Navigation buttons work: Recents `(111, 990)`, Home `(246, 990)`, Back
  `(380, 990)` under `RES 494 1019` on seat 1.

### The finding

| Channel | Command | Host reply | Visible result |
|---|---|---|---|
| Touch | taps, swipes | `DONE` | works — fields focus, apps open |
| Consumer key | `KEY HOME` | `DONE` | works — phone returns home |
| Keyboard | `TEXT hello world` | `DONE` | **no characters appear** |
| Keyboard | `KEY ENTER` | `DONE` | **no action** |

The same silent failure occurred on both phones.

### Ruled out

- **Firmware parser / protocol:** all 37 vectors pass on both seats after the
  flash, including strings with spaces.
- **Detection:** Settings → Physical keyboard lists **"Espressif Systems Test
  Touch Keyboard"** with layout **"Samsung Keyboard – English (UK), Qwerty
  style"**. Android has bound the device and assigned a layout.
- **On-screen keyboard setting:** "Show on-screen keyboard while a physical
  keyboard is being used" was ON. Turning it OFF and repeating the test changed
  nothing. The setting was restored to ON.
- **Key hold duration:** a one-off experiment increased the key hold from 20 ms to
  100 ms on seat 2. It did not help. The experiment was reverted and seat 2
  reflashed with the main firmware, so both seats run identical code.

## 4. Working hypothesis

Android recognises the device and accepts our consumer-control reports, but does
not turn our keyboard reports (report ID 1) into key events. The keyboard
collection currently shares one HID descriptor with the touch digitizer and the
consumer control. Android appears to bind the consumer collection but not to
deliver key events from the keyboard collection, despite listing a layout for it.

The most likely fix is at the **USB HID interface level**, not in the serial
protocol or the phone settings:

- expose the keyboard as a separate `USBHIDDevice` with its own standard keyboard
  descriptor; or
- declare a boot-keyboard-compatible interface/subclass so Android's keyboard
  mapper binds it fully.

After any such change, reflash both seats and repeat the physical test — do not
treat a green vector run as proof.

### Rejected fallback

Typing by tapping the on-screen keyboard with the digitizer would probably work,
but it is fragile: key positions depend on IME, locale and screen size, and it
would test the touch path we already trust instead of the keyboard feature under
test. It is acceptable only as a last-resort workaround, not as the fix.

## 6. Resolution

The hand-rolled keyboard collection shared one HID descriptor with the digitizer
and consumer control. It enumerated and even bound a layout, but Android
delivered no key events from its reports — first with a minimal descriptor, then
again after adding the standard LED OUTPUT block. The fix removes the keyboard
collection from the custom descriptor entirely and instead instantiates the
proven Arduino `USBHIDKeyboard` class, which owns report ID 1 and the LED output
handling. Touch (report IDs 2–3) and consumer control (ID 4) stay in the custom
`TouchDevice`; `sendConsumer` is unchanged. `KEY ENTER/DEL` now go through
`Keyboard.press/release(KEY_RETURN/KEY_BACKSPACE)` and `TEXT` types each
character with `Keyboard.write()` after validating against the shared
`asciiKey` table (so `ERR bad text` semantics are preserved).

Verified 3 December 2026: both seats reflashed, **37/37 golden vectors pass on
both**, and `TEXT hello world` visibly appears — in the Google sign-in "Email or
phone" field on one phone and in the Google search box (with suggestions) on the
other. `KEY HOME` still works. The on-screen-keyboard toggle was left as found.

## 7. State after the fix

- Both seats run the same firmware from `main`; both pass 40/40 golden vectors
  (37/37 at the keyboard-fix verification, 40/40 after counted `KEY DEL n`).
- No repository files were changed by the investigation itself.
- `KEYBOARD_HID_FINDINGS.md` is the durable record of the steps and results.
- Next step: implement the keyboard HID fix, then complete the §15 physical
  checks. The ADB device remains deferred until W2 exit.
