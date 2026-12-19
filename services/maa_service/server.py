"""Maa recognition process: stdio JSON lines, engine-injected, recognition-only.

Protocol v1 (one JSON object per line, stdin -> stdout):
  {"id": N, "op": "ping"} -> {"id": N, "ok": true}
  {"id": N, "op": "hello"}
    -> {"id": N, "ok": true, "protocol": 1, "engine": "...", "capabilities": [...]}
  {"id": N, "op": "recognize", "kind": "ocr|template|feature|color|and|or|...",
   "image_b64": "<jpeg>", "params": {...}}
    -> {"id": N, "ok": true, "detections": [{"box": [x,y,w,h], "score": s, ...}]}
  Legacy v0 recognize (template/threshold top-level, no kind) still maps to kind
  "template" so older probes keep working.
Malformed lines and unknown ops answer {"id": <id-or-null>, "ok": false, "error": ...}
and never kill the loop: the farm survives a confused peer, this process survives
a confused farm. Actions are never accepted — recognition only.

License seam: this package may import Maa (LGPLv3); `farm/` must not (enforced by
the `maa-boundary` import-linter contract). The engine is injected so farm CI
never loads native code: tests drive serve() with a fake, only main() builds the
real engine.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

PROTOCOL_VERSION = 1


class Engine(Protocol):
    """A recognition backend: kind + params + JPEG in, detections out."""

    name: str
    capabilities: Sequence[str]

    def recognize(
        self, kind: str, image_b64: str, params: Mapping[str, Any]
    ) -> Sequence[Mapping[str, Any]]: ...


def handle_message(message: object, engine: Engine) -> dict[str, Any]:
    """One request -> one reply dict. Never raises on bad input."""
    if not isinstance(message, dict):
        return {"id": None, "ok": False, "error": "not a JSON object"}
    ident = message.get("id")
    op = message.get("op")
    if op == "ping":
        return {"id": ident, "ok": True}
    if op == "hello":
        return {
            "id": ident,
            "ok": True,
            "protocol": PROTOCOL_VERSION,
            "engine": engine.name,
            "capabilities": list(engine.capabilities),
        }
    if op == "recognize":
        try:
            image_b64 = str(message["image_b64"])
            if "kind" in message:
                kind = str(message["kind"])
                raw_params = message.get("params", {})
                if not isinstance(raw_params, Mapping):
                    raise ValueError("params must be a JSON object")
                params = dict(raw_params)
            else:
                kind = "template"
                params = {
                    "template": str(message["template"]),
                    "threshold": float(message["threshold"]),
                }
        except (KeyError, TypeError, ValueError) as exc:
            return {"id": ident, "ok": False, "error": f"bad recognize fields: {exc}"}
        try:
            detections = list(engine.recognize(kind, image_b64, params))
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
            stdout.write(
                json.dumps({"id": None, "ok": False, "error": "bad json"}) + "\n"
            )
            stdout.flush()
            continue
        stdout.write(json.dumps(handle_message(message, engine)) + "\n")
        stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    """Build the real CPU-only, resource-only Maa engine and serve stdio."""
    from services.maa_service.maa_engine import MaaEngine

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--library-dir",
        default=None,
        help="Maa bin dir with libMaaFramework.so (default: installed maa/bin)",
    )
    parser.add_argument(
        "--bundle-dir", required=True, help="resource bundle with model/ and image/"
    )
    parser.add_argument(
        "--user-dir", default="var/maa/user", help="writable dir for Maa state"
    )
    args = parser.parse_args(argv)
    engine = MaaEngine(
        library_dir=args.library_dir,
        bundle_dir=args.bundle_dir,
        user_dir=args.user_dir,
    )
    serve(sys.stdin, sys.stdout, engine)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
