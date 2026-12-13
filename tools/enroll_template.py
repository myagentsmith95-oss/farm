#!/usr/bin/env python3
"""Enroll a vision template from ADB ground truth + a console frame.

Setup-time only (tweaking/adjusting, never the live loop): dumps the
uiautomator hierarchy on an ADB seat, takes the named node's bounds,
fetches the seat's current frame with its own area header, crops the
template out of frame pixels, and self-gates (the fresh template must
match its own scene at threshold, or nothing is written).

Never taps, never types: enrollment is read-only on both channels.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.adapters.adb_transport import SubprocessAdbTransport  # noqa: E402
from farm.vision.frames import fetch_frame  # noqa: E402
from farm.vision.match import match_template  # noqa: E402
from tools.uiautomator_check import dump_hierarchy, find_node  # noqa: E402


def node_center(bounds: tuple[int, int, int, int]) -> tuple[float, float]:
    """Display-pixel center of a uiautomator bounds box."""
    x0, y0, x1, y1 = bounds
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def display_box_to_frame(
    box: tuple[float, float, float, float],
    area: tuple[int, int, int, int],
    frame_w: int,
    frame_h: int,
    display_w: int = 1080,
    display_h: int = 2220,
) -> tuple[int, int, int, int]:
    """Display-pixel box -> full-frame pixels via the frame's own area."""
    x0, y0, x1, y1 = area
    cw, ch = x1 - x0 + 1, y1 - y0 + 1
    fx0 = int(x0 + box[0] / display_w * cw)
    fy0 = int(y0 + box[1] / display_h * ch)
    fx1 = int(x0 + box[2] / display_w * cw)
    fy1 = int(y0 + box[3] / display_h * ch)
    fx0, fx1 = max(0, fx0), min(frame_w - 1, fx1)
    fy0, fy1 = max(0, fy0), min(frame_h - 1, fy1)
    return (fx0, fy0, fx1, fy1)


def crop_template(
    frame_bgr: np.ndarray,
    box: tuple[int, int, int, int],
    inset: int = 12,
) -> np.ndarray:
    """Badge-invariant inner crop: notification dots live on the border.

    The inset clamps to fit thin boxes (text rows): at least an 8px core
    survives, and the variance gate still rejects anything featureless.
    """
    fx0, fy0, fx1, fy1 = box
    use = max(0, min(inset, (min(fx1 - fx0, fy1 - fy0) - 8) // 2))
    return frame_bgr[fy0 + use : fy1 - use, fx0 + use : fx1 - use].copy()


def gate_check(
    scene_gray: np.ndarray, template_gray: np.ndarray, threshold: float
) -> dict[str, float | bool]:
    """The fresh template must match its own scene, or nothing is written.

    Same variance floor as the finder: a flat patch correlates anywhere,
    so flat templates fail the gate no matter the score.
    """
    if float(template_gray.std()) < 20.0:
        return {"hit": False, "score": 0.0}
    match = match_template(scene_gray, template_gray)
    return {"hit": bool(match.score >= threshold), "score": float(match.score)}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-serial", required=True)
    parser.add_argument("--adb-bin", default="adb")
    parser.add_argument("--seat", required=True)
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--text", required=True, help="exact node text=/content-desc=")
    parser.add_argument("--name", required=True, help="template file stem")
    parser.add_argument("--out-dir", required=True, help="library dir for <name>.png")
    parser.add_argument("--threshold", type=float, default=0.9)
    parser.add_argument("--inset", type=int, default=12)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)
    transport = SubprocessAdbTransport(args.adb_serial, args.adb_bin)
    try:
        xml_text = dump_hierarchy(transport, args.timeout)
    except RuntimeError as exc:
        print(f"setup error: {exc}")
        return 2
    bounds = find_node(xml_text, args.text)
    if bounds is None:
        print(f"node text={args.text!r} not found")
        return 1
    view = fetch_frame(args.console, args.seat)
    frame = cv2.imdecode(np.frombuffer(view.jpeg, np.uint8), cv2.IMREAD_COLOR)
    if frame is None or view.area is None:
        print("setup error: no frame or no area header")
        return 2
    h, w = frame.shape[:2]
    box = display_box_to_frame(
        (bounds[0], bounds[1], bounds[2], bounds[3]),
        view.area, w, h,
    )
    template = crop_template(frame, box, inset=args.inset)
    if template.size == 0:
        print("setup error: node box too small for inset")
        return 2
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gate = gate_check(gray, cv2.cvtColor(template, cv2.COLOR_BGR2GRAY), args.threshold)
    print(f"node center display px: {node_center(bounds)}")
    print(f"gate: hit={gate['hit']} score={gate['score']:.4f}")
    if not gate["hit"]:
        return 1
    out = Path(args.out_dir)
    (out / "scenes").mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out / f"{args.name}.png"), template)
    cv2.imwrite(str(out / "scenes" / f"{args.name}.png"), frame)
    print(f"wrote {out / (args.name + '.png')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
