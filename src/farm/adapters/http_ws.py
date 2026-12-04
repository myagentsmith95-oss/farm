"""HTTP + WebSocket console adapter. The third-party web stack lives here only.

Pure view: reads frames from per-seat pumps and serves them to browsers. Never
touches input, devices, or the event log as a writer.
"""
from __future__ import annotations

import queue
from collections.abc import Mapping
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader

from farm.console.stream import SeatStream
from farm.contracts.frame import Frame

VIEWS_DIR = Path(__file__).resolve().parent.parent / "console" / "views"


def seat_summary(stream: SeatStream) -> dict[str, object]:
    return {
        "id": stream.seat_id,
        "status": stream.status,
        "subscribers": stream.subscriber_count,
        "frames_sent": stream.frames_sent,
    }


def create_app(streams: Mapping[str, SeatStream]) -> FastAPI:
    """Build the console app over already-constructed seat streams."""
    templates = Environment(loader=FileSystemLoader(VIEWS_DIR / "templates"))
    app = FastAPI(title="farm-console")
    app.mount("/static", StaticFiles(directory=VIEWS_DIR / "static"), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> str:
        del request
        return templates.get_template("index.html").render(
            seats=[seat_summary(s) for s in streams.values()]
        )

    @app.get("/seat/{seat_id}", response_class=HTMLResponse)
    def seat_view(seat_id: str, request: Request) -> Response:
        del request
        if seat_id not in streams:
            return JSONResponse({"detail": "unknown seat"}, status_code=404)
        return HTMLResponse(templates.get_template("seat.html").render(seat_id=seat_id))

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
        try:
            while True:
                try:
                    frame = await _next_frame(subscriber)
                except queue.Empty:
                    continue
                await websocket.send_bytes(frame.data)
        except WebSocketDisconnect:
            pass
        finally:
            stream.unsubscribe(subscriber)

    return app


async def _next_frame(subscriber: queue.Queue[Frame]) -> Frame:
    import asyncio

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, subscriber.get, True, 30.0)
