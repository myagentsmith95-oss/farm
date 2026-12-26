#!/usr/bin/env python3
"""Verify Tutu calendar dates with real one-way search results.

Loads the latest Tutu calendar observations for a directed market, searches
observed dates (or every calendar date with --all), appends search runs and
offers, links each attempt through calendar_verifications, and refreshes the
Markdown/CSV calendar with calendar and verified prices. ``--dates`` searches
an explicit candidate date list without requiring those dates to be observed
or calendar-unavailable, which lets a route planner limit expensive searches
after the cheap calendar phase. Search-only: never logs in, books or pays;
always parks the phone Home.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.apps.calendar_verify import VerificationSource, verify_date  # noqa: E402
from farm.apps.session import AppSession  # noqa: E402
from farm.apps.tutu import (  # noqa: E402
    TUTU_FORBIDDEN_SCREENS,
    TutuQuoteSource,
    TutuUnsupportedQuery,
    validate_tutu_scope_codes,
)
from farm.registry.seat_config import SeatConfig  # noqa: E402
from farm.runner.loop import append_receipt  # noqa: E402
from farm.travel.calendar import ObservationStatus, VerificationStatus  # noqa: E402
from farm.travel.store import TravelStore  # noqa: E402
from farm.vision.frames import FrameView, fetch_frame  # noqa: E402
from tools import seat_ctl  # noqa: E402
from tools.quote_live import default_recognition  # noqa: E402
from tools.tutu_calendar import _slug, export_calendar_files  # noqa: E402
from tools.tutu_quote import _launch_tutu  # noqa: E402


def _parse_explicit_dates(raw: str) -> list[date]:
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise ValueError("--dates needs at least one YYYY-MM-DD date")
    return sorted({date.fromisoformat(part) for part in parts})


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch: Callable[[str, str], FrameView] | None = None,
    open_backend: Callable[[SeatConfig], Any] | None = None,
    recognition_factory: Callable[[], Any] | None = None,
    source_factory: Callable[[AppSession], Any] | None = None,
    load_seat: Callable[[str, str], SeatConfig] | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seat", required=True)
    parser.add_argument("--origin", required=True, help="IATA city code, e.g. MOW")
    parser.add_argument(
        "--destination", required=True, help="IATA city code, e.g. EVN, IST, AYT"
    )
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
    parser.add_argument(
        "--all",
        action="store_true",
        help="also search calendar-unavailable/failed dates (default: observed only)",
    )
    parser.add_argument(
        "--failed-only",
        action="store_true",
        help="retry only dates whose latest verification attempt failed",
    )
    parser.add_argument(
        "--dates",
        default=None,
        help=(
            "comma-separated explicit YYYY-MM-DD candidate dates to search "
            "(cannot combine with --all/--failed-only)"
        ),
    )
    parser.add_argument("--retries", type=int, default=1, help="retries per failed date")
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--db", default="var/travel.db")
    parser.add_argument("--out-dir", default="var/calendars")
    parser.add_argument("--log", default=None)
    parser.add_argument("--session-log", default=None)
    parser.add_argument(
        "--already-open",
        action="store_true",
        help="skip Home/drawer launch (Tutu search form already visible)",
    )
    args = parser.parse_args(argv)
    explicit_dates: list[date] | None = None
    try:
        start = date.fromisoformat(args.start)
        end = date.fromisoformat(args.end)
        if end < start:
            raise ValueError("--end must not be before --start")
        if args.retries < 0:
            raise ValueError("--retries must not be negative")
        if args.dates is not None:
            explicit_dates = _parse_explicit_dates(args.dates)
            if args.all or args.failed_only:
                raise ValueError(
                    "--dates cannot be combined with --all or --failed-only"
                )
            outside = [
                day for day in explicit_dates if not start <= day <= end
            ]
            if outside:
                raise ValueError(
                    "--dates outside --start/--end: "
                    + ", ".join(day.isoformat() for day in outside)
                )
    except ValueError as exc:
        print(f"bad query: {exc}", file=sys.stderr)
        return 2

    origin = args.origin.strip().upper()
    destination = args.destination.strip().upper()
    try:
        validate_tutu_scope_codes(origin, destination)
    except TutuUnsupportedQuery as exc:
        print(f"bad query: {exc}", file=sys.stderr)
        return 2

    seat_loader = load_seat or seat_ctl._load_seat
    try:
        seat = seat_loader(args.seats_file, args.seat)
    except KeyError:
        print(f"unknown seat: {args.seat}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"setup error: {exc}", file=sys.stderr)
        return 2

    slug = _slug(
        f"tutu_verify_{origin}_{destination}_{start.isoformat()}_{end.isoformat()}"
    )
    log_path = Path(args.log or f"var/log/receipts/{slug}.jsonl")
    session_log = Path(
        args.session_log or f"var/log/receipts/{slug}_session.jsonl"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out_dir)
    now_fn = clock or (lambda: datetime.now(timezone.utc))
    summary: dict[str, object] = {
        "tool": "tutu_calendar_verify",
        "seat": seat.device_id,
        "origin": origin,
        "destination": destination,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "ok": False,
        "error": None,
        "parked_home": True,
        "dates": 0,
        "attempts": {status.value: 0 for status in VerificationStatus},
    }

    store: TravelStore | None = None
    backend = None
    recognition = None
    fetch_fn = fetch or fetch_frame
    opener = open_backend or seat_ctl.open_backend_for_seat
    try:
        store = TravelStore(args.db)
        refs = store.load_calendar_observation_refs(
            origin=origin,
            destination=destination,
            date_start=start,
            date_end=end,
            source="tutu",
            latest_only=True,
        )
        refs_by_date = {
            ref.observation.travel_date: ref for ref in refs
        }
        if explicit_dates is not None:
            candidates = [
                (
                    day,
                    refs_by_date[day].id if day in refs_by_date else None,
                )
                for day in explicit_dates
            ]
        else:
            if not refs:
                raise RuntimeError(
                    "no calendar observations found for this market/range; "
                    "run tools/tutu_calendar.py first"
                )
            if args.failed_only:
                latest_verifications = store.load_calendar_verifications(
                    origin=origin,
                    destination=destination,
                    date_start=start,
                    date_end=end,
                    source="tutu",
                    latest_only=True,
                )
                failed_dates = {
                    item.travel_date
                    for item in latest_verifications
                    if item.status is VerificationStatus.FAILED
                }
                selected_refs = [
                    ref
                    for ref in refs
                    if ref.observation.travel_date in failed_dates
                ]
            else:
                selected_refs = [
                    ref
                    for ref in refs
                    if args.all or ref.observation.status is ObservationStatus.OBSERVED
                ]
            candidates = [
                (ref.observation.travel_date, ref.id) for ref in selected_refs
            ]
        summary["dates"] = len(candidates)
        summary["selected_dates"] = [
            day.isoformat() for day, _ in candidates
        ]
        if not candidates:
            if args.failed_only:
                summary.update(
                    {
                        "ok": True,
                        "attempts": {
                            status.value: 0 for status in VerificationStatus
                        },
                        "statuses": {
                            status.value: 0 for status in VerificationStatus
                        },
                    }
                )
                append_receipt(log_path, summary)
                print(json.dumps(summary, ensure_ascii=False))
                return 0
            raise RuntimeError(
                "no observed calendar dates to verify (use --all to include "
                "unavailable/failed dates)"
            )
        try:
            backend = opener(seat)
            backend.handshake()
            backend.sync_resolution()
        except Exception as exc:  # noqa: BLE001
            summary["error"] = f"backend unavailable: {exc}"
            print(summary["error"], file=sys.stderr)
            return 1
        recognition = (recognition_factory or default_recognition)()
        session = AppSession(
            fetch_frame=lambda: fetch_fn(args.console, seat.device_id),
            recognition=recognition,
            perform=backend.perform,
            display_w=seat.display_w or 1080,
            display_h=seat.display_h or 2220,
            ocr_model="ru",
            forbidden_screens=TUTU_FORBIDDEN_SCREENS,
            receipt_path=session_log,
            sleep=sleep,
        )
        source: VerificationSource = (
            cast(VerificationSource, source_factory(session))
            if source_factory is not None
            else TutuQuoteSource(session)
        )
        need_return = False
        attempt_counts: dict[str, int] = {
            status.value: 0 for status in VerificationStatus
        }
        try:
            if not args.already_open:
                _launch_tutu(session)
            for day, observation_id in candidates:
                result = verify_date(
                    store=store,
                    source=source,
                    observation_id=observation_id,
                    source_name="tutu",
                    origin=origin,
                    destination=destination,
                    travel_date=day,
                    retries=args.retries,
                    now=now_fn,
                    recover=lambda: _launch_tutu(session),
                    need_return=need_return,
                )
                need_return = result.need_return
                for status, count in result.attempts.items():
                    attempt_counts[status] += count
            csv_path, md_path = export_calendar_files(
                store,
                origin=origin,
                destination=destination,
                start=start,
                end=end,
                out_dir=out_dir,
            )
            latest = store.load_calendar_verifications(
                origin=origin,
                destination=destination,
                date_start=start,
                date_end=end,
                source="tutu",
                latest_only=True,
            )
            latest_counts: dict[str, int] = {
                status.value: 0 for status in VerificationStatus
            }
            for verification in latest:
                latest_counts[verification.status.value] += 1
            summary.update(
                {
                    "ok": True,
                    "attempts": attempt_counts,
                    "statuses": latest_counts,
                    "csv": str(csv_path),
                    "markdown": str(md_path),
                }
            )
        except Exception as exc:  # noqa: BLE001
            summary["error"] = f"{type(exc).__name__}: {exc}"
            print(f"calendar verification failed: {summary['error']}", file=sys.stderr)
        finally:
            try:
                session.park_home(settle_s=1.0)
            except Exception:  # noqa: BLE001
                summary["parked_home"] = False
    except Exception as exc:  # noqa: BLE001
        summary["error"] = f"{type(exc).__name__}: {exc}"
        print(f"calendar verification failed: {summary['error']}", file=sys.stderr)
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
        if store is not None:
            store.close()
    append_receipt(log_path, summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
