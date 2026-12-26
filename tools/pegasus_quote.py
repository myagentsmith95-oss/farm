#!/usr/bin/env python3
"""Run one live Pegasus guest quote query through the AppSession seam.

Opens Pegasus from the Home drawer, recovers to the guest Home search form
from known results/calendar/route screens, runs PegasusQuoteSource with the
forbidden booking/payment guard, writes receipts and always parks Home.
Never logs in, books or pays.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.apps.pegasus import PEGASUS_FORBIDDEN_SCREENS, PegasusQuoteSource  # noqa: E402
from farm.apps.pegasus_errors import PegasusAutomationError  # noqa: E402
from farm.apps.session import AppSession, ScreenTimeoutError  # noqa: E402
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

APP_LABEL = "Pegasus"

_default_recognition = default_recognition


def _has(session_text: str, needle: str) -> bool:
    return needle.casefold() in session_text.casefold()


def _top_right_x(session_snapshot: Any) -> Any | None:
    view = session_snapshot.view
    area = view.area or (0, 0, view.width - 1, view.height - 1)
    mid_x = (area[0] + area[2]) / 2.0
    candidates = [
        det
        for det in session_snapshot.detections
        if det.text
        and det.text.strip().casefold() in ("x", "×", "✕")
        and det.center[0] >= mid_x
        and det.center[1] < 0.30 * view.height
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda det: det.center[1])


def _prepare_pegasus(session: AppSession) -> None:
    """Open Pegasus and recover from known screens to its Home search form."""
    launch_app(session, APP_LABEL)
    form_sightings = 0
    home_tab_taps = 0
    unknown_streak = 0
    for _ in range(18):
        try:
            snapshot = session.wait_for("SEARCH CHEAP", timeout_s=0.0)
        except ScreenTimeoutError:
            form_sightings = 0
        else:
            texts = " ".join(snapshot.texts)
            if _has(texts, "Departure Flights"):
                form_sightings = 0
                session.tap_text("←", exact=True, timeout_s=5.0)
                continue
            if _has(texts, "Date Selection") or _has(texts, "Select Route"):
                form_sightings = 0
                session.tap_text("X", exact=True, timeout_s=5.0)
                continue
            det = snapshot.matching_text("SEARCH CHEAP", mode="contains")
            center_y = 0.0
            if det is not None:
                center_y = det.box[1] + det.box[3] / 2.0
            if center_y < 0.58 * snapshot.view.height:
                # Scrolled-down compact Home: slide back to the top full form.
                width = session.display_w
                height = session.display_h
                session.swipe_display(
                    width * 0.5,
                    height * 700 / 2220,
                    width * 0.5,
                    height * 1900 / 2220,
                    duration_ms=300,
                    settle_s=1.0,
                )
                form_sightings = 0
                continue
            form_sightings += 1
            if form_sightings >= 2:
                settle = getattr(session, "wait_settled", None)
                if callable(settle):
                    try:
                        settle(timeout_s=2.0, poll_s=0.15, stable_reads=3)
                    except ScreenTimeoutError:
                        pass
                stable = session.snapshot()
                stable_texts = " ".join(stable.texts)
                if not _has(stable_texts, "SEARCH CHEAP"):
                    form_sightings = 1
                    continue
                if (
                    _has(stable_texts, "Departure Flights")
                    or _has(stable_texts, "Date Selection")
                    or _has(stable_texts, "Select Route")
                ):
                    form_sightings = 0
                    continue
                return
            continue
        snapshot = session.snapshot()
        texts = " ".join(snapshot.texts)
        if _has(texts, "Allow Pegasus") or (
            _has(texts, "location?") and _has(texts, "Deny")
        ):
            unknown_streak = 0
            tapped = False
            for label in ("Deny & don't ask again", "Deny and don't ask again", "Deny"):
                try:
                    session.tap_text(
                        label, exact=True, timeout_s=3.0, settle_s=1.0
                    )
                    tapped = True
                    break
                except ScreenTimeoutError:
                    continue
            if tapped:
                continue
        if _has(texts, "Departure Flights"):
            unknown_streak = 0
            session.tap_text("←", exact=True, timeout_s=5.0)
            continue
        if _has(texts, "Date Selection") or _has(texts, "Select Route"):
            unknown_streak = 0
            session.tap_text("X", exact=True, timeout_s=5.0)
            continue
        close_x = _top_right_x(snapshot)
        if close_x is not None:
            # Promo / location modal on launch: dismiss via its top-right X.
            unknown_streak = 0
            session.tap_detection(close_x, snapshot, settle_s=1.0)
            continue
        if _has(texts, "Home") and home_tab_taps < 2:
            # App resumed on More (or a scrolled Home state): the bottom Home
            # tab is the reliable way back to the search form.
            home_tab_taps += 1
            try:
                session.tap_text(
                    "Home",
                    exact=True,
                    timeout_s=5.0,
                    region=(0.0, 0.80, 1.0, 1.0),
                    settle_s=1.0,
                )
            except ScreenTimeoutError:
                pass
            continue
        if (
            _has(texts, "View All Best Deals")
            or _has(texts, "The Best Deals")
            or _has(texts, "Where Do We Fly?")
        ):
            # Home tab preserves scroll position; swipe down until the search form shows.
            unknown_streak = 0
            width = session.display_w
            height = session.display_h
            session.swipe_display(
                width * 0.5,
                height * 800 / 2220,
                width * 0.5,
                height * 1800 / 2220,
                duration_ms=300,
                settle_s=1.0,
            )
            continue
        unknown_streak += 1
        # A cold app resume can stay on its splash/loading screen for several
        # OCR snapshots before Home or Results appears; do not abort at 3.
        if unknown_streak >= 8:
            raise PegasusAutomationError(
                "Pegasus search form is not visible; open the Home tab first"
            )
        continue
    raise PegasusAutomationError(
        "Pegasus search form did not become visible after recovery"
    )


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
    builders = source_factory or (lambda session: PegasusQuoteSource(session))
    return quote_live.run_live_quote(
        args=args,
        query=query,
        tool="pegasus_quote",
        forbidden_screens=PEGASUS_FORBIDDEN_SCREENS,
        prepare=_prepare_pegasus,
        source_factory=builders,
        fetch=fetch,
        open_backend=open_backend,
        recognition_factory=recognition_factory,
        load_seat=load_seat,
        sleep=sleep,
    )


if __name__ == "__main__":
    raise SystemExit(main())
