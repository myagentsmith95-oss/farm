"""HTTP + WebSocket console adapter. The third-party web stack lives here only.

Pure view: reads frames from per-seat pumps and action events from the log,
and serves them to browsers. Never touches input, devices, or the log as
a writer (the single writer lives elsewhere).
"""

from __future__ import annotations

import asyncio
import queue
import time
from collections.abc import Mapping
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader

from farm.console.overlay import recent_actions, remap_to_full_frame
from farm.console.stream import SeatStream
from farm.contracts.event_log import EventLog
from farm.contracts.frame import Frame

VIEWS_DIR = Path(__file__).resolve().parent.parent / "console" / "views"
POLL_S = 0.05
ACTION_WINDOW_MS = 2000.0


def seat_summary(stream: SeatStream) -> dict[str, object]:
    frame = stream.latest
    age = None
    if frame is not None:
        age = round(max(0.0, (time.monotonic_ns() - frame.captured_ns) / 1e9), 3)
    return {
        "id": stream.seat_id,
        "status": stream.status,
        "subscribers": stream.subscriber_count,
        "frames_sent": stream.frames_sent,
        "last_error": stream.last_error,
        "last_frame_age_s": age,
    }


def create_app(
    streams: Mapping[str, SeatStream],
    event_log: EventLog | None = None,
    raw: bool = False,
) -> FastAPI:
    """Build the console app over already-constructed seat streams.

    When `event_log` is given, each seat socket also forwards fresh
    `action.performed` events as JSON draw commands (the input overlay).
    With `raw`, seats serve the whole uncropped capture, so phone-relative
    markers are remapped into full-frame coordinates via each frame's area.
    """
    templates = Environment(
        loader=FileSystemLoader(VIEWS_DIR / "templates"), autoescape=True
    )
    app = FastAPI(title="farm-console")
    app.mount("/static", StaticFiles(directory=VIEWS_DIR / "static"), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> str:
        del request
        return templates.get_template("index.html").render(
            seats=[seat_summary(s) for s in streams.values()],
            seat_ids=list(streams),
        )

    @app.get("/seat/{seat_id}", response_class=HTMLResponse)
    def seat_view(seat_id: str, request: Request) -> Response:
        del request
        if seat_id not in streams:
            return JSONResponse({"detail": "unknown seat"}, status_code=404)
        return HTMLResponse(templates.get_template("seat.html").render(seat_id=seat_id))

    @app.get("/frame/{seat_id}")
    def frame_snapshot(seat_id: str) -> Response:
        """Newest frame as JPEG plus its geometry in headers.

        The one-opener-many-readers seam: tools and vision pull pixels over
        HTTP instead of opening the card themselves, so the pump stays the
        sole V4L2 opener and the browser never freezes for a snapshot. Frames
        are never cached: every GET is a fresh read of the pump's latest frame.
        """
        stream = streams.get(seat_id)
        if stream is None:
            return JSONResponse({"detail": "unknown seat"}, status_code=404)
        frame = stream.latest
        if frame is None:
            # The pump records why (no HDMI vs. black screen); surface it so
            # tools can classify without opening the card themselves.
            reason = stream.last_error or "no frame yet"
            return JSONResponse({"detail": reason}, status_code=503)
        headers = {
            "X-Frame-Width": str(frame.width),
            "X-Frame-Height": str(frame.height),
            "X-Frame-Captured-Ns": str(frame.captured_ns),
            "X-Frame-Source": frame.source.value,
        }
        if frame.area is not None:
            headers["X-Frame-Area"] = ",".join(str(v) for v in frame.area)
        headers["Cache-Control"] = "no-store"
        return Response(content=frame.data, media_type="image/jpeg", headers=headers)

    @app.get("/api/seats")
    def api_seats() -> dict[str, object]:
        return {"seats": [seat_summary(s) for s in streams.values()]}

    @app.websocket("/ws/{seat_id}")
    async def ws_frames(websocket: WebSocket, seat_id: str) -> None:
        stream = streams.get(seat_id)
        if stream is None:
            await websocket.close(code=4404)
            return
        await websocket.accept()
        subscriber = stream.subscribe()
        # New viewers start at the tail: the overlay only shows a fresh
        # window, so replaying history would deep-copy the whole log for
        # nothing on every (re)connect.
        last_seq = event_log.latest_seq() if event_log is not None else 0
        try:
            while True:
                latest = _drain(subscriber)
                if latest is not None:
                    await websocket.send_bytes(latest.data)
                if event_log is not None:
                    commands, last_seq = recent_actions(
                        event_log,
                        last_seq,
                        now_ns=time.monotonic_ns(),
                        window_ms=ACTION_WINDOW_MS,
                        device_id=seat_id,
                    )
                    if raw and latest is not None and latest.area is not None:
                        commands = [
                            remap_to_full_frame(
                                command, latest.area, latest.width, latest.height
                            )
                            for command in commands
                        ]
                    for command in commands:
                        await websocket.send_json(command)
                await asyncio.sleep(POLL_S)
        except WebSocketDisconnect:
            pass
        finally:
            stream.unsubscribe(subscriber)

    return app


def _drain(subscriber: queue.Queue[Frame]) -> Frame | None:
    """Newest queued frame, dropping backlog so a slow viewer stays live."""
    latest: Frame | None = None
    while True:
        try:
            latest = subscriber.get_nowait()
        except queue.Empty:
            return latest
