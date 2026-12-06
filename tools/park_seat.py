#!/usr/bin/env python3
"""Park one seat: recents, close-all, home — separately or as one clean pass.

Each step is runnable alone (different situations need different steps);
`clean` runs recents -> close-all -> home in order. Proven numbers live
here, not in operator memory: compensated recents (C124), close-all
(247,813 corrected from 798 in C127), KEY HOME x2.

The tool injects through the ESP32 board (diagnose open + handshake, never
a session open) and only reads HTTP for the optional snapshot note. It never
touches the soak seat unless the operator names its board serial.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.adapters.esp32_serial import decode_reply  # noqa: E402
from farm.app import parse_touch_comp  # noqa: E402
from tools.diagnose_topology import handshake_and_res, open_board  # noqa: E402

RES_DEFAULT = (494, 1080)
# Enrolled norms in RES pixels (C127): recents is the compensated edge macro
# (norm 60/494 needs the viewport affine); close-all is centered.
RECENTS_NORM = (60 / 494, 1040 / 1080)
CLOSE_ALL_PX = (247, 813)


def wire_recents(res: tuple[int, int], comp: dict[str, float] | None) -> str:
    """Board line that opens Recents; fails closed without compensation."""
    if comp is None:
        raise ValueError("recents needs --touch-comp (C124 external viewport)")
    from farm.calibration.geometry import compensate_board_x, compensate_board_y

    res_w, res_h = res
    bx = int(round(RECENTS_NORM[0] * res_w))
    by = int(round(RECENTS_NORM[1] * res_h))
    cx = compensate_board_x(
        bx,
        res_w,
        int(comp["display_w"]),
        float(comp["x_translate"]),
        float(comp["x_scale"]),
    )
    cy = compensate_board_y(
        by,
        res_h,
        int(comp["display_h"]),
        float(comp["y_translate"]),
        float(comp["y_scale"]),
    )
    return f"TAP {cx} {cy}"


def wire_close_all() -> str:
    return f"TAP {CLOSE_ALL_PX[0]} {CLOSE_ALL_PX[1]}"


def send_expect(handle, line: str, timeout_s: float = 10.0) -> bool:
    handle.write((line + "\n").encode())
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        raw = handle.readline()
        if not raw:
            time.sleep(0.02)
            continue
        if decode_reply(raw.decode("utf-8", errors="ignore").strip()) == "DONE":
            return True
    return False


def run_steps(
    board_serial: str,
    res: tuple[int, int],
    comp: dict[str, float] | None,
    steps: Sequence[str],
) -> int:
    from farm.adapters.udev import enumerate_esp32

    matches = [b for b in enumerate_esp32() if b.serial == board_serial]
    if not matches:
        print(f"no ESP32 board with serial {board_serial!r}")
        return 2
    port = matches[0].port
    handle = open_board(port)
    try:
        if not handshake_and_res(handle, res[0], res[1]):
            print("no handshake/RES (board reset or busy held by console --serial?)")
            return 1
        handle.reset_input_buffer()
        plan: list[str] = []
        for step in steps:
            if step == "recents":
                plan.append(wire_recents(res, comp))
            elif step == "close-all":
                plan.append(wire_close_all())
            elif step == "home":
                plan.extend(["KEY HOME", "KEY HOME"])
            else:
                print(f"unknown step {step!r}")
                return 2
        for line in plan:
            ok = send_expect(handle, line, timeout_s=12.0)
            print(f"  {line}: {'DONE' if ok else 'FAIL'}")
            if not ok:
                return 1
            time.sleep(2.0)
        print("PARK-OK " + "+".join(steps))
        return 0
    finally:
        handle.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--board-serial", required=True, help="ESP32 serial from by-id name"
    )
    parser.add_argument(
        "--res", nargs=2, type=int, default=list(RES_DEFAULT), metavar=("W", "H")
    )
    parser.add_argument(
        "--touch-comp",
        default=None,
        help="display_w,display_h,x_tr,x_sc,y_tr,y_sc (needed for recents)",
    )
    parser.add_argument(
        "steps", nargs="+", choices=("recents", "close-all", "home", "clean")
    )
    args = parser.parse_args(argv)
    if "clean" in args.steps and len(args.steps) > 1:
        parser.error(
            "clean already includes all steps; run it alone or list steps separately"
        )
    steps = (
        ["recents", "close-all", "home"]
        if args.steps == ["clean"]
        else list(args.steps)
    )
    comp = None
    if args.touch_comp:
        comp = parse_touch_comp([f"seat={args.touch_comp}"])["seat"]
    res = (int(args.res[0]), int(args.res[1]))
    try:
        if any(s == "recents" for s in steps):
            wire_recents(res, comp)
    except ValueError as exc:
        print(f"setup error: {exc}")
        return 2
    return run_steps(args.board_serial, res, comp, steps)


if __name__ == "__main__":
    raise SystemExit(main())
