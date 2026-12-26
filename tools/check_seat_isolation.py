#!/usr/bin/env python3
"""Verify physical and software isolation between seats before parallel runs.

Read-only by default: validates seat config uniqueness, board/card mapping,
console seat status, fresh frames and configured visual identities.

Optional controlled checks:
  --live-handshake  open every seat board concurrently and perform PING/RES
  --live-home       additionally send KEY HOME twice on every seat concurrently

No app search, booking or payment action is performed. Exit 0 means isolation
checks passed (warnings are printed but do not fail unless errors exist).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.adapters.console_frames import fetch_frame  # noqa: E402
from farm.adapters.udev import (  # noqa: E402
    CaptureDevice,
    Esp32Device,
    enumerate_capture_cards,
    enumerate_esp32,
)
from farm.contracts.actions import Key, KeyCode  # noqa: E402
from farm.contracts.frame import Frame  # noqa: E402
from farm.contracts.models import InputMode  # noqa: E402
from farm.diag import visual_id  # noqa: E402
from farm.registry.seat_config import SeatConfig, load_seats_file  # noqa: E402
from tools import seat_ctl  # noqa: E402


def _match_board(
    key: str, boards: Sequence[Esp32Device]
) -> Esp32Device | None:
    for board in boards:
        if key in (board.serial, board.port, board.by_id):
            return board
    hits = [
        board for board in boards if key in board.port or key in board.by_id
    ]
    return hits[0] if len(hits) == 1 else None


def _match_card(
    key: str, cards: Sequence[CaptureDevice]
) -> CaptureDevice | None:
    for card in cards:
        if key in (card.by_id, card.by_path, card.video_dev):
            return card
    hits = [
        card
        for card in cards
        if key in card.by_id or key in card.by_path
    ]
    return hits[0] if len(hits) == 1 else None


def validate_topology(
    seats: Sequence[SeatConfig],
    boards: Sequence[Esp32Device],
    cards: Sequence[CaptureDevice],
) -> tuple[list[str], list[str], list[dict[str, object]]]:
    """Pure uniqueness + device-resolution checks for all configured seats."""
    errors: list[str] = []
    warnings: list[str] = []
    details: list[dict[str, object]] = []
    if len(seats) < 2:
        warnings.append("fewer than two seats configured; nothing to parallelize")
    seen_ids: set[str] = set()
    seen_board_config: dict[str, str] = {}
    seen_video_config: dict[str, str] = {}
    seen_adb: dict[str, str] = {}
    seen_board_node: dict[str, str] = {}
    seen_card_node: dict[str, str] = {}
    for seat in seats:
        seat_id = seat.device_id
        if seat_id in seen_ids:
            errors.append(f"duplicate device_id: {seat_id}")
        seen_ids.add(seat_id)
        detail: dict[str, object] = {
            "device_id": seat_id,
            "input_modes": [mode.value for mode in seat.input_modes],
            "board_serial": seat.board_serial,
            "video_dev": seat.video_dev,
            "adb_serial": seat.adb_serial,
        }
        if seat.board_serial:
            other = seen_board_config.get(seat.board_serial)
            if other is not None:
                errors.append(
                    f"{seat_id}: board_serial {seat.board_serial!r} "
                    f"also used by {other}"
                )
            seen_board_config[seat.board_serial] = seat_id
            board = _match_board(seat.board_serial, boards)
            if board is None:
                errors.append(
                    f"{seat_id}: board {seat.board_serial!r} not found"
                )
            else:
                detail["board"] = {
                    "serial": board.serial,
                    "by_id": board.by_id,
                    "port": board.port,
                }
                node_key = board.port or board.serial
                other = seen_board_node.get(node_key)
                if other is not None:
                    errors.append(
                        f"{seat_id}: board node {node_key!r} also used by {other}"
                    )
                seen_board_node[node_key] = seat_id
        elif InputMode.HID in seat.input_modes:
            errors.append(f"{seat_id}: HID seat has no board_serial")

        if seat.video_dev:
            other = seen_video_config.get(seat.video_dev)
            if other is not None:
                errors.append(
                    f"{seat_id}: video_dev {seat.video_dev!r} also used by {other}"
                )
            seen_video_config[seat.video_dev] = seat_id
            card = _match_card(seat.video_dev, cards)
            if card is None:
                errors.append(
                    f"{seat_id}: capture device {seat.video_dev!r} not found"
                )
            else:
                detail["card"] = {
                    "by_id": card.by_id,
                    "by_path": card.by_path,
                    "video_dev": card.video_dev,
                }
                other = seen_card_node.get(card.video_dev)
                if other is not None:
                    errors.append(
                        f"{seat_id}: capture node {card.video_dev!r} "
                        f"also used by {other}"
                    )
                seen_card_node[card.video_dev] = seat_id
        elif InputMode.HID in seat.input_modes:
            errors.append(f"{seat_id}: HID seat has no video_dev")

        if seat.adb_serial:
            other = seen_adb.get(seat.adb_serial)
            if other is not None:
                errors.append(
                    f"{seat_id}: adb_serial {seat.adb_serial!r} also used by {other}"
                )
            seen_adb[seat.adb_serial] = seat_id
        details.append(detail)
    return errors, warnings, details


def check_console_and_frames(
    seats: Sequence[SeatConfig],
    console_status: Mapping[str, object],
    frames: Mapping[str, Frame],
    *,
    max_frame_age_s: float = 5.0,
) -> tuple[list[str], list[str], dict[str, object]]:
    """Validate every seat is served, fresh and visually matches its profile."""
    errors: list[str] = []
    warnings: list[str] = []
    raw_seats = console_status.get("seats")
    rows = raw_seats if isinstance(raw_seats, list) else []
    status_by_id = {
        str(item.get("id")): item
        for item in rows
        if isinstance(item, dict) and item.get("id") is not None
    }
    details: dict[str, object] = {}
    for seat in seats:
        seat_id = seat.device_id
        status = status_by_id.get(seat_id)
        seat_detail: dict[str, object] = {}
        if status is None:
            errors.append(f"{seat_id}: missing from console /api/seats")
        else:
            seat_detail["status"] = status.get("status")
            seat_detail["last_frame_age_s"] = status.get("last_frame_age_s")
            if status.get("last_error"):
                errors.append(f"{seat_id}: console error: {status['last_error']}")
            age = status.get("last_frame_age_s")
            if not isinstance(age, (int, float)) or age > max_frame_age_s:
                errors.append(
                    f"{seat_id}: frame age {age!r}s exceeds {max_frame_age_s}s"
                )
        frame = frames.get(seat_id)
        if frame is None:
            errors.append(f"{seat_id}: no frame fetched from console")
        else:
            seat_detail["frame"] = {
                "width": frame.width,
                "height": frame.height,
                "area": frame.area,
            }
            if seat.visual_id is not None:
                observed = visual_id.measure_visual_id(frame.data, frame.area)
                result = visual_id.check_visual_id(
                    seat.visual_id.hue,
                    seat.visual_id.hue_tolerance,
                    seat.visual_id.sat_min,
                    observed,
                )
                seat_detail["visual"] = {
                    "result": result,
                    "observed_hue": observed.hue if observed else None,
                    "sat_fraction": observed.sat_fraction if observed else None,
                    "expected_hue": seat.visual_id.hue,
                }
                if result == "mismatch":
                    errors.append(
                        f"{seat_id}: visual identity mismatch "
                        f"(observed {observed.hue:.1f} vs {seat.visual_id.hue:.1f})"
                    )
                elif result == "unknown":
                    warnings.append(
                        f"{seat_id}: visual identity unmeasurable "
                        "(app open/dark screen?)"
                    )
        details[seat_id] = seat_detail
    return errors, warnings, details


def check_live_seats(
    seats: Sequence[SeatConfig],
    *,
    open_backend: Callable[[SeatConfig], Any],
    send_home: bool = False,
) -> tuple[list[str], dict[str, object]]:
    """Open every seat concurrently; optional safe HOME key isolation test."""

    def one(seat: SeatConfig) -> tuple[str, str | None]:
        backend = None
        try:
            backend = open_backend(seat)
            backend.handshake()
            sync = getattr(backend, "sync_resolution", None)
            if callable(sync):
                sync()
            if send_home:
                backend.perform(Key(code=KeyCode.HOME, count=2))
            return seat.device_id, None
        except Exception as exc:  # noqa: BLE001 - report per-seat failure
            return seat.device_id, f"{type(exc).__name__}: {exc}"
        finally:
            if backend is not None:
                try:
                    backend.close()
                except Exception:
                    pass

    errors: list[str] = []
    details: dict[str, object] = {}
    workers = max(1, len(seats))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {seat.device_id: pool.submit(one, seat) for seat in seats}
        for seat in seats:
            seat_id, error = futures[seat.device_id].result()
            details[seat_id] = {
                "ok": error is None,
                "error": error,
                "home_sent": bool(send_home and error is None),
            }
            if error is not None:
                errors.append(f"{seat_id}: live board check failed: {error}")
    return errors, details


def _fetch_console_status(console_url: str, timeout_s: float = 3.0) -> dict[str, object]:
    url = console_url.rstrip("/") + "/api/seats"
    with urllib.request.urlopen(url, timeout=timeout_s) as response:
        parsed = json.loads(response.read().decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("console /api/seats did not return an object")
    return parsed


def main(
    argv: Sequence[str] | None = None,
    *,
    load_seats: Callable[[str], list[SeatConfig]] | None = None,
    boards_fn: Callable[[], Sequence[Esp32Device]] | None = None,
    cards_fn: Callable[[], Sequence[CaptureDevice]] | None = None,
    console_status_fn: Callable[[str], Mapping[str, object]] | None = None,
    fetch_fn: Callable[[str, str], Frame] | None = None,
    open_backend: Callable[[SeatConfig], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--max-frame-age", type=float, default=5.0)
    parser.add_argument("--live-handshake", action="store_true")
    parser.add_argument("--live-home", action="store_true")
    args = parser.parse_args(argv)

    seats_loader = load_seats or load_seats_file
    try:
        seats = seats_loader(args.seats_file)
    except (OSError, ValueError) as exc:
        print(f"setup error: {exc}", file=sys.stderr)
        return 2

    errors: list[str] = []
    warnings: list[str] = []
    boards = tuple((boards_fn or enumerate_esp32)())
    cards = tuple((cards_fn or enumerate_capture_cards)())
    topo_errors, topo_warnings, topo_details = validate_topology(
        seats, boards, cards
    )
    errors.extend(topo_errors)
    warnings.extend(topo_warnings)

    console_details: dict[str, object] = {}
    console = args.console.rstrip("/")
    try:
        status = (console_status_fn or _fetch_console_status)(console)
        frames: dict[str, Frame] = {}
        fetch = fetch_fn or fetch_frame
        for seat in seats:
            try:
                frames[seat.device_id] = fetch(console, seat.device_id)
            except Exception as exc:  # noqa: BLE001 - reported below
                warnings.append(f"{seat.device_id}: frame fetch failed: {exc}")
        console_errors, console_warnings, console_details = (
            check_console_and_frames(
                seats,
                status,
                frames,
                max_frame_age_s=args.max_frame_age,
            )
        )
        errors.extend(console_errors)
        warnings.extend(console_warnings)
    except Exception as exc:  # noqa: BLE001 - console unavailable is an error
        errors.append(f"console check failed: {type(exc).__name__}: {exc}")

    live_details: dict[str, object] = {}
    send_home = bool(args.live_home)
    if args.live_handshake or args.live_home:
        live_errors, live_details = check_live_seats(
            seats,
            open_backend=open_backend or seat_ctl.open_backend_for_seat,
            send_home=send_home,
        )
        errors.extend(live_errors)
        if send_home and not live_errors:
            sleep(1.5)
            try:
                status_after = (console_status_fn or _fetch_console_status)(console)
                frames_after: dict[str, Frame] = {}
                fetch = fetch_fn or fetch_frame
                for seat in seats:
                    try:
                        frames_after[seat.device_id] = fetch(
                            console, seat.device_id
                        )
                    except Exception as exc:  # noqa: BLE001
                        warnings.append(
                            f"{seat.device_id}: post-home frame fetch failed: "
                            f"{exc}"
                        )
                after_errors, after_warnings, after_details = (
                    check_console_and_frames(
                        seats,
                        status_after,
                        frames_after,
                        max_frame_age_s=args.max_frame_age,
                    )
                )
                errors.extend(
                    f"post-home: {item}" for item in after_errors
                )
                warnings.extend(
                    f"post-home: {item}" for item in after_warnings
                )
                live_details["post_home_console"] = after_details
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    f"post-home console check failed: "
                    f"{type(exc).__name__}: {exc}"
                )

    ok = not errors
    summary = {
        "tool": "check_seat_isolation",
        "ok": ok,
        "seats_file": args.seats_file,
        "seats": [seat.device_id for seat in seats],
        "console": console,
        "errors": list(errors),
        "warnings": list(warnings),
        "topology": topo_details,
        "console_checks": console_details,
        "live": live_details,
        "live_handshake": bool(args.live_handshake or args.live_home),
        "live_home": send_home,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
