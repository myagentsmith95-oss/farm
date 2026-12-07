#!/usr/bin/env python3
"""Traceable tracks: read back what the farm did, replay it on demand.

`show` prints the JSONL track as human lines (`#12 20:41:03 seat2 TAP ...`).
`replay --dry-run` prints the executable action list in order without
touching any device; without --dry-run it refuses (live replay needs a
backend and an explicit operator step — never an accident).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.runner.track import load_jsonl, render_event, replay_actions  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show", help="print the track as human lines")
    show.add_argument("--event-log", required=True)
    show.add_argument(
        "--last", type=int, default=0, help="only the last N events (0 = all)"
    )
    replay = sub.add_parser("replay", help="print the executable action list")
    replay.add_argument("--event-log", required=True)
    replay.add_argument(
        "--dry-run", action="store_true", help="required: never injects by itself"
    )
    args = parser.parse_args(argv)
    try:
        events = load_jsonl(args.event_log)
    except (OSError, ValueError) as exc:
        print(f"setup error: {exc}")
        return 2
    if args.command == "show":
        selected = events[-args.last :] if args.last > 0 else events
        for event in selected:
            print(render_event(event))
        print(f"TRACK {len(selected)}/{len(events)} events from {args.event_log}")
        return 0
    if not args.dry_run:
        print(
            "refusing: replay needs --dry-run (live replay is an explicit operator step)"
        )
        return 2
    actions = replay_actions(events)
    for action in actions:
        print(action.model_dump_json())
    print(f"REPLAY-DRY {len(actions)} actions from {len(events)} events")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
