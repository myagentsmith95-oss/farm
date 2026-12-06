#!/usr/bin/env python3
"""UIAutomator ground truth for template tuning (ADB seats only, read-only).

Dumps the hierarchy via a temp file + cat (Android 10 writes files, not
stdout), finds the first node matching --text, and prints its display-pixel
bounds + center next to an optional matcher prediction for comparison.
Never taps, never types: labels and validation only. The HID seats do the
heavy lifting from pixels; this tool tells us where the pixels should be.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.adapters.adb_transport import SubprocessAdbTransport  # noqa: E402

DUMP_PATH = "/sdcard/farm-ui.xml"
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def dump_hierarchy(transport, timeout_s: float = 30.0) -> str:
    code, _, err = transport.run(["shell", "uiautomator", "dump", DUMP_PATH], timeout_s)
    if code != 0:
        raise RuntimeError(
            f"uiautomator dump failed: {err.decode(errors='ignore')[:200]}"
        )
    code, out, err = transport.run(["shell", "cat", DUMP_PATH], timeout_s)
    if code != 0 or b"<hierarchy" not in out:
        raise RuntimeError(
            f"hierarchy read failed: {err.decode(errors='ignore')[:200]}"
        )
    text = out.decode("utf-8", errors="ignore")
    return text[text.index("<hierarchy") :]


def find_node(xml_text: str, text: str) -> tuple[int, int, int, int] | None:
    """First node whose text= or content-desc= equals `text`; bounds or None."""
    root = ElementTree.fromstring(xml_text)
    for node in root.iter("node"):
        if node.get("text") == text or node.get("content-desc") == text:
            match = BOUNDS_RE.search(node.get("bounds", ""))
            if match:
                return tuple(int(v) for v in match.groups())  # type: ignore[return-value]
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-serial", required=True)
    parser.add_argument("--adb-bin", default="/tmp/opencode/adb-pt/platform-tools/adb")
    parser.add_argument(
        "--text", required=True, help="exact text= or content-desc= to find"
    )
    parser.add_argument(
        "--expect-x",
        type=float,
        default=None,
        help="matcher cx (display px) to compare",
    )
    parser.add_argument(
        "--expect-y",
        type=float,
        default=None,
        help="matcher cy (display px) to compare",
    )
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
    x0, y0, x1, y1 = bounds
    print(
        f"node {args.text!r} bounds=[{x0},{y0}][{x1},{y1}] center={((x0 + x1) / 2):.1f},{((y0 + y1) / 2):.1f} (display px)"
    )
    if args.expect_x is not None and args.expect_y is not None:
        inside = x0 <= args.expect_x <= x1 and y0 <= args.expect_y <= y1
        print(f"matcher prediction inside: {inside}")
        return 0 if inside else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
