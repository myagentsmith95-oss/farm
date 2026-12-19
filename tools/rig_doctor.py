#!/usr/bin/env python3
"""Rig doctor: one verdict for the farm's USB/video health.

`check` composes evidence collectors into farm.diag.verdicts.diagnose and
prints the single failed layer plus its fix. Read-only by default.
`--repin` plans a video_dev rewrite from the live card set (dry run);
`--repin --apply` writes it, but only for single-card moves — anything
else exits 1 for human disambiguation. Phones are never touched; frame
evidence comes from the console API when it is up, or from brief direct
opens when it is down (which is exactly when you need this).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from farm.adapters.console_frames import fetch_frame
from farm.adapters.udev import enumerate_capture_cards
from farm.adapters.uvc_cv2 import UvcCaptureSource
from farm.contracts.errors import CaptureError, StaleFrame
from farm.contracts.frame import Frame
from farm.diag import collectors, visual_id
from farm.diag.repin import apply_repin, plan_repin
from farm.diag.verdicts import Card, Report, RigState, diagnose
from farm.registry.seat_config import load_seats_file
from farm.vision.recognition import RecognitionHealth


def check(collected: dict) -> Report:
    """Pure composition: collected facts in, one verdict out."""
    return diagnose(RigState(**collected))


def plan_repin_live(seats_file: str):
    """Plan a pin rewrite from the live card set. Pure apart from reads."""
    pins = {seat.device_id: seat.video_dev for seat in load_seats_file(seats_file)}
    cards = [
        Card(pin=card.by_path, node=card.video_dev)
        for card in enumerate_capture_cards()
    ]
    return plan_repin(pins, cards)


def exit_for(verdict: str) -> int:
    """Advisory POWER_RISK stays green; anything actionable fails."""
    return 0 if verdict in ("ALL_OK", "POWER_RISK") else 1


def format_report(report: Report) -> str:
    lines = [
        f"verdict: {report.verdict}",
        f"layer:   {report.layer}",
        f"detail:  {report.detail}",
        f"fix [{report.fix_kind}]: {report.fix}",
    ]
    return "\n".join(lines)


def report_json(report: Report) -> str:
    """One line of machine-readable verdict for the watchdog."""
    return json.dumps(
        {
            "verdict": report.verdict,
            "layer": report.layer,
            "detail": report.detail,
            "fix_kind": report.fix_kind,
            "fix": report.fix,
        }
    )


def format_cards(collected: dict) -> str:
    """The v4l2-ctl --list-devices view: pin key -> node, per seat pin."""
    pins = collected.get("seat_pins", {})
    by_pin = {card["pin"]: card["node"] for card in collected.get("cards", [])}
    seat_of = {}
    for seat, pin in pins.items():
        seat_of.setdefault(pin, []).append(seat)
    lines = ["cards:"]
    for card in collected.get("cards", []):
        pin, node = card["pin"], card["node"]
        seats = ", ".join(seat_of.get(pin, ["-"]))
        lines.append(f"  {node}  {pin}  seats: {seats}")
    for seat, pin in pins.items():
        if pin not in by_pin:
            lines.append(f"  -  {pin}  seats: {seat}  (missing)")
    return "\n".join(lines)


class _SubprocessRunner:
    def run(self, argv: list[str], timeout_s: float) -> tuple[int, bytes, bytes]:
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout_s)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, b"", str(exc).encode("utf-8")
        return proc.returncode, proc.stdout, proc.stderr


def console_reader(base_url: str):
    def read(seat: str):
        return fetch_frame(base_url, seat)

    return read


class DirectReader:
    """Brief direct opens, one per seat; for when the console is down.

    A node that will not open (held by ffplay, unplugged mid-check)
    reads as dark rather than crashing the whole check; the holders
    scan names the holder when there is one.
    """

    def __init__(self, seat_nodes: dict[str, str], opener=None) -> None:
        open_source = opener or UvcCaptureSource
        self._sources = {}
        self._errors = {}
        for seat, node in seat_nodes.items():
            try:
                source = open_source(node)
                source.start()
                self._sources[seat] = source
            except Exception as exc:  # noqa: BLE001 - reported, not raised
                self._errors[seat] = f"{type(exc).__name__}: {exc}"

    def __call__(self, seat: str):
        if seat in self._errors:
            raise StaleFrame(f"no HDMI signal ({self._errors[seat]})")
        try:
            return self._sources[seat].refresh()
        except CaptureError as exc:
            raise StaleFrame(f"no HDMI signal ({exc})") from exc

    def close(self) -> None:
        for source in self._sources.values():
            try:
                source.close()
            except Exception:
                pass


def _match_card(key: str, cards: Sequence[Any]) -> Any | None:
    """Same rule as the app: by_id or by-path, unique hit only."""
    if key in {c.by_id: c for c in cards}:
        return {c.by_id: c for c in cards}[key]
    hits = [c for c in cards if key in (c.by_path, c.video_dev)]
    return hits[0] if len(hits) == 1 else None


def check_identities(seats: Any, frames: Mapping[str, Frame]) -> dict[str, str]:
    """Compare each seat's HDMI frame with its configured visual_id."""
    mismatches: dict[str, str] = {}
    for seat in seats:
        expected = getattr(seat, "visual_id", None)
        if expected is None:
            continue
        frame = frames.get(seat.device_id)
        if frame is None:
            continue
        observed = visual_id.measure_visual_id(frame.data, frame.area)
        result = visual_id.check_visual_id(
            expected.hue, expected.hue_tolerance, expected.sat_min, observed
        )
        if result == "mismatch" and observed is not None:
            mismatches[seat.device_id] = (
                f"hue {observed.hue:.0f} vs expected {expected.hue:.0f}"
            )
    return mismatches


def _console_is_up(base_url: str) -> bool:
    try:
        with urllib.request.urlopen(base_url + "/api/seats", timeout=3) as response:
            return response.status == 200
    except Exception:
        return False


def gather(seats_file: str, console_url: str, samples: int, interval_s: float) -> dict:
    """Collect live facts. Owns any direct device handles it opens."""
    seats = load_seats_file(seats_file)
    pins = {seat.device_id: seat.video_dev for seat in seats}
    cards = enumerate_capture_cards()
    nodes = {}
    for seat_id, pin in pins.items():
        card = _match_card(pin, cards)
        if card is not None:
            nodes[seat_id] = card.video_dev
    direct = None
    console_up = _console_is_up(console_url)
    if console_up:
        read = console_reader(console_url)
        sample_seats = list(pins)
        # The console legitimately holds every node it serves; only a
        # down console can have stale holders worth naming.
        holders: dict[str, str] = {}
    else:
        direct = DirectReader(nodes)
        read = direct
        sample_seats = list(nodes)
        holders = collectors.video_holders(
            "/proc", [c.video_dev for c in cards], exclude_pid=os.getpid()
        )
    frames: dict[str, Frame] = {}
    try:
        hashes, signals, times = collectors.sample_frames(
            read, sample_seats, n=samples, interval_s=interval_s
        )
        for seat_id in sample_seats:
            if signals.get(seat_id):
                try:
                    frames[seat_id] = read(seat_id)
                except Exception:  # noqa: BLE001 - missing frame is unknown
                    pass
    finally:
        if direct is not None:
            direct.close()
            direct = None
    for seat_id in pins:
        hashes.setdefault(seat_id, [])
        signals.setdefault(seat_id, False)
        times.setdefault(seat_id, [])
    collected = {
        "controllers": collectors.pci_usb_controllers(),
        "kernel_lines": collectors.kernel_usb_lines(_SubprocessRunner()),
        "cards": [{"pin": card.by_path, "node": card.video_dev} for card in cards],
        "seat_pins": pins,
        "holders": holders,
        "signals": signals,
        "frame_hashes": hashes,
        "frame_times": times,
        "identity_mismatches": check_identities(seats, frames),
        "power_controls": collectors.usb_power_states(),
        "power_delays_ms": collectors.usb_power_delays(),
        "usbcore_autosuspend": collectors.usbcore_autosuspend(),
        "console_alive": console_up,
    }
    return collected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="seconds between samples; keep above the pump idle period so "
        "a static screen cannot read as frozen",
    )
    parser.add_argument(
        "--repin",
        action="store_true",
        help="plan a video_dev rewrite from live cards (dry run unless --apply)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="with --repin: write the plan to the seats file; "
        "only single-card moves apply, else exit 1",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print one machine-readable JSON line instead of the human report",
    )
    parser.add_argument(
        "--vision",
        action="store_true",
        help="also probe the Maa recognition process (spawns it briefly)",
    )
    args = parser.parse_args(argv)
    if args.repin:
        return repin_main(args.seats_file, args.apply)
    collected = gather(args.seats_file, args.console, args.samples, args.interval)
    report = check(collected)
    if args.json:
        print(report_json(report))
    else:
        print(format_cards(collected))
        print(format_report(report))
    code = exit_for(report.verdict)
    if args.vision and not vision_check():
        return 1
    return code


def format_vision_health(health: RecognitionHealth) -> str:
    status = "OK" if health.available else "UNAVAILABLE"
    return f"vision: {status} ({health.engine}) {health.detail}"


def vision_check(root: Path | None = None) -> bool:
    """Probe the Maa recognition process on demand (spawns it briefly)."""
    from farm.vision.maa_adapter import MaaProcessEngine
    from farm.vision.recognition import Recognition

    repo_root = root or Path(__file__).resolve().parents[1]
    engine = MaaProcessEngine.from_repo_root(repo_root)
    try:
        health = Recognition(remote_engine=engine).health()
    finally:
        engine.close()
    print(format_vision_health(health))
    return health.available


def repin_main(seats_file: str, apply: bool) -> int:
    plan = plan_repin_live(seats_file)
    print(f"action: {plan.action}")
    print(f"detail: {plan.detail}")
    for seat, pin in plan.changes.items():
        print(f"  {seat} -> {pin}")
    if not apply:
        print("(dry run; pass --apply to write)")
        return 0
    if plan.action != "apply":
        print("refusing to write: human disambiguation needed first")
        return 1
    apply_repin(seats_file, plan)
    print("wrote seats file; restart the console to take effect")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
