#!/usr/bin/env python3
"""Scan a Tutu one-way fare calendar and store host-side observations.

Opens Tutu from Home, picks the directed origin/destination market, reads the
date-picker price grids for the requested date range, appends a ScanRun to
the travel SQLite store and writes Markdown + CSV exports. Search-only: never
logs in, books or pays; always parks the phone Home.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.apps.session import AppSession  # noqa: E402
from farm.apps.tutu import (  # noqa: E402
    TUTU_FORBIDDEN_SCREENS,
    TutuUnsupportedQuery,
    validate_tutu_scope_codes,
)
from farm.apps.tutu_calendar import TutuCalendarSource  # noqa: E402
from farm.registry.seat_config import SeatConfig  # noqa: E402
from farm.runner.loop import append_receipt  # noqa: E402
from farm.travel.calendar import (  # noqa: E402
    CalendarPriceObservation,
    CalendarVerification,
    ScanRun,
    render_fare_calendar_markdown,
)
from farm.travel.model import LegOffer  # noqa: E402
from farm.travel.store import TravelStore  # noqa: E402
from farm.vision.frames import FrameView, fetch_frame  # noqa: E402
from tools import seat_ctl  # noqa: E402
from tools.quote_live import default_recognition  # noqa: E402
from tools.tutu_quote import _launch_tutu  # noqa: E402


def _slug(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value)


def _export_calendar_csv(
    path: Path,
    observations: Sequence[CalendarPriceObservation],
    verifications: Sequence[CalendarVerification],
    offers: dict[str, LegOffer],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    obs_by_date = {item.travel_date: item for item in observations}
    ver_by_date = {item.travel_date: item for item in verifications}
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "source",
                "origin_city",
                "destination_city",
                "travel_date",
                "status",
                "price_minor",
                "currency",
                "observed_at",
                "confidence",
                "evidence_ref",
                "notes",
                "verified_status",
                "verified_at",
                "verified_price_minor",
                "verified_currency",
                "verified_carrier",
                "verified_origin_code",
                "verified_destination_code",
                "verified_depart_local",
                "verified_arrive_local",
                "verified_stops",
                "verified_checked_baggage",
                "verified_fare_key",
                "verified_evidence_ref",
                "verified_notes",
            ]
        )
        for day in sorted(set(obs_by_date) | set(ver_by_date)):
            observation = obs_by_date.get(day)
            verification = ver_by_date.get(day)
            offer = (
                offers.get(verification.offer_id)
                if verification is not None and verification.offer_id
                else None
            )
            writer.writerow(
                [
                    observation.source if observation else (verification.source if verification else ""),
                    observation.origin_city if observation else (verification.origin_city if verification else ""),
                    observation.destination_city if observation else (verification.destination_city if verification else ""),
                    day.isoformat(),
                    observation.status.value if observation else "",
                    observation.price.amount_minor if observation and observation.price else "",
                    observation.price.currency if observation and observation.price else "",
                    observation.observed_at.isoformat() if observation else "",
                    observation.confidence if observation else "",
                    observation.evidence_ref or "" if observation else "",
                    "; ".join(observation.notes) if observation else "",
                    verification.status.value if verification else "",
                    verification.verified_at.isoformat() if verification else "",
                    offer.price.amount_minor if offer is not None else "",
                    offer.price.currency if offer is not None else "",
                    offer.carrier if offer is not None else "",
                    offer.origin.code if offer is not None else "",
                    offer.destination.code if offer is not None else "",
                    offer.depart_local.isoformat() if offer is not None else "",
                    offer.arrive_local.isoformat() if offer is not None else "",
                    offer.stops if offer is not None else "",
                    offer.baggage.checked_included if offer is not None else "",
                    offer.fare_key if offer is not None else "",
                    offer.evidence_ref or "" if offer is not None else "",
                    "; ".join(verification.notes) if verification else "",
                ]
            )


def export_calendar_files(
    store: TravelStore,
    *,
    origin: str,
    destination: str,
    start: date,
    end: date,
    out_dir: Path,
    source: str = "tutu",
) -> tuple[Path, Path]:
    slug = _slug(
        f"{source}_{origin}_{destination}_{start.isoformat()}_{end.isoformat()}"
    )
    observations = store.load_calendar_observations(
        origin=origin,
        destination=destination,
        date_start=start,
        date_end=end,
        source=source,
        latest_only=True,
    )
    verifications = store.load_calendar_verifications(
        origin=origin,
        destination=destination,
        date_start=start,
        date_end=end,
        source=source,
        latest_only=True,
    )
    offers: dict[str, LegOffer] = {}
    for verification in verifications:
        if verification.offer_id and verification.offer_id not in offers:
            loaded = store.load_offer_by_id(verification.offer_id)
            if loaded is not None:
                offers[verification.offer_id] = loaded
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{slug}.csv"
    md_path = out_dir / f"{slug}.md"
    _export_calendar_csv(csv_path, observations, verifications, offers)
    md_path.write_text(
        render_fare_calendar_markdown(
            observations,
            origin_city=origin,
            destination_city=destination,
            verifications=verifications,
            offers_by_id=offers,
        ),
        encoding="utf-8",
    )
    return csv_path, md_path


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
    parser.add_argument("--seat", required=True)
    parser.add_argument("--origin", required=True, help="IATA city code, e.g. MOW")
    parser.add_argument("--destination", required=True, help="IATA city code, e.g. HEL")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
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
    try:
        start = date.fromisoformat(args.start)
        end = date.fromisoformat(args.end)
        if end < start:
            raise ValueError("--end must not be before --start")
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

    slug = _slug(f"tutu_{origin}_{destination}_{start.isoformat()}_{end.isoformat()}")
    log_path = Path(args.log or f"var/log/receipts/{slug}.jsonl")
    session_log = Path(args.session_log or f"var/log/receipts/{slug}_session.jsonl")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out_dir)
    summary: dict[str, object] = {
        "tool": "tutu_calendar",
        "seat": seat.device_id,
        "origin": origin,
        "destination": destination,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "ok": False,
        "error": None,
        "parked_home": True,
    }
    backend = None
    recognition = None
    fetch_fn = fetch or fetch_frame
    opener = open_backend or seat_ctl.open_backend_for_seat
    try:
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
        try:
            if not args.already_open:
                _launch_tutu(session)
            source = (
                source_factory(session)
                if source_factory is not None
                else TutuCalendarSource(
                    session, seat=seat.device_id, sleep=sleep
                )
            )
            run: ScanRun = source.scan(origin, destination, start, end)
            with TravelStore(args.db) as store:
                run_id = store.save_calendar_scan(run)
                csv_path, md_path = export_calendar_files(
                    store,
                    origin=origin,
                    destination=destination,
                    start=start,
                    end=end,
                    out_dir=out_dir,
                )
            counts: dict[str, int] = {}
            for observation in run.observations:
                key = observation.status.value
                counts[key] = counts.get(key, 0) + 1
            summary.update(
                {
                    "ok": True,
                    "run_id": run_id,
                    "counts": counts,
                    "observed_at": run.retrieved_at.isoformat(),
                    "csv": str(csv_path),
                    "markdown": str(md_path),
                }
            )
        except Exception as exc:  # noqa: BLE001
            summary["error"] = f"{type(exc).__name__}: {exc}"
            print(f"calendar scan failed: {summary['error']}", file=sys.stderr)
        finally:
            try:
                session.park_home(settle_s=1.0)
            except Exception:  # noqa: BLE001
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


if __name__ == "__main__":
    raise SystemExit(main())
