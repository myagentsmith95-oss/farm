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
from typing import Any

import cv2
import numpy as np
import uvicorn

from farm.adapters.adb_backend import AdbBackend
from farm.adapters.adb_capture import AdbCaptureSource
from farm.adapters.adb_transport import SubprocessAdbTransport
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
from farm.contracts.event_log import Event
from farm.contracts.frame import Frame, FrameSource
from farm.contracts.models import InputMode
from farm.control.input_router import ActionObserver
from farm.registry.seat_config import load_seats_file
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
        seat_id = seat_id.strip()
        if seat_id in result:
            raise ValueError(f"duplicate seat id in {what} mapping: {seat_id!r}")
        result[seat_id] = value.strip()
    return result


def parse_seats(entries: Sequence[str]) -> dict[str, str]:
    """Parse repeated ID=VIDEO_DEV arguments into an ordered seat map."""
    return parse_mapping(entries, "VIDEO_DEV")


def resolve_seat_video(port_key: str) -> Callable[[], str | None]:
    """Re-resolve one seat's card to its current /dev node (C158).

    Matches by stable identity only (by-id, USB port key); a bare videoN
    from an old flags invocation deliberately resolves to nothing rather
    than risk grabbing a renumbered neighbor. None means the card is gone:
    the pump keeps failing loudly until it comes back.
    """
    def resolve() -> str | None:
        for card in enumerate_capture_cards():
            if port_key in (card.by_id, card.by_path):
                return card.video_dev
        return None

    return resolve


def parse_touch_comp(entries: Sequence[str]) -> dict[str, dict[str, float]]:
    """Parse repeatable ID=display_w,display_h,x_tr,x_sc,y_tr,y_sc into per-seat maps.

    Six floats per seat from `dumpsys input` for that seat's digitizer
    (C124). Empty input means no compensation (identity, current behavior).
    """
    result: dict[str, dict[str, float]] = {}
    for entry in entries or []:
        if "=" not in entry:
            raise ValueError(
                f"expected ID=display_w,display_h,x_tr,x_sc,y_tr,y_sc, got {entry!r}"
            )
        seat_id, spec = entry.split("=", 1)
        seat_id = seat_id.strip()
        if not seat_id or not spec.strip():
            raise ValueError(f"empty side in touch-comp mapping {entry!r}")
        if seat_id in result:
            raise ValueError(f"duplicate seat id in touch-comp mapping: {seat_id!r}")
        try:
            vals = [float(v) for v in spec.split(",")]
        except ValueError:
            raise ValueError(f"touch-comp needs six numbers, got {spec!r}")
        if (
            len(vals) != 6
            or vals[0] <= 0
            or vals[1] <= 0
            or vals[3] == 0
            or vals[5] == 0
        ):
            raise ValueError(
                f"touch-comp needs display_w>0,display_h>0,scales!=0, got {spec!r}"
            )
        keys = (
            "display_w",
            "display_h",
            "x_translate",
            "x_scale",
            "y_translate",
            "y_scale",
        )
        result[seat_id] = dict(zip(keys, vals))
    return result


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
            img,
            f"sim {counter}",
            (20, 60),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.5,
            (255, 255, 255),
            2,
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
    backends: dict[str, Any] = field(default_factory=dict)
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


def sync_seat_geometry(
    streams: Mapping[str, SeatStream],
    backends: Mapping[str, Any],
    timeout_s: float = 8.0,
) -> list[str]:
    """Sync each serial seat's RES to its measured crop; returns log lines.

    Must run before the watcher/demo threads start: RES is a serial command
    and the backend contract is single-caller. Seats with no fresh frame
    (dark) keep the configured RES and are reported, not failed. ADB
    backends have no RES to sync and are skipped.
    """
    notes: list[str] = []
    deadline = time.monotonic() + timeout_s
    for seat_id, backend in backends.items():
        if not hasattr(backend, "sync_resolution"):
            notes.append(f"{seat_id}: ADB backend, no RES sync")
            continue
        stream = streams.get(seat_id)
        frame = None
        while time.monotonic() < deadline and frame is None:
            latest = stream.latest if stream is not None else None
            if latest is not None and latest.area is not None:
                frame = latest
            else:
                time.sleep(0.05)
        if frame is None or frame.area is None:
            notes.append(f"{seat_id}: no frame yet, keeping configured RES")
            continue
        x0, y0, x1, y1 = frame.area
        width, height = x1 - x0 + 1, y1 - y0 + 1
        if (width, height) == (backend.width, backend.height):
            notes.append(f"{seat_id}: RES already {width}x{height}")
            continue
        try:
            backend.sync_resolution(width, height)
        except (OSError, RuntimeError, FarmError) as exc:
            raise RuntimeError(f"seat {seat_id}: RES sync failed: {exc}") from exc
        notes.append(f"{seat_id}: RES synced to measured crop {width}x{height}")
    return notes


def report_versions(backends: Mapping[str, Any]) -> list[str]:
    """One human-readable line per board: identity or mismatch warning."""
    lines: list[str] = []
    for seat_id, backend in backends.items():
        if getattr(backend, "mode", None) == InputMode.ADB:
            lines.append(
                f"{seat_id}: adb {getattr(backend, 'serial', '?')} "
                f"{getattr(backend, 'display_w', '?')}x{getattr(backend, 'display_h', '?')}"
            )
        elif getattr(backend, "version_mismatch", None):
            lines.append(f"{seat_id}: WARNING {backend.version_mismatch}")
        else:
            fw = getattr(backend, "firmware_version", None) or "unknown"
            proto = (
                f" {backend.protocol_version}"
                if getattr(backend, "protocol_version", None)
                else ""
            )
            lines.append(f"{seat_id}: firmware {fw}{proto}")
    return lines


def build_rig(args: argparse.Namespace) -> Rig:
    """Wire seats, observers and the demo loop. Raises on bad config."""
    log_path = getattr(args, "event_log", None)
    if log_path:
        sink, close_sink = _file_sink(log_path)
    else:
        sink, close_sink = None, None
    rig = Rig(log=InMemoryEventLog(max_events=10_000, sink=sink))
    if close_sink is not None:
        rig._teardown.append(close_sink)
    try:
        if getattr(args, "seats_file", None):
            observed, wakers = _build_rig_from_configs(rig, args)
        else:
            observed, wakers = _build_rig_from_flags(rig, args)
        if not rig.streams:
            raise ValueError("no seats: pass --seat ID=VIDEO_DEV or --sim")
        if args.resync:
            for note in sync_seat_geometry(rig.streams, rig.backends):
                print(f"  {note}")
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
    except Exception:
        rig.close()
        raise


def _build_rig_from_flags(
    rig: Rig, args: argparse.Namespace
) -> tuple[list[tuple[ActionObserver, float]], dict[str, ActionObserver]]:
    """Legacy CLI-flag wiring: global RES for every HID seat."""
    serials = parse_mapping(args.serial, "PORT")
    touch_comps = parse_touch_comp(getattr(args, "touch_comp", []))
    width, height = (int(v) for v in args.resolution)
    if args.sim:
        observer = ActionObserver(FakeInputBackend(), rig.log, device_id="sim-0")
        rig.streams["sim-0"] = SeatStream(
            "sim-0", make_sim_refresh(), fps=args.fps, idle_fps=args.idle_fps
        )
        rig.streams["sim-0"].start()
        rig._teardown.append(rig.streams["sim-0"].close)
        return [(observer, args.demo if args.demo else 1.0)], {}
    cards = {c.by_id: c for c in enumerate_capture_cards()}
    boards = enumerate_esp32()
    observed: list[tuple[ActionObserver, float]] = []
    wakers: dict[str, ActionObserver] = {}
    for seat_id, key in parse_mapping(args.seat, "VIDEO_DEV").items():
        card = _match_card(key, cards)
        if card is None:
            raise ValueError(f"no capture card matches {key!r}")
        source = UvcCaptureSource(
            card.video_dev, crop=not args.raw, resolve=resolve_seat_video(key)
        )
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
                hid = Esp32SerialBackend(
                    handle,
                    width,
                    height,
                    strict_version=args.strict_version,
                    touch_comp=touch_comps.get(seat_id),
                )
                hid.handshake()
                hid.sync_resolution()
            except (OSError, RuntimeError, FarmError) as exc:
                raise RuntimeError(f"seat {seat_id}: board failed: {exc}") from exc
            rig.backends[seat_id] = hid
            observer = ActionObserver(hid, rig.log, device_id=seat_id)
            rig._teardown.append(hid.close)
            observed.append((observer, args.demo))
            wakers[seat_id] = observer
    return observed, wakers


def _build_rig_from_configs(
    rig: Rig, args: argparse.Namespace
) -> tuple[list[tuple[ActionObserver, float]], dict[str, ActionObserver]]:
    """Seats-file wiring: per-seat RES/comp/display, HID and/or ADB seats.

    Single-backend-per-seat for now: the primary is the first available mode
    in profile order; a dual-mode seat's fallback is noted and ignored (the
    per-action router in control/ covers it once observers route through it).
    """
    seats = load_seats_file(args.seats_file)
    cards = {c.by_id: c for c in enumerate_capture_cards()}
    boards = enumerate_esp32()
    observed: list[tuple[ActionObserver, float]] = []
    wakers: dict[str, ActionObserver] = {}
    for seat in seats:
        if seat.video_dev is not None:
            card = _match_card(seat.video_dev, cards)
            if card is None:
                raise ValueError(f"no capture card matches {seat.video_dev!r}")
            source: Any = UvcCaptureSource(
                card.video_dev,
                crop=not args.raw,
                resolve=resolve_seat_video(seat.video_dev),
            )
        elif seat.adb_serial is not None:
            source = AdbCaptureSource(
                seat.adb_serial,
                SubprocessAdbTransport(
                    seat.adb_serial, getattr(args, "adb_bin", "adb")
                ),
            )
        else:
            raise ValueError(f"seat {seat.device_id}: no video_dev or adb_serial")
        source.start()
        rig._teardown.append(source.close)
        rig.streams[seat.device_id] = SeatStream(
            seat.device_id, source.refresh, fps=args.fps, idle_fps=args.idle_fps
        )
        rig.streams[seat.device_id].start()
        rig._teardown.append(rig.streams[seat.device_id].close)
        rig.raw = bool(args.raw)
        candidates: dict[InputMode, Any] = {}
        if InputMode.HID in seat.input_modes and seat.board_serial is not None:
            board = _match_board(seat.board_serial, boards)
            if board is None:
                raise ValueError(f"no ESP32 board matches {seat.board_serial!r}")
            try:
                handle = open_esp32_no_reset(board.port, baud=115200, timeout=1.0)
                comp = seat.touch_comp.model_dump() if seat.touch_comp else None
                hid = Esp32SerialBackend(
                    handle,
                    seat.res_w,
                    seat.res_h,
                    strict_version=args.strict_version,
                    touch_comp=comp,
                )
                hid.handshake()
                hid.sync_resolution()
            except (OSError, RuntimeError, FarmError) as exc:
                raise RuntimeError(
                    f"seat {seat.device_id}: board failed: {exc}"
                ) from exc
            candidates[InputMode.HID] = hid
            rig._teardown.append(hid.close)
        if InputMode.ADB in seat.input_modes and seat.adb_serial is not None:
            assert seat.display_w is not None and seat.display_h is not None
            adb = AdbBackend(
                seat.adb_serial,
                seat.display_w,
                seat.display_h,
                adb_bin=getattr(args, "adb_bin", "adb"),
            )
            candidates[InputMode.ADB] = adb
        primary: Any | None = None
        for mode in seat.input_modes:
            if mode in candidates:
                primary = candidates[mode]
                break
        if primary is None:
            raise ValueError(
                f"seat {seat.device_id}: no backend for {list(seat.input_modes)!r}"
            )
        if len(candidates) > 1:
            print(
                f"  {seat.device_id}: dual-mode, primary is {primary.mode.value} (fallback not routed yet)"
            )
        rig.backends[seat.device_id] = primary
        serial_for_log = seat.device_serial
        if serial_for_log is None and InputMode.ADB in seat.input_modes:
            # ADB addresses the handset directly: the transport serial IS the
            # phone serial. HID seats need the human-recorded device_serial.
            serial_for_log = seat.adb_serial
        observer = ActionObserver(
            primary, rig.log, device_id=seat.device_id, device_serial=serial_for_log
        )
        observed.append((observer, args.demo))
        wakers[seat.device_id] = observer
    return observed, wakers


def _file_sink(path: str) -> tuple[Callable[[Event], None], Callable[[], None]]:
    """Append-only JSONL sink for the live log; safe to share across threads."""
    lock = threading.Lock()
    handle = open(path, "a", encoding="utf-8")

    def sink(event: Event) -> None:
        line = event.model_dump_json() + "\n"
        with lock:
            handle.write(line)
            handle.flush()

    def close() -> None:
        with lock:
            handle.close()

    return sink, close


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
    timeout_s: float = 25.0,
    poll_s: float = 0.2,
) -> dict[str, str]:
    """Verify every seat's HDMI path before the session: subscribe, wait for a
    first frame (LIVE) or a recorded failure (DARK), then unsubscribe so only
    the idle pump keeps polling. Deliberately check-only: the pump retries
    dark seats on its own, and a close/reopen cycle is not offered because
    the adapter treats closed as terminal and replugged nodes need
    re-resolution — neither justified without an observed case demanding it.
    The budget exceeds the adapter's signal timeout so a dark seat reports
    DARK rather than UNKNOWN; a recorded error wins over a stale frame so a
    seat that died after its first frame does not read LIVE.
    Returns seat_id -> status."""
    subscribers = {seat_id: stream.subscribe() for seat_id, stream in streams.items()}
    try:
        deadline = time.monotonic() + timeout_s
        pending = set(streams)
        status: dict[str, str] = {}
        while pending and time.monotonic() < deadline:
            for seat_id in list(pending):
                stream = streams[seat_id]
                if stream.last_error is not None:
                    status[seat_id] = "DARK"
                    pending.discard(seat_id)
                elif stream.latest is not None:
                    status[seat_id] = "LIVE"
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
    parser.add_argument(
        "--idle-fps",
        type=float,
        default=1.0,
        help="pump rate with no viewers: keeps HDMI hot",
    )
    parser.add_argument(
        "--wake-grace",
        type=float,
        default=30.0,
        help="seconds of NO_SIGNAL before one automatic HOME key",
    )
    parser.add_argument(
        "--wake-cooldown",
        type=float,
        default=300.0,
        help="minimum seconds between automatic wakes per seat",
    )
    parser.add_argument(
        "--seat", action="append", default=[], help="ID=VIDEO_DEV (repeatable)"
    )
    parser.add_argument(
        "--serial",
        action="append",
        default=[],
        help="ID=PORT, opt-in HID input (repeatable)",
    )
    parser.add_argument(
        "--resolution", nargs=2, type=int, default=[494, 1019], metavar=("W", "H")
    )
    parser.add_argument(
        "--demo",
        type=float,
        default=None,
        metavar="SECONDS",
        help="opt-in demo traffic between actions; off unless given",
    )
    parser.add_argument(
        "--strict-version",
        action="store_true",
        help="refuse to run seats whose firmware identity mismatches",
    )
    parser.add_argument(
        "--resync",
        action="store_true",
        help="re-sync each seat's RES to its measured crop at startup; "
        "off by default so calibrated coordinates keep working",
    )
    parser.add_argument(
        "--touch-comp",
        action="append",
        default=[],
        help="ID=display_w,display_h,x_tr,x_sc,y_tr,y_sc (repeatable): "
        "per-seat external-viewport compensation from `dumpsys input` (C124); "
        "omitted seats stay identity",
    )
    parser.add_argument(
        "--seats-file",
        default=None,
        help="YAML rig file (per-seat RES/comp/display/modes); "
        "replaces --seat/--serial/--resolution/--touch-comp when given",
    )
    parser.add_argument(
        "--adb-bin", default="adb", help="ADB binary for seats-file ADB seats"
    )
    parser.add_argument(
        "--event-log",
        default=None,
        metavar="PATH",
        help="append every log event as JSONL (traceable track on disk)",
    )
    parser.add_argument(
        "--sim", action="store_true", help="one synthetic seat, no hardware"
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="serve whole uncropped captures; no limits from the detector",
    )
    args = parser.parse_args(argv)
    if args.demo is not None and args.demo <= 0:
        parser.error("--demo must be a positive number of seconds")
    try:
        rig = build_rig(args)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"setup error: {exc}")
        return 2
    print(f"serving {len(rig.streams)} seat(s): {', '.join(rig.streams)}")
    for line in report_versions(rig.backends):
        print(f"  {line}")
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
