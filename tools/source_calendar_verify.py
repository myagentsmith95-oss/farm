#!/usr/bin/env python3
"""Build a verified day calendar for a source without a price grid.

Pegasus and Wizz do not expose a Tutu-style price calendar. Pegasus is first
scanned at month level from one date-picker session: no-flight dates are
recorded without searching, and only flight (or ambiguous) dates run a full
search. If month-level scanning is unavailable or fails, the tool falls back
to searching every date. Every result is appended as standalone calendar
verifications (observation_id is NULL), then exported as Markdown/CSV.

Phases can be split explicitly:

* ``--calendar-only`` runs only the cheap month-level classification, records
  no-flight dates, and performs zero offer searches.
* ``--dates YYYY-MM-DD,...`` skips calendar scanning and searches exactly the
  supplied candidate dates.

Search-only: never logs in, books or pays.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.apps.pegasus import PEGASUS_FORBIDDEN_SCREENS, PegasusQuoteSource  # noqa: E402
from farm.apps.pegasus_calendar import CalendarDayKind  # noqa: E402
from farm.apps.pegasus_errors import PegasusNoFlightDate  # noqa: E402
from farm.apps.session import AppSession  # noqa: E402
from farm.apps.wizzair import WIZZ_FORBIDDEN_SCREENS, WizzAirQuoteSource  # noqa: E402
from farm.registry.seat_config import SeatConfig  # noqa: E402
from farm.runner.loop import append_receipt  # noqa: E402
from farm.travel.calendar import CalendarVerification, VerificationStatus  # noqa: E402
from farm.travel.model import DateRange, LegQuery  # noqa: E402
from farm.travel.store import TravelStore  # noqa: E402
from farm.travel.verification import select_direct_offer  # noqa: E402
from farm.vision.frames import FrameView, fetch_frame  # noqa: E402
from tools import seat_ctl  # noqa: E402
from tools.pegasus_quote import _prepare_pegasus  # noqa: E402
from tools.quote_live import default_recognition  # noqa: E402
from tools.tutu_calendar import _slug, export_calendar_files  # noqa: E402
from tools.wizzair_quote import _prepare_wizzair  # noqa: E402


def _parse_explicit_dates(raw: str) -> list[date]:
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise ValueError("--dates needs at least one YYYY-MM-DD date")
    return sorted({date.fromisoformat(part) for part in parts})


def _calendar_day_summary(
    kinds: dict[date, CalendarDayKind], days: Sequence[date]
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {
        kind.value: [] for kind in CalendarDayKind
    }
    for day in days:
        kind = kinds.get(day, CalendarDayKind.AMBIGUOUS)
        result[kind.value].append(day.isoformat())
    return result


def _guard_all_no_flight_month(
    kinds: dict[date, CalendarDayKind], days: Sequence[date]
) -> tuple[dict[date, CalendarDayKind], bool]:
    """Never trust an all-no-flight month without at least one flight marker."""
    if not days or any(kinds.get(day) is CalendarDayKind.FLIGHT for day in days):
        return kinds, False
    guarded = dict(kinds)
    for day in days:
        guarded[day] = CalendarDayKind.AMBIGUOUS
    return guarded, True


def _no_flight_verification(
    *,
    source: str,
    origin: str,
    destination: str,
    day: date,
    verified_at: datetime,
    notes: tuple[str, ...],
) -> CalendarVerification:
    return CalendarVerification(
        observation_id=None,
        source=source,
        origin_city=origin,
        destination_city=destination,
        travel_date=day,
        status=VerificationStatus.NO_FLIGHT,
        verified_at=verified_at,
        notes=notes,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch: Callable[[str, str], FrameView] | None = None,
    open_backend: Callable[[SeatConfig], Any] | None = None,
    recognition_factory: Callable[[], Any] | None = None,
    source_factory: Callable[[AppSession], Any] | None = None,
    prepare: Callable[[AppSession], None] | None = None,
    load_seat: Callable[[str, str], SeatConfig] | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seat", required=True)
    parser.add_argument("--source", required=True, choices=("pegasus", "wizzair"))
    parser.add_argument("--origin", required=True)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
    parser.add_argument("--retries", type=int, default=0)
    parser.add_argument(
        "--calendar-only",
        action="store_true",
        help="run only the cheap month calendar scan; never search offers",
    )
    parser.add_argument(
        "--dates",
        default=None,
        help="comma-separated explicit YYYY-MM-DD dates to search; skips calendar scan",
    )
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--db", default="var/travel.db")
    parser.add_argument("--out-dir", default="var/calendars")
    parser.add_argument("--log", default=None)
    parser.add_argument("--session-log", default=None)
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
            if args.calendar_only:
                raise ValueError("--calendar-only cannot be combined with --dates")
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
    source_name = args.source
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
        f"{source_name}_verify_{origin}_{destination}_{start.isoformat()}_{end.isoformat()}"
    )
    log_path = Path(args.log or f"var/log/receipts/{slug}.jsonl")
    session_log = Path(
        args.session_log or f"var/log/receipts/{slug}_session.jsonl"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out_dir)
    now_fn = clock or (lambda: datetime.now(timezone.utc))
    phase = (
        "calendar-only"
        if args.calendar_only
        else ("search-only" if explicit_dates is not None else "full")
    )
    summary: dict[str, object] = {
        "tool": "source_calendar_verify",
        "source": source_name,
        "seat": seat.device_id,
        "origin": origin,
        "destination": destination,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "phase": phase,
        "ok": False,
        "error": None,
        "parked_home": True,
        "dates": (end - start).days + 1,
        "search_dates": (
            0
            if args.calendar_only
            else len(explicit_dates)
            if explicit_dates is not None
            else (end - start).days + 1
        ),
        "quote_calls": 0,
        "attempts": {status.value: 0 for status in VerificationStatus},
    }

    store: TravelStore | None = None
    backend = None
    recognition = None
    fetch_fn = fetch or fetch_frame
    opener = open_backend or seat_ctl.open_backend_for_seat
    try:
        store = TravelStore(args.db)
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
            forbidden_screens=(
                PEGASUS_FORBIDDEN_SCREENS
                if source_name == "pegasus"
                else WIZZ_FORBIDDEN_SCREENS
            ),
            receipt_path=session_log,
            sleep=sleep,
        )
        if source_factory is not None:
            source = source_factory(session)
        elif source_name == "pegasus":
            source = PegasusQuoteSource(session, manage_preferences=False)
        else:
            source = WizzAirQuoteSource(session)
        prepare_fn = prepare or (
            _prepare_pegasus if source_name == "pegasus" else _prepare_wizzair
        )
        attempt_counts: dict[str, int] = {
            status.value: 0 for status in VerificationStatus
        }
        source_return = getattr(source, "return_to_search_form", None)
        source_preferences = (
            getattr(source, "ensure_preferences", None)
            if source_name == "pegasus"
            else None
        )
        preferences_verified = False
        need_prepare = True
        calendar_kinds: dict[date, CalendarDayKind] = {}
        calendar_scan_error: str | None = None
        calendar_scan_guard: str | None = None
        calendar_scan_mode = (
            "skipped (explicit --dates)"
            if explicit_dates is not None
            else "not available"
        )
        quote_calls = 0
        all_days = [
            start + timedelta(days=offset)
            for offset in range((end - start).days + 1)
        ]
        search_days = (
            []
            if args.calendar_only
            else (explicit_dates if explicit_dates is not None else all_days)
        )
        try:
            classify_calendar = getattr(source, "calendar_day_kinds", None)
            if args.calendar_only:
                if not callable(classify_calendar):
                    raise RuntimeError(
                        f"source {source_name} does not support calendar-only scan"
                    )
                prepare_fn(session)
                if callable(source_preferences) and not preferences_verified:
                    source_preferences()
                    preferences_verified = True
                need_prepare = False
                calendar_kinds = classify_calendar(
                    origin, destination, all_days
                )
                calendar_kinds, guarded = _guard_all_no_flight_month(
                    calendar_kinds, all_days
                )
                if guarded:
                    calendar_scan_guard = (
                        "all-no-flight month downgraded to ambiguous"
                    )
                calendar_scan_mode = "month-level"
                for day in all_days:
                    if calendar_kinds.get(day) is CalendarDayKind.NO_FLIGHT:
                        no_flight = _no_flight_verification(
                            source=source_name,
                            origin=origin,
                            destination=destination,
                            day=day,
                            verified_at=now_fn(),
                            notes=(
                                "month-level calendar scan classified this date as "
                                "no flight (no price marker or bold day signal)",
                            ),
                        )
                        store.save_calendar_verification(no_flight)
                        attempt_counts[no_flight.status.value] += 1
            elif (
                source_name == "pegasus"
                and callable(classify_calendar)
                and explicit_dates is None
            ):
                try:
                    prepare_fn(session)
                    if (
                        callable(source_preferences)
                        and not preferences_verified
                    ):
                        source_preferences()
                        preferences_verified = True
                    need_prepare = False
                    calendar_kinds = classify_calendar(
                        origin, destination, all_days
                    )
                    calendar_kinds, guarded = _guard_all_no_flight_month(
                        calendar_kinds, all_days
                    )
                    if guarded:
                        calendar_scan_guard = (
                            "all-no-flight month downgraded to ambiguous"
                        )
                    calendar_scan_mode = "month-level"
                except Exception as exc:  # noqa: BLE001 - fall back to per-day
                    calendar_scan_error = f"{type(exc).__name__}: {exc}"
                    calendar_scan_mode = "per-day fallback"
                    calendar_kinds = {}
                    need_prepare = True
            for day in search_days:
                query = LegQuery(
                    origin,
                    destination,
                    DateRange(day, day),
                    direct_only=True,
                )
                if calendar_kinds.get(day) is CalendarDayKind.NO_FLIGHT:
                    no_flight = _no_flight_verification(
                        source=source_name,
                        origin=origin,
                        destination=destination,
                        day=day,
                        verified_at=now_fn(),
                        notes=(
                            "month-level calendar scan classified this date as "
                            "no flight (no price marker or bold day signal)",
                        ),
                    )
                    store.save_calendar_verification(no_flight)
                    attempt_counts[no_flight.status.value] += 1
                    continue
                for _ in range(1 + args.retries):
                    try:
                        if need_prepare:
                            prepare_fn(session)
                            if (
                                callable(source_preferences)
                                and not preferences_verified
                            ):
                                source_preferences()
                                preferences_verified = True
                            need_prepare = False
                        elif callable(source_return):
                            try:
                                source_return()
                            except Exception:  # noqa: BLE001
                                prepare_fn(session)
                        else:
                            prepare_fn(session)
                        quote_calls += 1
                        batch = source.quotes(query)
                        saved = store.save_batch_with_offer_ids(batch)
                        selected = select_direct_offer(batch)
                        if selected is None:
                            verification = CalendarVerification(
                                observation_id=None,
                                source=source_name,
                                origin_city=origin,
                                destination_city=destination,
                                travel_date=day,
                                status=VerificationStatus.NO_DIRECT_OFFER,
                                verified_at=now_fn(),
                                search_run_id=saved.run_id,
                                notes=("search found no direct non-separate offer",),
                            )
                        else:
                            index, offer = selected
                            verification = CalendarVerification(
                                observation_id=None,
                                source=source_name,
                                origin_city=origin,
                                destination_city=destination,
                                travel_date=day,
                                status=VerificationStatus.VERIFIED,
                                verified_at=now_fn(),
                                search_run_id=saved.run_id,
                                offer_id=saved.offer_ids[index],
                                notes=(
                                    f"selected {offer.origin.code}->{offer.destination.code} "
                                    f"{offer.carrier} {offer.price.amount_minor / 100:.2f} "
                                    f"{offer.price.currency}",
                                ),
                            )
                        store.save_calendar_verification(verification)
                        attempt_counts[verification.status.value] += 1
                        break
                    except PegasusNoFlightDate as exc:
                        # The flow closed the date picker back to the form, so
                        # the next day can reuse the form without relaunching.
                        need_prepare = False
                        no_flight = _no_flight_verification(
                            source=source_name,
                            origin=origin,
                            destination=destination,
                            day=day,
                            verified_at=now_fn(),
                            notes=(
                                "calendar date has no price marker; treated as no flight",
                                f"{type(exc).__name__}: {exc}",
                            ),
                        )
                        store.save_calendar_verification(no_flight)
                        attempt_counts[no_flight.status.value] += 1
                        break
                    except Exception as exc:  # noqa: BLE001 - failed attempts are data
                        need_prepare = True
                        failed = CalendarVerification(
                            observation_id=None,
                            source=source_name,
                            origin_city=origin,
                            destination_city=destination,
                            travel_date=day,
                            status=VerificationStatus.FAILED,
                            verified_at=now_fn(),
                            notes=(f"{type(exc).__name__}: {exc}",),
                        )
                        store.save_calendar_verification(failed)
                        attempt_counts[VerificationStatus.FAILED.value] += 1
            csv_path, md_path = export_calendar_files(
                store,
                origin=origin,
                destination=destination,
                start=start,
                end=end,
                out_dir=out_dir,
                source=source_name,
            )
            latest = store.load_calendar_verifications(
                origin=origin,
                destination=destination,
                date_start=start,
                date_end=end,
                source=source_name,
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
                    "quote_calls": quote_calls,
                    "calendar_scan": calendar_scan_mode,
                    "calendar_scan_error": calendar_scan_error,
                    "calendar_scan_guard": calendar_scan_guard,
                    "observed_at": now_fn().isoformat(),
                    "csv": str(csv_path),
                    "markdown": str(md_path),
                }
            )
            if args.calendar_only:
                summary["calendar_days"] = _calendar_day_summary(
                    calendar_kinds, all_days
                )
        except Exception as exc:  # noqa: BLE001
            summary["error"] = f"{type(exc).__name__}: {exc}"
            print(f"source calendar verification failed: {summary['error']}", file=sys.stderr)
        finally:
            try:
                session.park_home(settle_s=1.0)
            except Exception:  # noqa: BLE001
                summary["parked_home"] = False
    except Exception as exc:  # noqa: BLE001
        summary["error"] = f"{type(exc).__name__}: {exc}"
        print(f"source calendar verification failed: {summary['error']}", file=sys.stderr)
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
