"""Composition root: capture sources + console server, wired per seat.

Real mode takes explicit `--seat ID=VIDEO_DEV` pairs (never a silent default;
see the L6 lesson). `--sim` runs one synthetic seat for demos and smoke tests
with no hardware attached.
"""
from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Sequence

import cv2
import numpy as np
import uvicorn

from farm.adapters.http_ws import create_app
from farm.adapters.udev import enumerate_capture_cards
from farm.adapters.uvc_cv2 import UvcCaptureSource
from farm.console.stream import SeatStream
from farm.contracts.frame import Frame, FrameSource


def parse_seats(entries: Sequence[str]) -> dict[str, str]:
    """Parse repeated ID=VIDEO_DEV arguments into an ordered seat map."""
    seats: dict[str, str] = {}
    for entry in entries or []:
        if "=" not in entry:
            raise ValueError(f"expected ID=VIDEO_DEV, got {entry!r}")
        seat_id, video_dev = entry.split("=", 1)
        if not seat_id.strip() or not video_dev.strip():
            raise ValueError(f"empty side in seat mapping {entry!r}")
        seats[seat_id.strip()] = video_dev.strip()
    return seats


def make_sim_refresh(width: int = 640, height: int = 480) -> Callable[[], Frame]:
    """Synthetic frame source: a moving bar plus a tick counter, no hardware."""

    counter = 0

    def _refresh() -> Frame:
        nonlocal counter
        counter += 1
        img = np.zeros((height, width, 3), dtype=np.uint8)
        x = (counter * 8) % width
        cv2.rectangle(img, (x, 0), (x + 40, height), (0, 200, 0), -1)
        cv2.putText(
            img, f"sim {counter}", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (255, 255, 255), 2
        )
        data = cv2.imencode(".jpg", img)[1].tobytes()
        return Frame(
            width=width,
            height=height,
            captured_ns=time.monotonic_ns(),
            source=FrameSource.UVC,
            data=data,
        )

    return _refresh


def build_streams(args: argparse.Namespace) -> tuple[dict[str, SeatStream], list[UvcCaptureSource]]:
    """Create and start one capture source per seat. Returns streams + closables."""
    streams: dict[str, SeatStream] = {}
    closables: list[UvcCaptureSource] = []
    if args.sim:
        streams["sim-0"] = SeatStream("sim-0", make_sim_refresh(), fps=args.fps)
        return streams, closables
    cards = {c.by_id: c for c in enumerate_capture_cards()}
    for seat_id, key in parse_seats(args.seat).items():
        match = cards.get(key)
        if match is None:
            hits = [c for c in cards.values() if key in (c.by_path, c.video_dev)]
            match = hits[0] if len(hits) == 1 else None
        if match is None:
            raise ValueError(f"no capture card matches {key!r}")
        source = UvcCaptureSource(match.video_dev)
        source.start()
        closables.append(source)
        streams[seat_id] = SeatStream(seat_id, source.refresh, fps=args.fps)
    if not streams:
        raise ValueError("no seats: pass --seat ID=VIDEO_DEV or --sim")
    return streams, closables


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--fps", type=float, default=10.0)
    parser.add_argument("--seat", action="append", default=[], help="ID=VIDEO_DEV (repeatable)")
    parser.add_argument("--sim", action="store_true", help="one synthetic seat, no hardware")
    args = parser.parse_args(argv)
    try:
        streams, closables = build_streams(args)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"setup error: {exc}")
        return 2
    print(f"serving {len(streams)} seat(s): {', '.join(streams)}")
    try:
        uvicorn.run(create_app(streams), host=args.host, port=args.port, log_level="warning")
    finally:
        for source in closables:
            source.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
