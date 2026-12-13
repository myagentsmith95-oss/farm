# Maa recognition service

Frames in, detections out. Nothing else crosses this boundary.

## Rules (LGPLv3 lives here, never in `farm/`)

1. `farm/` must never import `maa` (or this package). Enforced by the
   `maa-boundary` import-linter contract — CI fails on violation.
2. Maa ships as a pip wheel (`MaaFw`, LGPLv3, license in its dist-info).
   It stays inside its own venv/process; farm code never loads it.
3. **Recognition only.** No Click/Swipe/InputText posts, ever. The farm's
   HID backends own all acting; this service cannot reach a phone.
4. Own venv: `python3 -m venv /path/to/maa-env`, then
   `maa-env/bin/pip install -r services/maa_service/requirements.txt`
   (plus `opencv-python-headless` for JPEG decode).

## Protocol

JSON lines over stdio, see `server.py`. Farm CI drives it with a fake
engine; the real `MaaEngine` (needs the native lib + an ADB controller
for tasker init) only runs on hardware hosts, by hand.
