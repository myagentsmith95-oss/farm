#!/usr/bin/env python3
"""Record full-frame corpus shots through the console snapshot endpoint.

One invocation records one shot: it waits for a pump frame newer than the
tool's own start (so the pixels postdate whatever the operator just did on
the dev phone), saves the bytes untouched, and returns the manifest entry.
The operator injects between invocations with the proven tool path
(diagnose open + handshake + RES); this tool never opens devices and never
injects — it only reads HTTP.
"""
import argparse
import hashlib
import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.adapters.console_frames import fetch_frame
from farm.contracts.frame import Frame
from tools.capture_evidence import capture_fresh


def record_shot(
    grab: Callable[[], Frame],
    shot_id: str,
    out_dir: str | Path,
    after_ns: int,
    timeout_s: float = 10.0,
) -> dict[str, object]:
    """Wait for a fresh frame, save it untouched, return its manifest entry."""
    frame = capture_fresh(grab, after_ns, timeout_s=timeout_s)
    out = Path(out_dir)
    images = out / "images"
    images.mkdir(parents=True, exist_ok=True)
    dest = images / f"{shot_id}.jpg"
    dest.write_bytes(frame.data)
    return {
        "id": shot_id,
        "file": f"images/{shot_id}.jpg",
        "width": frame.width,
        "height": frame.height,
        "sha256": hashlib.sha256(frame.data).hexdigest(),
        "captured_ns": frame.captured_ns,
        "source": frame.source.value,
        "area": list(frame.area) if frame.area is not None else None,
        "shot": shot_id,
    }


def build_manifest(
    out_dir: str | Path,
    shots: Sequence[dict[str, object]],
    *,
    name: str,
    source: str,
    board: str,
    notes: Sequence[str] = (),
) -> Path:
    """Write manifest.json over recorded shots."""
    out = Path(out_dir)
    doc = {
        "version": 1,
        "name": name,
        "source_run": source,
        "board": board,
        "frames": list(shots),
        "notes": list(notes),
    }
    path = out / "manifest.json"
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--seat", required=True)
    parser.add_argument("--shot", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    after_ns = time.monotonic_ns()
    try:
        shot = record_shot(
            lambda: fetch_frame(args.console, args.seat),
            args.shot,
            args.out,
            after_ns,
            timeout_s=args.timeout,
        )
    except Exception as exc:
        print(f"record: {exc}")
        return 1
    print(f"record: {shot['file']} {shot['width']}x{shot['height']} ns={shot['captured_ns']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
