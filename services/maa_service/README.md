# Maa recognition process

Frames in, detections out. Nothing else crosses this seam.

## Rules (LGPLv3 lives here, never in `farm/`)

1. `farm/` must never import `maa` (or this package). Enforced by the
   `maa-boundary` import-linter contract — CI fails on violation.
2. Maa ships as a pip wheel (`maafw`, LGPLv3, license in its dist-info).
   It stays inside its own venv/process; farm code never loads it.
3. **Recognition only.** No Click/Swipe/InputText posts, ever. The farm's
   HID backends own all acting; this process cannot reach a phone.
4. Own venv: `python3 -m venv services/maa_service/.venv`, then
   `services/maa_service/.venv/bin/pip install -r services/maa_service/requirements.txt`
   (gitignored; opencv/numpy stay local to the process).
5. **No ADB, CPU only:** the tasker binds the resource alone
   (`MaaTaskerBindResource`, no controller) and `resource.use_cpu()` is called
   before `post_bundle` (the GPU/Vulkan path hangs on this host). Models and
   bundles live under `var/maa/` (gitignored); PP-OCRv6 small is the default
   Chinese/English model, and PP-OCRv5 Cyrillic mobile lives under
   `model/ocr/ru` (selected with `TextTarget(..., model="ru")`; Cyrillic
   queries route there automatically).
6. **Provision/verify:** `python tools/maa_provision.py --root .` creates the
   service venv (pinned `maafw==6.0.0`), downloads the model files listed in
   `services/maa_service/bundle_manifest.json` with sha256 verification, copies
   bundle images, and verifies the deployed bundle. `--verify-only` checks
   without network/install.

## Protocol v1

JSON lines over stdio, see `server.py`.
- `{"id": N, "op": "ping"}` -> `{"id": N, "ok": true}`
- `{"id": N, "op": "hello"}` -> protocol version, engine name, capabilities
- `{"id": N, "op": "recognize", "kind": "template|ocr|feature|color|and|or|classify|detect",
  "image_b64": "<jpeg>", "params": {...}}`
  -> `{"id": N, "ok": true, "detections": [{"box": [x,y,w,h], "score": s, ...}]}`
  (optional `text` / `label` fields where the recognizer yields them).
- Legacy v0 `template`/`threshold` top-level fields map to kind `template`.

Farm CI drives it with a fake engine; the real `MaaEngine` runs on the hardware
host only, by hand or from the farm client.
