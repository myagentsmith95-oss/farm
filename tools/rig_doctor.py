#!/usr/bin/env python3
"""Rig doctor: one verdict for the farm's USB/video health.

`check` composes evidence collectors into farm.diag.verdicts.diagnose and
prints the single failed layer plus its fix. Read-only by default: the
only writers are a future --repin step, never this one. Phones are never
touched; frame evidence comes from the console API when it is up, or from
brief direct opens when it is down (which is exactly when you need this).
"""

from __future__ import annotations

import argparse
import subprocess
import urllib.request
from collections.abc import Sequence
from typing import Any

from farm.adapters.console_frames import fetch_frame
from farm.adapters.udev import enumerate_capture_cards
from farm.adapters.uvc_cv2 import UvcCaptureSource
from farm.diag import collectors
from farm.diag.verdicts import Report, RigState, diagnose
from farm.registry.seat_config import load_seats_file


def check(collected: dict) -> Report:
    """Pure composition: collected facts in, one verdict out."""
    return diagnose(RigState(**collected))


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


class _SubprocessRunner:
    def run(self, argv: list[str], timeout_s: float) -> tuple[int, bytes, bytes]:
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout_s)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, b"", str(exc).encode("utf-8")
        return proc.returncode, proc.stdout, proc.stderr


def console_reader(base_url: str):
    def read(seat: str) -> bytes:
        return fetch_frame(base_url, seat).data

    return read


class DirectReader:
    """Brief direct opens, one per seat; for when the console is down."""

    def __init__(self, seat_nodes: dict[str, str]) -> None:
        self._sources = {}
        for seat, node in seat_nodes.items():
            source = UvcCaptureSource(node)
            source.start()
            self._sources[seat] = source

    def __call__(self, seat: str) -> bytes:
        return self._sources[seat].refresh().data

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
    if _console_is_up(console_url):
        read = console_reader(console_url)
        sample_seats = list(pins)
    else:
        direct = DirectReader(nodes)
        read = direct
        sample_seats = list(nodes)
    try:
        hashes, signals = collectors.sample_frames(
            read, sample_seats, n=samples, interval_s=interval_s
        )
    finally:
        if direct is not None:
            direct.close()
            direct = None
    for seat_id in pins:
        hashes.setdefault(seat_id, [])
        signals.setdefault(seat_id, False)
    collected = {
        "controllers": collectors.pci_usb_controllers(),
        "kernel_lines": collectors.kernel_usb_lines(_SubprocessRunner()),
        "cards": [{"pin": card.by_path, "node": card.video_dev} for card in cards],
        "seat_pins": pins,
        "holders": collectors.video_holders("/proc", [c.video_dev for c in cards]),
        "signals": signals,
        "frame_hashes": hashes,
        "power_controls": collectors.usb_power_states(),
    }
    return collected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args(argv)
    collected = gather(args.seats_file, args.console, args.samples, args.interval)
    report = check(collected)
    print(format_report(report))
    return exit_for(report.verdict)


if __name__ == "__main__":
    raise SystemExit(main())
