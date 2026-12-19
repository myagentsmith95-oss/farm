#!/usr/bin/env python3
"""End-to-end app flow proof: Home -> drawer -> find icon -> tap -> verify -> Home.

Wires the real stack together on one seat: console frame fetch, enrolled icon
template (TemplateResolver), run_flow's find-tap-verify step, HID taps through
the seat tool's board backend, and JSONL receipts under var/log/receipts/.
The flow stops at the first unproven step; nothing taps blind.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from farm.registry.seat_config import SeatConfig  # noqa: E402
from farm.runner.loop import append_receipt  # noqa: E402
from farm.runner.navigate import Step, run_flow  # noqa: E402
from farm.runner.resolvers import TemplateResolver  # noqa: E402
from farm.vision.frames import FrameView, fetch_frame  # noqa: E402
from tools import seat_ctl  # noqa: E402

NAV_HOME = (538, 2128)
DRAWER_SWIPE = (540, 1900, 540, 500, 300)


def _decode_gray(jpeg: bytes) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise RuntimeError("frame decode failed")
    return img


def frame_supplier(
    console_url: str, seat_id: str, fetch: Callable[[str, str], FrameView]
) -> Callable[[], tuple[np.ndarray, FrameView]]:
    def supply() -> tuple[np.ndarray, FrameView]:
        view = fetch(console_url, seat_id)
        return _decode_gray(view.jpeg), view

    return supply


def wait_until_visible(
    fetch: Callable[[str, str], FrameView],
    console_url: str,
    seat_id: str,
    app: str,
    *,
    attempts: int = 12,
    poll_s: float = 0.4,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Poll fresh frames until the app icon resolves (drawer animation/lag safe)."""
    resolver = TemplateResolver(app, library="icons")
    for index in range(max(1, attempts)):
        view = fetch(console_url, seat_id)
        if resolver.resolve(_decode_gray(view.jpeg), view) is not None:
            return True
        if index < attempts - 1:
            sleep(poll_s)
    return False


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch: Callable[[str, str], FrameView] | None = None,
    open_backend: Callable[[SeatConfig], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seat", required=True)
    parser.add_argument("--app", required=True, help="enrolled icon name")
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--log", default=None)
    parser.add_argument("--settle", type=float, default=5.0)
    parser.add_argument("--tries", type=int, default=2)
    args = parser.parse_args(argv)
    log_path = args.log or f"var/log/receipts/e2e_{args.seat}_{args.app}.jsonl"
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    try:
        seat = seat_ctl._load_seat(args.seats_file, args.seat)
    except KeyError:
        print(f"unknown seat: {args.seat}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"setup error: {exc}", file=sys.stderr)
        return 2
    fetch_frame_fn = fetch or fetch_frame
    opener = open_backend or seat_ctl.open_backend_for_seat
    backend = None
    result: dict[str, object] = {"ok": False, "failed_step": None, "receipts": []}
    try:
        try:
            backend = opener(seat)
            backend.handshake()
            backend.sync_resolution()
        except Exception as exc:  # noqa: BLE001 - report and fail closed
            print(f"backend unavailable: {exc}", file=sys.stderr)
            return 1

        def tap_display(dx: float, dy: float) -> None:
            backend.perform(seat_ctl.build_tap(seat, dx, dy))

        def swipe_display(x1: float, y1: float, x2: float, y2: float, ms: int) -> None:
            backend.perform(seat_ctl.build_swipe(seat, x1, y1, x2, y2, ms))

        try:
            tap_display(*NAV_HOME)
            sleep(1.0)
            swipe_display(*DRAWER_SWIPE)
            if wait_until_visible(
                fetch_frame_fn, args.console, seat.device_id, args.app, sleep=sleep
            ):
                steps = [
                    Step(
                        resolver=TemplateResolver(args.app, library="icons"),
                        expect="changed",
                        tries=args.tries,
                        settle_s=args.settle,
                    )
                ]
                frames = frame_supplier(args.console, seat.device_id, fetch_frame_fn)
                result = run_flow(
                    frames, tap_display, steps, sleep=sleep, log_path=log_path
                )
            else:
                print(
                    f"target {args.app!r} not visible after drawer open",
                    file=sys.stderr,
                )
        except Exception as exc:  # noqa: BLE001 - never leave phone in app
            print(f"flow error: {exc}", file=sys.stderr)
        finally:
            try:
                tap_display(*NAV_HOME)
                sleep(1.0)
            except Exception:  # noqa: BLE001
                pass
    finally:
        if backend is not None:
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass
    summary = {
        "flow": "app_open",
        "seat": seat.device_id,
        "app": args.app,
        "ok": result["ok"],
        "failed_step": result["failed_step"],
        "receipts": result["receipts"],
        "parked_home": True,
    }
    append_receipt(log_path, summary)
    print(json.dumps(summary))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
