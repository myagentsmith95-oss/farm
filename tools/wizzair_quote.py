#!/usr/bin/env python3
"""Run one live Wizz Air guest quote query through the AppSession seam.

Opens Wizz Air from the Home drawer, dismisses first-run cookie/location
dialogs, recovers to the Flights search form, runs WizzAirQuoteSource with
forbidden booking/payment guards, writes receipts and always parks Home.
Never signs in, books or pays.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.apps.session import AppSession, ScreenTimeoutError  # noqa: E402
from farm.apps.wizzair import WIZZ_FORBIDDEN_SCREENS, WizzAirQuoteSource  # noqa: E402
from farm.apps.wizzair_errors import WizzAirAutomationError  # noqa: E402
from farm.registry.seat_config import SeatConfig  # noqa: E402
from farm.travel.model import LegQuery  # noqa: E402
from farm.vision.frames import FrameView  # noqa: E402
from farm.vision.recognition import Detection, TextTarget  # noqa: E402
from tools import quote_live  # noqa: E402
from tools.quote_live import (  # noqa: E402
    add_common_arguments,
    build_query,
    default_recognition,
    launch_app,
)

APP_LABEL = "Wizz Air"
_default_recognition = default_recognition


def _has(text: str, needle: str) -> bool:
    return needle.casefold() in text.casefold()


def _tap_if_visible(session: AppSession, label: str) -> bool:
    try:
        session.tap_text(label, exact=True, timeout_s=3.0, settle_s=1.0)
    except ScreenTimeoutError:
        return False
    return True


def _tap_top_close(session: AppSession, snapshot: Any) -> bool:
    close = [
        det
        for det in snapshot.detections
        if det.text
        and det.text.strip().casefold() in ("x", "×", "✕")
        and det.center[1] < 0.20 * snapshot.view.height
    ]
    if not close:
        return False
    det = min(close, key=lambda d: d.box[1])
    box = det.box
    # Single-glyph OCR boxes can include right-side padding; tap the left
    # third of the box so the close icon itself receives the touch. Reuse the
    # same snapshot (and its forbidden-screen guard) to avoid a stale-frame
    # double tap that opens the hamburger drawer on the form underneath.
    fx = float(box[0]) + 0.30 * float(box[2])
    fy = float(box[1]) + 0.50 * float(box[3])
    adjusted = Detection(
        box=(fx, fy, 1.0, 1.0),
        score=det.score,
        text=det.text,
        label=det.label,
        engine=det.engine,
        latency_ms=det.latency_ms,
    )
    session.tap_detection(adjusted, snapshot, settle_s=1.5)
    return True


def _wait_for_form_after_close(session: AppSession) -> None:
    try:
        session.wait_for(
            TextTarget("Leaving from", mode="contains"), timeout_s=5.0
        )
    except ScreenTimeoutError:
        pass


def _is_form_texts(texts: str) -> bool:
    return _has(texts, "Search flights") and (
        _has(texts, "Leaving from") or _has(texts, "LEAVING FROM")
    )


def _recover_wizzair(session: AppSession) -> None:
    """Recover the already-launched Wizz Air app to its Flights search form."""
    form_sightings = 0
    for _ in range(20):
        snapshot = session.snapshot()
        texts = " ".join(snapshot.texts)
        if not _is_form_texts(texts):
            form_sightings = 0
        if _has(texts, "Cookie Notice"):
            if not _tap_if_visible(session, "Deny"):
                _tap_if_visible(session, "Accept All")
            continue
        if _has(texts, "Allow Wizz Air to access") or _has(texts, "location?"):
            deny_forever = [
                det
                for det in snapshot.detections
                if det.text
                and (
                    "ask again" in det.text.casefold()
                    or "deny &" in det.text.casefold()
                    or "deny and" in det.text.casefold()
                )
            ]
            deny_once = [
                det
                for det in snapshot.detections
                if det.text and det.text.strip().casefold() == "deny"
            ]
            if deny_forever:
                session.tap_detection(
                    min(deny_forever, key=lambda d: d.box[1]),
                    snapshot,
                    settle_s=1.0,
                )
            elif deny_once:
                session.tap_detection(
                    min(deny_once, key=lambda d: d.box[1]),
                    snapshot,
                    settle_s=1.0,
                )
            else:
                _tap_if_visible(session, "Deny")
            continue
        if _is_form_texts(texts):
            # Require two consecutive form frames: closing a Wizz overlay can
            # tap through to the hamburger/backdrop for a moment.
            form_sightings += 1
            if form_sightings >= 2:
                return
            time.sleep(0.2)
            continue
        if _has(texts, "BOOKING") and _has(texts, "PLANNING"):
            # Hamburger drawer left open by a route-picker X tap-through.
            session.tap_display(
                float(session.display_w) * 900 / 1080,
                float(session.display_h) * 1000 / 2220,
                settle_s=1.5,
                guard=True,
            )
            _wait_for_form_after_close(session)
            continue
        if _has(texts, "Select flight outbound"):
            if not _tap_if_visible(session, "←"):
                session.press_key("BACK", settle_s=1.0, guard=True)
            continue
        if _has(texts, "Select dates") or _has(texts, "Select date"):
            if _tap_top_close(session, snapshot):
                _wait_for_form_after_close(session)
            else:
                session.press_key("BACK", settle_s=1.0, guard=True)
            continue
        if not _has(texts, "Search flights") and (
            _has(texts, "Leaving from") or _has(texts, "Going to")
        ):
            # Route picker overlay: its title/header can look like the form.
            if _tap_top_close(session, snapshot):
                _wait_for_form_after_close(session)
            else:
                session.press_key("BACK", settle_s=1.0, guard=True)
            continue
        if (
            _has(texts, "Boarding cards")
            or _has(texts, "Shop onboard")
        ) and not _has(texts, "Search flights"):
            # A prior recovery tap-through can land on a bottom-nav tab.
            arrows = [
                det
                for det in snapshot.detections
                if det.text
                and det.text.strip() in ("←", "<")
                and det.center[1] < 0.20 * snapshot.view.height
            ]
            if arrows:
                session.tap_detection(
                    min(arrows, key=lambda d: d.box[1]), snapshot, settle_s=1.0
                )
            elif not _tap_top_close(session, snapshot):
                session.press_key("BACK", settle_s=1.0, guard=True)
            continue
        if _has(texts, "Not now"):
            if _tap_if_visible(session, "Not now"):
                continue
        if _has(texts, "Skip"):
            if _tap_if_visible(session, "Skip"):
                continue
        time.sleep(0.5)
    raise WizzAirAutomationError(
        "Wizz Air search form did not become visible after recovery"
    )


def _prepare_wizzair(session: AppSession) -> None:
    """Open Wizz Air and recover from first-run/session overlays to its form."""
    launch_app(session, APP_LABEL)
    _recover_wizzair(session)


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
    builders = source_factory or (lambda session: WizzAirQuoteSource(session))
    return quote_live.run_live_quote(
        args=args,
        query=query,
        tool="wizzair_quote",
        forbidden_screens=WIZZ_FORBIDDEN_SCREENS,
        prepare=_prepare_wizzair,
        source_factory=builders,
        fetch=fetch,
        open_backend=open_backend,
        recognition_factory=recognition_factory,
        load_seat=load_seat,
        sleep=sleep,
    )


if __name__ == "__main__":
    raise SystemExit(main())
