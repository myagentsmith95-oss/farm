# Design Plan — Real-time screen streaming + input overlay
## `myagentsmith95-oss/farm` · Console live view (D8 / Core 5 / W8)

**Goal:** watch, live in a browser, what each HDMI-attached Android phone shows (via its UVC capture card) **and** where the farm injects taps / swipes / keys — an input overlay drawn on the live video.
**Baseline:** current `main` @ `dccebd1` (memo V1.58, ARCHITECTURE v1.2, 583 tests). Delivered as a **plan for approval** (no code yet). Viewer: **browser** (best fit — D8 already specifies MJPEG-over-WebSocket, and it gives remote viewing + a interactive overlay). Hardware: you have a capture card + phone, so the **real `UvcCaptureSource` is the primary path**.

---

## 1. What already exists vs. what this adds

| Piece | State | Where |
|---|---|---|
| HDMI → host capture (MJPG 1080p, no-signal/color-bars detection, **active-area crop**, stale-buffer drain, JPEG `Frame`) | **built / proven** | `adapters/uvc_cv2.py` (`refresh()` grab + `latest()` freshness) |
| HID input (normalized→pixel Tap/Swipe/Text, `sync_resolution`, handshake) | **built / proven** | `adapters/esp32_serial.py` |
| `CaptureSource`, `Frame`, `Action`, `Event`/`EventLog` contracts | **built** | `contracts/` |
| Settle checker | built | `capture/settle.py` |
| Board↔card pairing map, screenshot evidence | built (tool) | `tools/capture_evidence.py` |
| **Console / dashboard / streaming** | **empty** | `console/`, `console/views/` |
| **InputRouter (action→event emission)** | **empty** | `control/` |
| **Supervisor + production EventLog** | **empty** | `runner/` |
| **Composition root wiring** | **empty** | `app.py` |
| FastAPI / uvicorn / websockets / Jinja2 deps | named in adoption table, **not in `pyproject`** | — |

So the HDMI→host half of your goal is already done by the capture adapter. This feature adds the **host→browser live view** and the **input overlay**, plus the minimal action→event path the overlay depends on.

---

## 2. Architecture & data flow

Two streams, one WebSocket per watched seat, composited in the browser. The console is a **pure view** (D8: "views, never writers") — it reads frames and events, never injects input or writes device state.

```
            PHONE (HDMI mirror)
                 │ HDMI
                 ▼
        UVC capture card ──USB──► UvcCaptureSource.refresh()
                                        │  JPEG Frame (cropped active area)
                                        ▼
                              ┌───────────────────────┐
                              │  Frame pump (console)  │  capped fps, always-on (idle rate unwatched)
                              └───────────┬───────────┘
                                          │ binary JPEG (WebSocket)
                                          ▼
   Esp32SerialBackend.perform()      ┌─────────┐      ┌──────────────────────┐
        │  (farm injects touch)      │ Browser │◄─────│  canvas: video +      │
        ▼                            │  (WS)   │ JSON │  overlay (tap/swipe)  │
   Action observer (control)         └─────────┘      └──────────────────────┘
        │  action.performed event         ▲
        ▼                                 │ JSON action events (WebSocket)
   EventLog (runner, single writer) ──────┘  console reads since(seq)
```

- **Video channel:** binary WebSocket messages = JPEG frames. `Frame.data` is *already* JPEG (the adapter encodes the crop), so the pump can pass it through with **zero re-encode** on the happy path.
- **Overlay channel:** text WebSocket messages = JSON `action.performed` events. The browser draws them on a canvas over the video.
- This is literally D8's "MJPEG over WebSocket" + "event-stream views".

### Why client-side overlay (not burned into the JPEG)
- Keeps the server a pure forwarder; the overlay is a view concern (toggle, fade, coordinate readout, color-by-mode) with no re-encode cost.
- Frames and actions are already two independent streams in the architecture; compositing in the browser matches "views run on the internal event **and** frame stream".
- Spatial mapping is trivial: `Action` coords are normalized 0–1, and the `Frame` is the **cropped active area** — the same area HID calibration targets — so `px = x * frame.width`, `py = y * frame.height` lands where the touch actually lands (see risk R2).

### Overlay correlation (time)
- Each action event carries host `ts_ns`; each frame carries `captured_ns`. The browser keeps a rolling buffer of recent actions and draws those within a fade window (default ~800 ms) on every displayed frame, fading out.
- **Simple mode (recommended start):** fade by browser arrival time — no host-clock sync needed, perfectly adequate for "see where it's touching".
- **Precise mode (later):** correlate `action.ts_ns` to `frame.captured_ns` to show a marker only on frames captured after the touch. Both use the same host monotonic clock, so this is exact when wanted.
- Rendering: **Tap** = circle + crosshair; **Swipe** = arrow from `(x1,y1)`→`(x2,y2)` with a dot animated over `duration_ms`; **Key/Text** = a small badge. Color can distinguish HID vs ADB mode.

---

## 3. New modules & layering compliance

Layering (enforced by import-linter): `testing → adapters → console → runner → (control|registry|vision) → calibration → capture → contracts`; `app.py` is the composition root and the only production importer of adapters. Each third-party library lives in exactly one adapter.

| New file | Layer | Responsibility | Third-party |
|---|---|---|---|
| `adapters/http_ws.py` | adapters | FastAPI app + uvicorn server + WebSocket plumbing; registers console handlers | fastapi, uvicorn, websockets, jinja2 |
| `console/stream.py` | console | Per-seat **frame pump** (drives `refresh()`, capped fps, always-on with idle rate, subscribe/unsubscribe only tap the fan-out), event tail (`EventLog.since`), no-signal/stale handling | — (contracts only) |
| `console/overlay.py` | console | Format recent `action.performed` events → normalized draw commands for the browser | — |
| `console/views/` | console | Jinja2 page (seat grid + focus view) + static JS/CSS (WS client, canvas video + overlay, HUD) | — |
| `control/input_router.py` | control | Minimal **action observer**: wrap `InputBackend.perform`, on success emit `action.performed` to the injected `EventLog`; lease check hook (stub until supervisor) | — |
| `runner/event_log.py` | runner | Production in-memory `EventLog` (gapless seq, monotonic ts, deep-copy `since`) — the supervisor's single-writer log; passes the existing contract suite | — |
| `app.py` | root | Wire `UvcCaptureSource` + `Esp32SerialBackend` + observer + `EventLog` + console server per seat | imports adapters |

**DI keeps the rules intact:** `control` depends on `contracts.EventLog` (injected), never on `runner`; `console` depends on `contracts.CaptureSource`/`EventLog`, never on adapters; only `app.py` imports adapters and `http_ws`. The console can't import `testing` (it's above console), so the production `EventLog` in `runner` is required — the fake stays test-only.

**New dependencies** (already in the memo's adoption table, just not yet installed): `fastapi`, `uvicorn`, `websockets`, `jinja2`. All permissive (MIT/BSD), all sealed in `http_ws.py`.

### The action→event dependency (the one real gap)
The overlay needs `action.performed` events, but nothing emits them yet (no InputRouter/supervisor). Minimal, honest path:
- `control/input_router.py` observes `perform()` and appends `action.performed` (`device_id`, `data={"action": action.model_dump(), "mode": "hid"}`) to the injected `EventLog`.
- `runner/event_log.py` is the single in-process writer for now. This is the **single-process simplification of C4** (supervisor-single-writer); when the real per-device workers arrive (W7), emission routes worker→supervisor over the `worker_ipc` surface instead. The console's read side (`since`) is unchanged either way.
- Events are emitted **only on successful `perform`** — never on `UnsupportedAction`/`InputError` (so the overlay never shows a touch that didn't happen).

---

## 4. Capture driving: one card, one driver (important)

`UvcCaptureSource.refresh()` is blocking (waits for HDMI lock, drains stale buffers) and is normally driven by the runner's control loop. There is no runner yet, so for this feature the **console's frame pump is the sole driver** of the card while streaming. Reading the screen is a *view* activity (not a write to device state), so this respects D8.

**Transition rule (flagged for W4/W7):** when the runner exists, it must become the single driver and the console must *subscribe* to a shared frame fan-out instead of calling `refresh()` itself — two drivers on one V4L2 device would contend. Recommended: a small `CaptureHub` (capture layer) owning the grab loop + latest-frame slot + subscriber fan-out; both the control loop and the console subscribe. The `CaptureSource.latest()` seam already supports multi-reader latest-frame semantics, so this is a natural extension, not a contract break. For the initial single-seat demo the pump-as-driver is fine.

The pump must handle `StaleFrame`/`CaptureError` (color bars / no signal) gracefully: show a "no signal — waiting for HDMI" state in the viewer and keep retrying, rather than dropping the WebSocket.

**Shared frames (decided Dec 2026, C97):** V4L2 cards are single-open, so the pump is the *only* opener and every other reader subscribes to its frames instead of opening the device: the browser over the existing socket, verification/diagnostics tools over a new `GET /frame/{seat}` snapshot endpoint (JPEG + width/height/area/captured_ns), and vision in-process off the pump. No more stop-the-server-to-capture freezes. When the runner arrives it owns the grab loop (`CaptureHub`, same fan-out); the snapshot endpoint is the seam the tools keep.

---

## 5. Browser viewer

- **Seat grid** landing page: tiles from `SeatRegistry.states()` (or the configured seat list), each showing status (READY/PARTIAL/CONFLICT, `ready_modes`) and a low-fps thumbnail. Click → focus view.
- **Focus view:** `<canvas>` video + overlay canvas; HUD with seat id, status, fps, frame age, last action, overlay on/off toggle, and a coordinate readout on hover.
- **Transport:** one WebSocket per seat — binary JPEG frames + JSON action events. Vanilla JS (no heavy framework), matching the repo's minimal style. Auto-reconnect on drop.
- **Multi-seat bandwidth:** per-stream fps cap (e.g. 10 fps focus, 1–2 fps thumbnails), optional downscale for thumbnails, **on-demand** forwarding (a seat only streams while watched). At 50 seats this keeps frame IPC/egress bounded to what's actually on screen.
- *Fallback option:* a tiny `tools/live_view.py` native OpenCV window for quick local-only checks — trivial, but the browser dashboard is the primary, architecture-aligned deliverable.

---

## 6. Testing strategy (CI has no hardware; you do)

- **Production `EventLog`** runs through the existing `tests/contracts/event_log_suite.py` (C17: same suite, fake + real).
- **Frame pump / stream** tested with `FakeCaptureSource` + the production `EventLog`: assert capped-rate forwarding, multi-client fan-out, stale/no-signal handling, subscribe/unsubscribe lifecycle.
- **Action observer** tested with `FakeInputBackend`: emits `action.performed` with correct payload on success; emits nothing on `UnsupportedAction`/`InputError`.
- **Overlay correlation**: feed frames + actions with known timestamps; assert the draw-command buffer selects the right actions per frame (both simple and precise modes).
- **Contract suite for the real card**: `tests/adapters/test_uvc_cv2.py` already exists; add a hardware-in-the-loop rig gated by a `@pytest.mark.hardware` marker / env var so CI stays green without a camera while you can run it locally.
- **Sim/demo mode**: `app.py --sim` runs the dashboard on a fake/sim frame source + a scripted tap/swipe so the whole view (video + overlay) is demonstrable without hardware and in CI.
- All four CI gates (ruff, mypy, import-linter, pytest) stay green; new modules respect the layering and purity contracts.

---

## 7. Phasing

| Phase | Deliverable | Depends on |
|---|---|---|
| **1 — Live video** | `http_ws` adapter + console frame pump + browser viewer + `app.py` wiring + deps + tests. Watch a real phone live. | existing `UvcCaptureSource` |
| **2 — Input overlay** | production `EventLog` (runner) + action observer (control) + event channel + canvas overlay + tests. See taps/swipes land. | Phase 1 |
| **3 — Multi-seat + polish** | seat grid, fps/bandwidth caps, thumbnail downscale, HUD, overlay toggle, no-signal UX, reconnect. | Phase 1–2 |
| **4 — Runner integration (later, W4/W7)** | `CaptureHub` shared fan-out (runner drives, console subscribes); `worker_ipc` for multi-process; manual-control path (W8). | runner/supervisor |

Phases 1–3 deliver your stated goal end-to-end on real hardware. Phase 4 is the clean integration once the runner/supervisor cores are built.

---

## 8. Risks & open questions

| # | Risk / question | Mitigation |
|---|---|---|
| R1 | **One driver per card** — console pump vs future runner contending on V4L2 | Phase 4 `CaptureHub` fan-out; for now pump is sole driver (documented) |
| R2 | **Overlay spatial alignment** — capture active-area crop must match HID tap calibration (`sync_resolution`/RES), else markers (and real taps) are offset | Verify crop == calibrated active area; add a calibration-overlay check (tap a known target, confirm marker lands on it) |
| R3 | **Action→event path absent** | Minimal observer + production EventLog (Phase 2); single-process C4 simplification, IPC at W7 |
| R4 | **`refresh()` blocks / no-signal** | Pump in a background thread/task; graceful "no signal" viewer state + retry |
| R5 | **Exposure not locked** in current adapter (R3 in risk register) — brightness drift hurts vision *and* stream stability | Add exposure/AWB lock to `UvcCaptureSource.start()` (card-dependent; document) |
| R6 | **Bandwidth at 50 seats** | On-demand, fps caps, thumbnail downscale; measure egress |
| R7 | **HDCP / DP-alt-mode** — phone must mirror; protected content can black out | App UI is normally non-HDCP; document the mirror requirement |
| R8 | **Streaming must not slow the control loop** | Separate pump, capped rate, JPEG pass-through (no re-encode); loop path untouched |

---

## 9. What I need from you to implement (after you approve the plan)

1. **Capture card device** — `/dev/videoN` or by-id path, and the board↔card pairing (your `tools/capture_evidence.py` `DEFAULT_MAP` already has two verified pairs — reuse it?).
2. **ESP32 serial port** (by-id) for the action source, so the overlay shows real injected touches.
3. **Phone screen resolution / active area** — or rely on `find_active_area()` auto-crop (recommended) + `sync_resolution`.
4. **Host OS** — Linux/V4L2 assumed (the adapter uses `CAP_V4L2`).
5. **Demo actions** — want a small scripted tap/swipe loop so the overlay is visible immediately on first run? (Yes recommended.)
6. **Scope confirm** — Phases 1–3 now (video + overlay + multi-seat), Phase 4 deferred until the runner exists?

---

## 10. Recommendation

Approve **Phases 1–3** as a vertical slice: it delivers exactly your goal — *see what the app sees and where it touches* — on your real hardware, while staying inside the farm's contracts-first, view-never-writer, one-adapter-per-library discipline. The only new ground beyond the console is a minimal action observer + a production in-memory EventLog, both small, both covered by the existing contract-suite pattern, and both designed to be replaced cleanly by the real supervisor at W7. I'd start with **Phase 1 (live video)** so you can watch a phone within the first implementation pass, then add the overlay in Phase 2.
