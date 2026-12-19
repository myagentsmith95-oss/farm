#!/usr/bin/env python3
"""Rig watchdog tick: one rig_doctor check, transition log, alert on trouble.

Meant to be run every minute by a systemd timer (ops/systemd/). Never
touches phones: it reads the console HTTP API when up (or brief direct
opens when down) and host sysfs/kernel facts via rig_doctor.

State lives in var/rig-status.json (updated every tick); only verdict or
detail changes are appended to var/log/rig-doctor.jsonl. On entering a
non-ALL_OK verdict, notify-send is attempted if a desktop session is
reachable (best effort).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.diag.verdicts import Report  # noqa: E402
from tools import rig_doctor  # noqa: E402


def _key(entry: dict) -> tuple[str, str, str]:
    return (
        str(entry.get("verdict", "")),
        str(entry.get("layer", "")),
        str(entry.get("detail", "")),
    )


def notification_text(report: Report) -> str:
    return f"{report.verdict}: {report.detail}\n{report.fix}"


def notify(report: Report) -> bool:
    """Best-effort desktop notification; returns whether it was attempted."""
    if shutil.which("notify-send") is None:
        return False
    if not (os.environ.get("DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return False
    try:
        subprocess.run(
            [
                "notify-send",
                "-u",
                "critical",
                f"farm rig: {report.verdict}",
                notification_text(report),
            ],
            timeout=5,
            check=False,
        )
    except OSError:
        return False
    return True


def record(
    report: Report,
    state_path: str | Path,
    log_path: str | Path,
    *,
    now: float,
    notify: Callable[[Report], object] | None = None,
) -> dict[str, object]:
    """Persist one tick; log on change; alert on entering a non-OK verdict."""
    state_file = Path(state_path)
    log_file = Path(log_path)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    previous: dict | None = None
    if state_file.exists():
        try:
            loaded = json.loads(state_file.read_text())
            if isinstance(loaded, dict):
                previous = loaded
        except (OSError, ValueError):
            previous = None
    current = {
        "verdict": report.verdict,
        "layer": report.layer,
        "detail": report.detail,
        "fix_kind": report.fix_kind,
        "fix": report.fix,
    }
    changed = previous is None or _key(previous) != _key(current)
    alert = report.verdict != "ALL_OK" and (
        previous is None or previous.get("verdict") != report.verdict
    )
    if changed:
        line = dict(current, ts=now, alert=alert)
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
    state = dict(current, checked_at=now)
    state_file.write_text(json.dumps(state, indent=2) + "\n")
    if alert and notify is not None:
        notify(report)
    return {"changed": changed, "alert": alert, "verdict": report.verdict}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--samples", type=int, default=2)
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--state", default="var/rig-status.json")
    parser.add_argument("--log", default="var/log/rig-doctor.jsonl")
    parser.add_argument(
        "--no-notify", action="store_true", help="skip desktop notification"
    )
    args = parser.parse_args(argv)
    collected = rig_doctor.gather(
        args.seats_file, args.console, args.samples, args.interval
    )
    report = rig_doctor.check(collected)
    result = record(
        report,
        args.state,
        args.log,
        now=time.time(),
        notify=None if args.no_notify else notify,
    )
    print(rig_doctor.report_json(report))
    if result["alert"]:
        print(f"ALERT {report.verdict}: {report.detail}")
    return rig_doctor.exit_for(report.verdict)


if __name__ == "__main__":
    raise SystemExit(main())
