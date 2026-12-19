#!/usr/bin/env python3
"""Seat action tool: tap / swipe / key on one named seat over HID.

Coordinates are display pixels from the seat's rig config (1080x2220).
`tap-full` takes full-frame pixels (as seen in /frame/<seat>) and maps them
through that fresh frame's own X-Frame-Area header — never a guessed crop.
Every call fetches a fresh frame first (console must be up), then opens the
seat's board from the rig file, re-handshakes and re-sends RES before
injecting. `--dry-run` prints the normalized action without opening the
board; `--verify-change` compares frame hashes before/after the action.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.contracts.actions import Key, KeyCode, Swipe, Tap  # noqa: E402
from farm.registry.seat_config import SeatConfig, load_seats_file  # noqa: E402

DEFAULT_DISPLAY_W = 1080
DEFAULT_DISPLAY_H = 2220


def _display_dims(seat: SeatConfig) -> tuple[int, int]:
    return (
        int(seat.display_w or DEFAULT_DISPLAY_W),
        int(seat.display_h or DEFAULT_DISPLAY_H),
    )


def build_tap(seat: SeatConfig, dx: float, dy: float) -> Tap:
    dw, dh = _display_dims(seat)
    return Tap(x=dx / dw, y=dy / dh)


def build_tap_full(seat: SeatConfig, frame: Any, fx: float, fy: float) -> Tap:
    if getattr(frame, "area", None) is None:
        raise ValueError("frame carries no area (X-Frame-Area); refusing to guess")
    dw, dh = _display_dims(seat)
    dx, dy = frame.full_to_display(fx, fy, dw, dh)
    return build_tap(seat, dx, dy)


def build_swipe(
    seat: SeatConfig, x1: float, y1: float, x2: float, y2: float, ms: int
) -> Swipe:
    dw, dh = _display_dims(seat)
    return Swipe(x1=x1 / dw, y1=y1 / dh, x2=x2 / dw, y2=y2 / dh, duration_ms=ms)


def build_key(code: str, count: int = 1) -> Key:
    try:
        key_code = KeyCode(code.upper())
    except ValueError as exc:
        raise ValueError(f"unknown key code {code!r}") from exc
    return Key(code=key_code, count=count)


def match_board(key: str, boards: Sequence[Any]) -> Any | None:
    for board in boards:
        if key in (board.serial, board.port, board.by_id):
            return board
    hits = [b for b in boards if key in b.port or key in b.by_id]
    return hits[0] if len(hits) == 1 else None


def fetch_view(console_url: str, seat_id: str) -> Any:
    from farm.vision.frames import fetch_frame

    return fetch_frame(console_url, seat_id)


def open_backend_for_seat(seat: SeatConfig) -> Any:
    from farm.adapters.esp32_serial import Esp32SerialBackend, open_esp32_no_reset
    from farm.adapters.udev import enumerate_esp32

    if seat.board_serial is None:
        raise RuntimeError(f"seat {seat.device_id} has no board_serial")
    board = match_board(seat.board_serial, enumerate_esp32())
    if board is None:
        raise RuntimeError(f"no ESP32 board matches {seat.board_serial!r}")
    handle = open_esp32_no_reset(board.port, baud=115200, timeout=1.0)
    comp = seat.touch_comp.model_dump() if seat.touch_comp else None
    return Esp32SerialBackend(
        handle,
        width=seat.res_w,
        height=seat.res_h,
        timeout_s=20.0,
        touch_comp=comp,
    )


def _load_seat(seats_file: str, seat_id: str) -> SeatConfig:
    for seat in load_seats_file(seats_file):
        if seat.device_id == seat_id:
            return seat
    raise KeyError(seat_id)


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seat", required=True, help="seat id from rig.yaml")
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the planned action only"
    )
    parser.add_argument(
        "--verify-change",
        action="store_true",
        help="compare fresh frame hashes before/after the action",
    )
    parser.add_argument("--settle", type=float, default=1.2)
    sub = parser.add_subparsers(dest="command", required=True)
    tap = sub.add_parser("tap", help="tap display pixel (1080x2220)")
    tap.add_argument("x", type=float)
    tap.add_argument("y", type=float)
    tap_full = sub.add_parser(
        "tap-full", help="tap full-frame pixel (mapped via X-Frame-Area)"
    )
    tap_full.add_argument("x", type=float)
    tap_full.add_argument("y", type=float)
    swipe = sub.add_parser("swipe", help="swipe display pixels")
    swipe.add_argument("x1", type=float)
    swipe.add_argument("y1", type=float)
    swipe.add_argument("x2", type=float)
    swipe.add_argument("y2", type=float)
    swipe.add_argument("ms", type=int)
    key = sub.add_parser("key", help="press a HID key")
    key.add_argument("code", help="HOME|BACK|ENTER|DEL")
    key.add_argument("--count", type=int, default=1)
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch: Callable[[str, str], Any] | None = None,
    open_backend: Callable[[SeatConfig], Any] | None = None,
    load_seat: Callable[[str, str], SeatConfig] | None = None,
) -> int:
    args = _parse(argv)
    fetch = fetch or fetch_view
    open_backend = open_backend or open_backend_for_seat
    load_seat_fn = load_seat or _load_seat
    try:
        seat = load_seat_fn(args.seats_file, args.seat)
    except KeyError:
        print(f"unknown seat: {args.seat}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"setup error: {exc}", file=sys.stderr)
        return 2
    try:
        before = fetch(args.console, seat.device_id)
    except Exception as exc:  # noqa: BLE001 - report and fail closed
        print(f"frame unavailable: {exc}", file=sys.stderr)
        return 1
    try:
        if args.command == "tap":
            action: Any = build_tap(seat, args.x, args.y)
        elif args.command == "tap-full":
            action = build_tap_full(seat, before, args.x, args.y)
        elif args.command == "swipe":
            action = build_swipe(seat, args.x1, args.y1, args.x2, args.y2, args.ms)
        else:
            action = build_key(args.code, args.count)
    except ValueError as exc:
        print(f"bad action: {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        print(f"DRY-RUN {action.model_dump_json()}")
        return 0
    backend = None
    try:
        backend = open_backend(seat)
        backend.handshake()
        backend.sync_resolution()
        backend.perform(action)
    except Exception as exc:  # noqa: BLE001 - one line failure, no traceback
        print(f"action failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if backend is not None:
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass
    print(f"{action.kind.upper()} DONE")
    if args.verify_change:
        if args.settle > 0:
            time.sleep(args.settle)
        try:
            after = fetch(args.console, seat.device_id)
        except Exception as exc:  # noqa: BLE001
            print(f"post-frame unavailable: {exc}", file=sys.stderr)
            return 1
        changed = _hash(before.jpeg) != _hash(after.jpeg)
        print(
            f"CHANGE {'yes' if changed else 'no'} ({_hash(before.jpeg)} -> {_hash(after.jpeg)})"
        )
        if not changed:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
