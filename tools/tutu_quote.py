#!/usr/bin/env python3
"""Run one live Tutu quote query through the generic AppSession seam.

Wires the real HID/HDMI stack on one seat: console frame fetch, Maa OCR
(Cyrillic model), TutuQuoteSource with the forbidden fare/payment screen
guard, a bounded single-day query, and always parks the phone Home. Writes a
JSONL receipt under var/log/receipts/; never interacts with booking or payment.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.apps.session import AppSession  # noqa: E402
from farm.apps.tutu import (  # noqa: E402
    TUTU_FORBIDDEN_SCREENS,
    TutuQuoteSource,
    _is_search_form_snapshot,
)
from farm.registry.seat_config import SeatConfig  # noqa: E402
from farm.travel.model import LegQuery  # noqa: E402
from farm.vision.frames import FrameView  # noqa: E402
from tools import quote_live  # noqa: E402
from tools.quote_live import (  # noqa: E402
    add_common_arguments,
    build_query,
    default_recognition,
    launch_app,
)

APP_LABEL = "tutu"

# Backwards-compatible names used by tests and docs.
_default_recognition = default_recognition


def _launch_tutu(session: AppSession) -> None:
    """Open Tutu from the Home drawer, escaping a resumed results screen."""
    launch_app(session, APP_LABEL)
    snapshot = session.snapshot()
    if _is_search_form_snapshot(snapshot):
        return
    has_back_arrow = any(
        (det.text or "").strip() in ("<", "‹", "←", "L", "l")
        and det.center[0] < 0.2 * snapshot.view.width
        and det.center[1] < 0.15 * snapshot.view.height
        for det in snapshot.detections
    )
    if has_back_arrow:
        try:
            TutuQuoteSource(session).return_to_search_form(snapshot=snapshot)
        except Exception:  # noqa: BLE001 - source will raise its normal form error
            pass


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch: Callable[[str, str], FrameView] | None = None,
    open_backend: Callable[[SeatConfig], Any] | None = None,
    recognition_factory: Callable[[], Any] | None = None,
    source_factory: Callable[[AppSession], Any] | None = None,
    load_seat: Callable[[str, str], SeatConfig] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    args = parser.parse_args(argv)
    try:
        query: LegQuery = build_query(args)
    except ValueError as exc:
        print(f"bad query: {exc}", file=sys.stderr)
        return 2
    builders = source_factory or (lambda session: TutuQuoteSource(session))
    return quote_live.run_live_quote(
        args=args,
        query=query,
        tool="tutu_quote",
        forbidden_screens=TUTU_FORBIDDEN_SCREENS,
        prepare=_launch_tutu,
        source_factory=builders,
        fetch=fetch,
        open_backend=open_backend,
        recognition_factory=recognition_factory,
        load_seat=load_seat,
        sleep=sleep,
    )


if __name__ == "__main__":
    raise SystemExit(main())
