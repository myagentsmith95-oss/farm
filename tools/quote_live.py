"""Shared live quote CLI plumbing: hardware/session wiring, receipts, cleanup.

Source-specific tools provide the app label, launch recovery and a
QuoteSource factory; this module owns the bounded query parse, real seat
backend + Maa recognition wiring, JSONL receipts and always-park-Home path.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from datetime import date
from datetime import time as dt_time
from pathlib import Path
from typing import Any

from farm.apps.session import AppSession, ScreenTimeoutError
from farm.registry.seat_config import SeatConfig
from farm.runner.loop import append_receipt
from farm.travel.model import (
    DateRange,
    LegQuery,
    QuoteBatch,
    TimeWindow,
)
from farm.vision.frames import FrameView, fetch_frame
from tools import seat_ctl


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--seat", required=True)
    parser.add_argument("--origin", required=True, help="IATA city/airport code")
    parser.add_argument("--destination", required=True, help="IATA city/airport code")
    parser.add_argument("--date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--direct", action="store_true", help="direct flights only")
    parser.add_argument("--depart-after", default=None, help="HH:MM local")
    parser.add_argument("--depart-before", default=None, help="HH:MM local")
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--log", default=None)
    parser.add_argument("--session-log", default=None)
    parser.add_argument(
        "--already-open",
        action="store_true",
        help="skip Home/drawer launch (app search form already visible)",
    )


def default_recognition() -> Any:
    from farm.vision.maa_adapter import MaaProcessEngine
    from farm.vision.recognition import Recognition

    root = Path(__file__).resolve().parents[1]
    return Recognition(remote_engine=MaaProcessEngine.from_repo_root(root))


def build_query(args: argparse.Namespace) -> LegQuery:
    if (args.depart_after is None) != (args.depart_before is None):
        raise ValueError("--depart-after and --depart-before must be given together")
    window = None
    if args.depart_after is not None:
        start = dt_time.fromisoformat(args.depart_after)
        end = dt_time.fromisoformat(args.depart_before)
        window = TimeWindow(start, end)
    day = date.fromisoformat(args.date)
    return LegQuery(
        origin=args.origin,
        destination=args.destination,
        dates=DateRange(day, day),
        departure_window=window,
        direct_only=args.direct,
    )


def batch_summary(batch: QuoteBatch) -> dict[str, object]:
    coverage = batch.coverage
    return {
        "source": batch.source,
        "retrieved_at": batch.retrieved_at.isoformat(),
        "offers": [
            {
                "carrier": offer.carrier,
                "origin": offer.origin.code,
                "destination": offer.destination.code,
                "depart_local": offer.depart_local.isoformat(),
                "arrive_local": offer.arrive_local.isoformat(),
                "stops": offer.stops,
                "price_minor": offer.price.amount_minor,
                "currency": offer.price.currency,
                "checked_baggage": offer.baggage.checked_included,
                "confidence": round(offer.confidence, 4),
                "evidence_ref": offer.evidence_ref,
            }
            for offer in batch.offers
        ],
        "coverage": {
            "requested_dates": [d.isoformat() for d in coverage.requested_dates],
            "searched_dates": [d.isoformat() for d in coverage.searched_dates],
            "failed_dates": [d.isoformat() for d in coverage.failed_dates],
            "notes": list(coverage.notes),
            "filters_approximate": coverage.filters_approximate,
        },
    }


def launch_app(session: AppSession, app_label: str) -> None:
    """Open an app by launcher label from Home -> app drawer.

    The first swipe also unlocks a sleeping idle screen to Home; retry once
    when the label is absent so the next swipe opens the drawer.
    """
    session.park_home(settle_s=1.0)
    width = session.display_w
    height = session.display_h
    for attempt in range(2):
        session.swipe_display(
            width * 0.5,
            height * 1900 / 2220,
            width * 0.5,
            height * 500 / 2220,
            duration_ms=300,
            settle_s=1.0,
        )
        try:
            session.tap_text(
                app_label, exact=True, timeout_s=5.0, settle_s=1.5
            )
            return
        except ScreenTimeoutError:
            if attempt == 1:
                raise


def run_live_quote(
    *,
    args: argparse.Namespace,
    query: LegQuery,
    tool: str,
    forbidden_screens: Sequence[str],
    prepare: Callable[[AppSession], None],
    source_factory: Callable[[AppSession], Any],
    fetch: Callable[[str, str], FrameView] | None = None,
    open_backend: Callable[[SeatConfig], Any] | None = None,
    recognition_factory: Callable[[], Any] | None = None,
    load_seat: Callable[[str, str], SeatConfig] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    seat_loader = load_seat or seat_ctl._load_seat
    try:
        seat = seat_loader(args.seats_file, args.seat)
    except KeyError:
        print(f"unknown seat: {args.seat}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"setup error: {exc}", file=sys.stderr)
        return 2

    day_label = query.dates.start.isoformat()
    prefix = tool.removesuffix("_quote")
    log_path = Path(
        args.log or f"var/log/receipts/{prefix}_quote_{seat.device_id}_{day_label}.jsonl"
    )
    session_log = Path(
        args.session_log
        or f"var/log/receipts/{prefix}_session_{seat.device_id}_{day_label}.jsonl"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fetch_frame_fn = fetch or fetch_frame
    opener = open_backend or seat_ctl.open_backend_for_seat

    backend = None
    recognition = None
    summary: dict[str, object] = {
        "tool": tool,
        "seat": seat.device_id,
        "query": {
            "origin": query.origin,
            "destination": query.destination,
            "date": day_label,
            "direct_only": query.direct_only,
        },
        "ok": False,
        "error": None,
        "parked_home": True,
    }
    try:
        try:
            backend = opener(seat)
            backend.handshake()
            backend.sync_resolution()
        except Exception as exc:  # noqa: BLE001 - fail closed, report one line
            summary["error"] = f"backend unavailable: {exc}"
            print(summary["error"], file=sys.stderr)
            return 1
        recognition = (recognition_factory or default_recognition)()
        session = AppSession(
            fetch_frame=lambda: fetch_frame_fn(args.console, seat.device_id),
            recognition=recognition,
            perform=backend.perform,
            display_w=seat.display_w or 1080,
            display_h=seat.display_h or 2220,
            ocr_model="ru",
            forbidden_screens=forbidden_screens,
            receipt_path=session_log,
            sleep=sleep,
        )
        try:
            if not args.already_open:
                prepare(session)
            batch = source_factory(session).quotes(query)
            summary.update(batch_summary(batch))
            summary["ok"] = True
        except Exception as exc:  # noqa: BLE001 - report and always park home
            summary["error"] = f"{type(exc).__name__}: {exc}"
            print(f"quote failed: {summary['error']}", file=sys.stderr)
        finally:
            try:
                session.park_home(settle_s=1.0)
            except Exception:  # noqa: BLE001 - cleanup must not mask result
                summary["parked_home"] = False
    finally:
        if recognition is not None:
            try:
                recognition.close()
            except Exception:  # noqa: BLE001
                pass
        if backend is not None:
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass
    append_receipt(log_path, summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 1
