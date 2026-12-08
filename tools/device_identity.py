#!/usr/bin/env python3
"""Device identity probe: read phone facts + board link, store under serial.

Read-only against the phone (getprop/settings/ip). Writes one local JSON
document keyed by phone serial so logs can later join device_id (seat) to
handset to last-seen IP. Prints the stored record (local terminal only).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.adapters.adb_transport import SubprocessAdbTransport  # noqa: E402
from farm.registry.device_identity import (  # noqa: E402
    collect_device_info,
    with_board,
    with_hardware_serial,
)
from farm.registry.device_store import by_serial, upsert  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-serial", required=True)
    parser.add_argument("--adb-bin", default="/tmp/opencode/adb-pt/platform-tools/adb")
    parser.add_argument("--seat", required=True)
    parser.add_argument("--board-serial", default=None)
    parser.add_argument(
        "--hardware-serial",
        default=None,
        help="Settings > Status serial (HID-read, human-verified)",
    )
    parser.add_argument("--store", default="var/devices.json")
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args(argv)
    transport = SubprocessAdbTransport(args.adb_serial, args.adb_bin)
    try:
        identity = collect_device_info(transport, args.seat, args.timeout)
    except Exception as exc:
        print(f"probe failed: {exc}")
        return 1
    if args.board_serial:
        identity = with_board(identity, args.board_serial)
    if args.hardware_serial:
        identity = with_hardware_serial(identity, args.hardware_serial)
    if identity.phone_serial is None:
        print("no phone serial readable; not stored")
        return 1
    record = upsert(args.store, identity)
    stored = by_serial(args.store, identity.phone_serial)
    print(
        f"seat={identity.seat_id} model={identity.model} release={identity.android_release}"
    )
    print(
        f"phone_serial={identity.phone_serial} board={identity.board_serial} ip={identity.ip}"
    )
    print(
        f"stored under key={identity.phone_serial} verify={'OK' if stored == record else 'MISMATCH'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
