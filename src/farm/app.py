"""Composition root: capture sources, observed input, console server.

Explicit wiring only: each seat needs `--seat ID=VIDEO_DEV`, and seats that
should inject input also need `--serial ID=PORT` plus `--resolution`. No demo
traffic unless `--demo` is passed — the console never touches phones on its own.
"""
from __future__ import annotations

import argparse
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import cv2
import numpy as np
import uvicorn

from farm.adapters.esp32_serial import Esp32SerialBackend, open_esp32_no_reset
from farm.adapters.http_ws import create_app
from farm.adapters.udev import (
    CaptureDevice,
    Esp32Device,
    enumerate_capture_cards,
    enumerate_esp32,
)
from farm.adapters.uvc_cv2 import UvcCaptureSource
from farm.console.stream import SeatStream
from farm.console.wake import WakeOnDark
from farm.contracts.actions import Action, Swipe, Tap
from farm.contracts.errors import FarmError
from farm.contracts.frame import Frame, FrameSource
from farm.control.input_router import ActionObserver
from farm.runner.event_log import InMemoryEventLog
from farm.testing.input import FakeInputBackend


def parse_mapping(entries: Sequence[str], what: str) -> dict[str, str]:
    """Parse repeatable ID=VALUE flags into an ordered map."""
    result: dict[str, str] = {}
    for entry in entries or []:
        if "=" not in entry:
            raise ValueError(f"expected ID={what}, got {entry!r}")
        seat_id, value = entry.split("=", 1)
        if not seat_id.strip() or not value.strip():
            raise ValueError(f"empty side in seat mapping {entry!r}")
        result[seat_id.strip()] = value.strip()
    return result


def parse_seats(entries: Sequence[str]) -> dict[str, str]:
    """Parse repeated ID=VIDEO_DEV arguments into an ordered seat map."""
    return parse_mapping(entries, "VIDEO_DEV")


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


def demo_actions() -> list[Action]:
    """The opt-in demo loop: a tap and a swipe, repeated until stopped."""
    return [Tap(x=0.5, y=0.5), Swipe(x1=0.5, y1=0.8, x2=0.5, y2=0.2, duration_ms=500)]


@dataclass
class Rig:
    """Everything one app process owns: streams, the shared log, teardown."""

    streams: dict[str, SeatStream] = field(default_factory=dict)
    log: InMemoryEventLog = field(
        default_factory=lambda: InMemoryEventLog(max_events=10_000)
    )
    raw: bool = False
    watcher: WakeOnDark | None = None
    _teardown: list[Callable[[], None]] = field(default_factory=list)

    def close(self) -> None:
        for step in reversed(self._teardown):
            try:
                step()
            except Exception:
                # Teardown must not fail partway; best effort only.
                pass


def _match_board(key: str, boards: Sequence[Esp32Device]) -> Esp32Device | None:
    for board in boards:
        if key in (board.serial, board.port):
            return board
    hits = [b for b in boards if key in b.port or key in b.by_id]
    return hits[0] if len(hits) == 1 else None


def _match_card(key: str, cards: Mapping[str, CaptureDevice]) -> CaptureDevice | None:
    if key in cards:
        return cards[key]
    hits = [c for c in cards.values() if key in (c.by_path, c.video_dev)]
    return hits[0] if len(hits) == 1 else None


def build_rig(args: argparse.Namespace) -> Rig:
    """Wire seats, observers and the demo loop. Raises on bad config."""
    rig = Rig()
    serials = parse_mapping(args.serial, "PORT")
    width, height = (int(v) for v in args.resolution)
    if args.sim:
        observer = ActionObserver(FakeInputBackend(), rig.log, device_id="sim-0")
        rig.streams["sim-0"] = SeatStream(
            "sim-0", make_sim_refresh(), fps=args.fps, idle_fps=args.idle_fps
        )
        rig.streams["sim-0"].start()
        rig._teardown.append(rig.streams["sim-0"].close)
        _maybe_start_demo(rig, [(observer, args.demo if args.demo else 1.0)])
        return rig
    cards = {c.by_id: c for c in enumerate_capture_cards()}
    boards = enumerate_esp32()
    observed: list[tuple[ActionObserver, float]] = []
    wakers: dict[str, ActionObserver] = {}
    for seat_id, key in parse_mapping(args.seat, "VIDEO_DEV").items():
        card = _match_card(key, cards)
        if card is None:
            raise ValueError(f"no capture card matches {key!r}")
        source = UvcCaptureSource(card.video_dev, crop=not args.raw)
        source.start()
        rig._teardown.append(source.close)
        rig.streams[seat_id] = SeatStream(
            seat_id, source.refresh, fps=args.fps, idle_fps=args.idle_fps
        )
        rig.streams[seat_id].start()
        rig._teardown.append(rig.streams[seat_id].close)
        rig.raw = bool(args.raw)
        if seat_id in serials:
            board = _match_board(serials[seat_id], boards)
            if board is None:
                raise ValueError(f"no ESP32 board matches {serials[seat_id]!r}")
            try:
                handle = open_esp32_no_reset(board.port, baud=115200, timeout=1.0)
                hid = Esp32SerialBackend(handle, width, height)
                hid.handshake()
                hid.sync_resolution()
            except (OSError, RuntimeError, FarmError) as exc:
                raise RuntimeError(f"seat {seat_id}: board failed: {exc}") from exc
            observer = ActionObserver(hid, rig.log, device_id=seat_id)
            rig._teardown.append(hid.close)
            observed.append((observer, args.demo))
            wakers[seat_id] = observer
    if not rig.streams:
        raise ValueError("no seats: pass --seat ID=VIDEO_DEV or --sim")
    rig.watcher = WakeOnDark(
        rig.streams,
        wakers,
        dark_grace_s=args.wake_grace,
        cooldown_s=args.wake_cooldown,
    )
    rig.watcher.start()
    rig._teardown.append(rig.watcher.stop)
    _maybe_start_demo(
        rig, [(o, interval) for o, interval in observed if interval is not None]
    )
    return rig


def _maybe_start_demo(
    rig: Rig, observed: Sequence[tuple[ActionObserver, float]]
) -> None:
    """Opt-in traffic generator so the overlay has something to show."""
    stop = threading.Event()
    for observer, interval in observed:
        thread = threading.Thread(
            target=_demo_loop,
            args=(observer, interval, stop),
            daemon=True,
            name=f"demo-{id(observer)}",
        )
        thread.start()
    rig._teardown.append(stop.set)


def _demo_loop(
    observer: ActionObserver, interval_s: float, stop: threading.Event
) -> None:
    actions = demo_actions()
    index = 0
    while not stop.wait(interval_s):
        try:
            observer.perform(actions[index % len(actions)])
        except Exception as exc:
            # A demo hiccup must not kill the server; stop loudly instead.
            print(f"demo action failed ({exc}); stopping demo loop")
            return
        index += 1


def health_check(
    streams: Mapping[str, SeatStream],
    *,
    timeout_s: float = 10.0,
    poll_s: float = 0.2,
) -> dict[str, str]:
    """Verify every seat's HDMI path before the session: subscribe, wait for a
    first frame (LIVE) or a recorded failure (DARK), then unsubscribe so only
    the idle pump keeps polling. Deliberately check-only: the pump retries
    dark seats on its own, and a close/reopen cycle is not offered because
    the adapter treats closed as terminal and replugged nodes need
    re-resolution — neither justified without an observed case demanding it.
    Returns seat_id -> status."""
    subscribers = {seat_id: stream.subscribe() for seat_id, stream in streams.items()}
    try:
        deadline = time.monotonic() + timeout_s
        pending = set(streams)
        status: dict[str, str] = {}
        while pending and time.monotonic() < deadline:
            for seat_id in list(pending):
                stream = streams[seat_id]
                if stream.latest is not None:
                    status[seat_id] = "LIVE"
                    pending.discard(seat_id)
                elif stream.last_error is not None:
                    status[seat_id] = "DARK"
                    pending.discard(seat_id)
            time.sleep(poll_s)
        for seat_id in pending:
            status[seat_id] = "UNKNOWN"
        return status
    finally:
        for seat_id, subscriber in subscribers.items():
            streams[seat_id].unsubscribe(subscriber)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--fps", type=float, default=10.0)
    parser.add_argument("--idle-fps", type=float, default=1.0,
                        help="pump rate with no viewers: keeps HDMI hot")
    parser.add_argument("--wake-grace", type=float, default=30.0,
                        help="seconds of NO_SIGNAL before one automatic HOME key")
    parser.add_argument("--wake-cooldown", type=float, default=300.0,
                        help="minimum seconds between automatic wakes per seat")
    parser.add_argument("--seat", action="append", default=[], help="ID=VIDEO_DEV (repeatable)")
    parser.add_argument("--serial", action="append", default=[], help="ID=PORT, opt-in HID input (repeatable)")
    parser.add_argument("--resolution", nargs=2, type=int, default=[494, 1019], metavar=("W", "H"))
    parser.add_argument("--demo", type=float, default=None, metavar="SECONDS",
                        help="opt-in demo traffic between actions; off unless given")
    parser.add_argument("--sim", action="store_true", help="one synthetic seat, no hardware")
    parser.add_argument("--raw", action="store_true",
                        help="serve whole uncropped captures; no limits from the detector")
    args = parser.parse_args(argv)
    try:
        rig = build_rig(args)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"setup error: {exc}")
        return 2
    print(f"serving {len(rig.streams)} seat(s): {', '.join(rig.streams)}")
    print("checking HDMI paths before serving...")
    for seat_id, state in health_check(rig.streams).items():
        print(f"  {seat_id}: {state}")
    try:
        uvicorn.run(
            create_app(rig.streams, rig.log, raw=rig.raw),
            host=args.host,
            port=args.port,
            log_level="warning",
        )
    finally:
        rig.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
