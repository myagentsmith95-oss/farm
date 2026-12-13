"""Maa recognition service: stdio JSON lines, engine-injected.

Protocol v0 (one JSON object per line, stdin -> stdout):
  {"id": N, "op": "ping"} -> {"id": N, "ok": true}
  {"id": N, "op": "recognize", "image_b64": "<jpeg>",
   "template": "<name>", "threshold": 0.9}
    -> {"id": N, "ok": true, "detections": [{"box": [x,y,w,h], "score": s}]}
Malformed lines and unknown ops answer {"id": <id-or-null>, "ok": false,
"error": ...} and never kill the loop: the farm must survive a confused
peer, and the service must survive a confused farm.

License boundary: this package may import Maa (LGPLv3); `farm/` must not.
The engine is injected so the farm's CI never loads native code: unit
tests drive `serve()` with a fake, and only `main()` builds the real one.
Recognition only — no actions cross this boundary, in either direction.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


class Engine(Protocol):
    """Something that finds a named template in a JPEG."""

    def recognize(
        self, image_b64: str, template: str, threshold: float
    ) -> Sequence[Mapping[str, Any]]: ...


def handle_message(message: object, engine: Engine) -> dict[str, Any]:
    """One request -> one reply dict. Never raises on bad input."""
    if not isinstance(message, dict):
        return {"id": None, "ok": False, "error": "not a JSON object"}
    ident = message.get("id")
    op = message.get("op")
    if op == "ping":
        return {"id": ident, "ok": True}
    if op == "recognize":
        try:
            image_b64 = str(message["image_b64"])
            template = str(message["template"])
            threshold = float(message["threshold"])
        except (KeyError, TypeError, ValueError):
            return {"id": ident, "ok": False, "error": "bad recognize fields"}
        try:
            detections = list(engine.recognize(image_b64, template, threshold))
        except Exception as exc:
            return {"id": ident, "ok": False, "error": f"engine: {exc}"}
        return {"id": ident, "ok": True, "detections": detections}
    return {"id": ident, "ok": False, "error": f"unknown op: {op!r}"}


def serve(stdin: TextIO, stdout: TextIO, engine: Engine) -> None:
    """Request loop over text streams (real stdin/stdout in main)."""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            stdout.write(json.dumps({"id": None, "ok": False, "error": "bad json"}) + "\n")
            stdout.flush()
            continue
        stdout.write(json.dumps(handle_message(message, engine)) + "\n")
        stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    """Build the real Maa engine and serve real stdin/stdout."""
    from services.maa_service.maa_engine import MaaEngine

    parser_kwargs: dict[str, Any] = {"description": __doc__}
    import argparse

    parser = argparse.ArgumentParser(**parser_kwargs)
    parser.add_argument("--library-dir", required=True, help="Maa bin dir with libMaaFramework.so")
    parser.add_argument("--bundle-dir", required=True, help="resource bundle with image/ templates")
    parser.add_argument("--user-dir", required=True, help="writable dir for Maa toolkit state")
    parser.add_argument("--adb-address", required=True, help="ADB endpoint for tasker init (read-only; never acted on)")
    args = parser.parse_args(argv)
    engine = MaaEngine(
        library_dir=args.library_dir, bundle_dir=args.bundle_dir,
        user_dir=args.user_dir, adb_address=args.adb_address,
    )
    serve(sys.stdin, sys.stdout, engine)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
