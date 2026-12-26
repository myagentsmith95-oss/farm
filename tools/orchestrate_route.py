#!/usr/bin/env python3
"""Orchestrate a cheap-first route calendar build across app/search phases.

The orchestrator is generic: a declarative YAML/JSON playbook names legs,
sources, anchor leg and date-window rules; adapters map source names to phase
command builders. The pure engine lives in ``farm.travel.orchestration``.
Built-in adapters cover the current Tutu, Pegasus and Wizz Air tools; other
apps can be added by registering another ``AppAdapter`` and declaring whether
it supports cheap calendar scans.

Typical MOW -> AYT -> TLL flow:
1. Pegasus AYT->TLL calendar-only scan (anchor leg first).
2. Tutu MOW->AYT cheap month calendar scan.
3. Plan D/D-1 candidate dates from anchor evidence.
4. Tutu search only planned dates, then Pegasus search only anchor dates.
5. Write a JSON manifest with tasks, skip reasons, phases and receipts.

Search-only: never logs in, books or pays. Every phase tool parks the phone
Home; the orchestrator requires the Home-parked receipt before continuing.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml  # type: ignore[import-untyped]

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm.runner.loop import append_receipt  # noqa: E402
from farm.travel.calendar import ObservationStatus  # noqa: E402
from farm.travel.model import ConnectionRule, DateRange  # noqa: E402
from farm.travel.orchestration import (  # noqa: E402
    OrchestrationRequest,
    OrchestrationResult,
    PhaseAction,
    PhaseExecutor,
    PhaseOutcome,
    PhaseRequest,
    orchestrate,
)
from farm.travel.route_plan import (  # noqa: E402
    AvailabilityStatus,
    DateWindowRule,
    LegSpec,
    RoutePlaybook,
)
from farm.travel.store import TravelStore  # noqa: E402

CommandBuilder = Callable[
    [PhaseRequest, "ToolContext", Path, Path], list[str]
]


def _slug(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value)


@dataclass(frozen=True)
class ToolContext:
    seat: str
    seats_file: str = "seats/rig.yaml"
    console: str = "http://127.0.0.1:8000"
    db: str = "var/travel.db"
    out_dir: str = "var/calendars"
    receipts_dir: Path = Path("var/log/receipts")
    python: str = sys.executable


@dataclass(frozen=True)
class AppAdapter:
    """Commands for one app/source; add new apps here or pass at runtime."""

    source: str
    supports_calendar: bool
    build_calendar: CommandBuilder | None = None
    build_search: CommandBuilder | None = None


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


CommandRunner = Callable[[Sequence[str]], CommandResult]


def _run_subprocess(argv: Sequence[str]) -> CommandResult:
    completed = subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        check=False,
    )
    return CommandResult(
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def _source_verify_command(
    request: PhaseRequest,
    context: ToolContext,
    log_path: Path,
    session_log: Path,
    *,
    extra: Sequence[str],
) -> list[str]:
    argv = [
        context.python,
        str(Path(__file__).with_name("source_calendar_verify.py")),
        "--seat",
        context.seat,
        "--seats-file",
        context.seats_file,
        "--console",
        context.console,
        "--source",
        request.source,
        "--origin",
        request.origin,
        "--destination",
        request.destination,
        "--start",
        request.start.isoformat(),
        "--end",
        request.end.isoformat(),
        "--db",
        context.db,
        "--out-dir",
        context.out_dir,
        "--log",
        str(log_path),
        "--session-log",
        str(session_log),
        *extra,
    ]
    return argv


def _dates_arg(request: PhaseRequest) -> list[str]:
    return ["--dates", ",".join(day.isoformat() for day in request.dates)]


def _pegasus_calendar(
    request: PhaseRequest,
    context: ToolContext,
    log_path: Path,
    session_log: Path,
) -> list[str]:
    return _source_verify_command(
        request,
        context,
        log_path,
        session_log,
        extra=["--calendar-only"],
    )


def _source_verify_search(
    request: PhaseRequest,
    context: ToolContext,
    log_path: Path,
    session_log: Path,
) -> list[str]:
    return _source_verify_command(
        request,
        context,
        log_path,
        session_log,
        extra=_dates_arg(request),
    )


def _tutu_calendar(
    request: PhaseRequest,
    context: ToolContext,
    log_path: Path,
    session_log: Path,
) -> list[str]:
    return [
        context.python,
        str(Path(__file__).with_name("tutu_calendar.py")),
        "--seat",
        context.seat,
        "--seats-file",
        context.seats_file,
        "--console",
        context.console,
        "--origin",
        request.origin,
        "--destination",
        request.destination,
        "--start",
        request.start.isoformat(),
        "--end",
        request.end.isoformat(),
        "--db",
        context.db,
        "--out-dir",
        context.out_dir,
        "--log",
        str(log_path),
        "--session-log",
        str(session_log),
    ]


def _tutu_search(
    request: PhaseRequest,
    context: ToolContext,
    log_path: Path,
    session_log: Path,
) -> list[str]:
    return [
        context.python,
        str(Path(__file__).with_name("tutu_calendar_verify.py")),
        "--seat",
        context.seat,
        "--seats-file",
        context.seats_file,
        "--console",
        context.console,
        "--origin",
        request.origin,
        "--destination",
        request.destination,
        "--start",
        request.start.isoformat(),
        "--end",
        request.end.isoformat(),
        "--db",
        context.db,
        "--out-dir",
        context.out_dir,
        "--log",
        str(log_path),
        "--session-log",
        str(session_log),
        *_dates_arg(request),
    ]


def builtin_adapters() -> dict[str, AppAdapter]:
    return {
        "pegasus": AppAdapter(
            source="pegasus",
            supports_calendar=True,
            build_calendar=_pegasus_calendar,
            build_search=_source_verify_search,
        ),
        "tutu": AppAdapter(
            source="tutu",
            supports_calendar=True,
            build_calendar=_tutu_calendar,
            build_search=_tutu_search,
        ),
        "wizzair": AppAdapter(
            source="wizzair",
            supports_calendar=False,
            build_calendar=None,
            build_search=_source_verify_search,
        ),
    }


def _receipt_lines(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        return len(path.read_text(encoding="utf-8").splitlines())
    except OSError:
        return 0


def _json_objects(lines: Sequence[str]) -> list[dict[str, object]]:
    objects: list[dict[str, object]] = []
    for line in reversed(lines):
        text = line.strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            objects.append(parsed)
            break
    return objects


def _read_new_summary(
    log_path: Path,
    previous_lines: int,
    result: CommandResult,
) -> dict[str, object]:
    if log_path.exists():
        try:
            lines = log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        fresh = _json_objects(lines[previous_lines:])
        if fresh:
            return fresh[0]
    stdout_lines = result.stdout.splitlines()
    fresh = _json_objects(stdout_lines)
    return fresh[0] if fresh else {}


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


class SubprocessPhaseExecutor:
    """Run one phase by invoking the adapter's CLI and reading its receipt."""

    def __init__(
        self,
        context: ToolContext | None = None,
        *,
        contexts: Mapping[str, ToolContext] | None = None,
        adapters: Mapping[str, AppAdapter] | None = None,
        run_command: CommandRunner | None = None,
        clock: Callable[[], datetime] | None = None,
        max_workers: int = 2,
    ) -> None:
        if context is None and not contexts:
            raise ValueError("either context or contexts is required")
        if context is not None and contexts is not None:
            raise ValueError("pass either context or contexts, not both")
        source_adapters = adapters or builtin_adapters()
        self.context = context
        self.contexts: dict[str, ToolContext] = {}
        if context is not None and context.seat.strip():
            self.contexts[context.seat.strip().casefold()] = context
        if contexts is not None:
            self.contexts = {
                key.strip().casefold(): value
                for key, value in contexts.items()
            }
        self.adapters = {
            key.casefold(): value for key, value in source_adapters.items()
        }
        self.run_command = run_command or _run_subprocess
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.max_workers = max(1, max_workers)

    def _resolve_context(
        self, request: PhaseRequest
    ) -> tuple[ToolContext | None, str | None]:
        if request.seat:
            context = self.contexts.get(request.seat)
            if context is not None:
                return context, None
            if self.context is not None:
                return None, (
                    f"phase seat {request.seat!r} does not match "
                    f"single-seat executor {self.context.seat!r}"
                )
            return None, f"no execution context for seat {request.seat!r}"
        if self.context is not None:
            return self.context, None
        if len(self.contexts) == 1:
            return next(iter(self.contexts.values())), None
        return None, "phase has no seat and executor has multiple contexts"

    def _phase_paths(
        self, request: PhaseRequest, context: ToolContext
    ) -> tuple[Path, Path]:
        seat_part = f"{request.seat}_" if request.seat else ""
        slug = _slug(
            "orchestrator_"
            f"{seat_part}{request.action.value}_{request.leg_key}_"
            f"{request.source}_{request.origin}_{request.destination}_"
            f"{request.start.isoformat()}_{request.end.isoformat()}"
        )
        log_path = context.receipts_dir / f"{slug}.jsonl"
        session_log = context.receipts_dir / f"{slug}_session.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        return log_path, session_log

    def _calendar_statuses(
        self,
        request: PhaseRequest,
        summary: Mapping[str, object],
        context: ToolContext,
    ) -> dict[date, AvailabilityStatus]:
        statuses: dict[date, AvailabilityStatus] = {}
        raw_days = summary.get("calendar_days")
        if isinstance(raw_days, dict):
            kind_status = {
                "flight": AvailabilityStatus.AVAILABLE,
                "available": AvailabilityStatus.AVAILABLE,
                "no_flight": AvailabilityStatus.NO_SERVICE,
                "no_service": AvailabilityStatus.NO_SERVICE,
                "ambiguous": AvailabilityStatus.UNKNOWN,
                "unknown": AvailabilityStatus.UNKNOWN,
            }
            for kind, values in raw_days.items():
                status = kind_status.get(str(kind))
                if status is None or not isinstance(values, list):
                    continue
                for value in values:
                    try:
                        day = date.fromisoformat(str(value))
                    except ValueError:
                        continue
                    if request.start <= day <= request.end:
                        statuses[day] = status
            return statuses
        with TravelStore(context.db) as store:
            observations = store.load_calendar_observations(
                origin=request.origin,
                destination=request.destination,
                date_start=request.start,
                date_end=request.end,
                source=request.source,
                latest_only=True,
            )
        observation_status = {
            ObservationStatus.OBSERVED: AvailabilityStatus.AVAILABLE,
            ObservationStatus.UNAVAILABLE: AvailabilityStatus.NO_SERVICE,
            ObservationStatus.FAILED: AvailabilityStatus.UNKNOWN,
        }
        for observation in observations:
            statuses[observation.travel_date] = observation_status[
                observation.status
            ]
        return statuses

    def run(self, request: PhaseRequest) -> PhaseOutcome:
        context, context_error = self._resolve_context(request)
        if context is None:
            return PhaseOutcome(
                request=request,
                ok=False,
                error=context_error or "no execution context for phase",
                parked_home=True,
            )
        adapter = self.adapters.get(request.source)
        if adapter is None:
            return PhaseOutcome(
                request=request,
                ok=False,
                error=f"no adapter registered for source {request.source!r}",
                parked_home=True,
            )
        builder = (
            adapter.build_calendar
            if request.action is PhaseAction.CALENDAR_SCAN
            else adapter.build_search
        )
        if builder is None:
            return PhaseOutcome(
                request=request,
                ok=False,
                error=(
                    f"source {adapter.source!r} does not support "
                    f"{request.action.value}"
                ),
                parked_home=True,
            )
        log_path, session_log = self._phase_paths(request, context)
        previous_lines = _receipt_lines(log_path)
        argv = builder(request, context, log_path, session_log)
        result = self.run_command(argv)
        summary = _read_new_summary(log_path, previous_lines, result)
        ok = result.returncode == 0 and summary.get("ok") is True
        parked_home = bool(summary.get("parked_home", False)) if summary else False
        error: str | None = None
        if not ok:
            raw_error = summary.get("error")
            if raw_error:
                error = str(raw_error)
            else:
                detail = (result.stderr.strip() or result.stdout.strip())[-500:]
                error = (
                    f"exit {result.returncode}: {detail}"
                    if detail
                    else f"phase exited {result.returncode} without summary"
                )
        observed_at = _parse_datetime(summary.get("observed_at"))
        if observed_at is None and request.action is PhaseAction.CALENDAR_SCAN:
            observed_at = self.clock()
        expires_at = _parse_datetime(summary.get("expires_at"))
        statuses = (
            self._calendar_statuses(request, summary, context)
            if ok and request.action is PhaseAction.CALENDAR_SCAN
            else {}
        )
        record = dict(summary)
        record["receipt_log"] = str(log_path)
        record["session_log"] = str(session_log)
        if request.seat:
            record["seat"] = request.seat
        return PhaseOutcome(
            request=request,
            ok=ok,
            observed_at=observed_at,
            expires_at=expires_at,
            statuses=statuses,
            summary=record,
            error=error,
            parked_home=parked_home,
        )

    def _run_safe(self, request: PhaseRequest) -> PhaseOutcome:
        try:
            return self.run(request)
        except Exception as exc:  # noqa: BLE001 - phase failure is data
            return PhaseOutcome(
                request=request,
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                parked_home=False,
            )

    def run_wave(
        self, requests: Sequence[PhaseRequest]
    ) -> tuple[PhaseOutcome, ...]:
        batch = tuple(requests)
        if not batch:
            return ()
        workers = min(self.max_workers, len(batch))
        if workers <= 1:
            return tuple(self._run_safe(request) for request in batch)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(self._run_safe, request) for request in batch
            ]
            return tuple(future.result() for future in futures)


def load_playbook(path: Path) -> RoutePlaybook:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("playbook file must contain a mapping")
    raw_legs = data.get("legs")
    legs: list[LegSpec] = []
    if isinstance(raw_legs, dict):
        for key, value in raw_legs.items():
            if not isinstance(value, dict):
                raise ValueError(f"leg {key!r} must be a mapping")
            legs.append(
                LegSpec(
                    key=str(key),
                    origin=str(value["origin"]),
                    destination=str(value["destination"]),
                    sources=tuple(str(item) for item in value["sources"]),
                    direct_only=bool(value.get("direct_only", True)),
                )
            )
    elif isinstance(raw_legs, list):
        for value in raw_legs:
            if not isinstance(value, dict):
                raise ValueError("leg list items must be mappings")
            legs.append(
                LegSpec(
                    key=str(value["key"]),
                    origin=str(value["origin"]),
                    destination=str(value["destination"]),
                    sources=tuple(str(item) for item in value["sources"]),
                    direct_only=bool(value.get("direct_only", True)),
                )
            )
    else:
        raise ValueError("playbook must define legs as a mapping or list")
    raw_rules = data.get("date_rules", [])
    if not isinstance(raw_rules, list):
        raise ValueError("date_rules must be a list")
    rules = tuple(
        DateWindowRule(
            from_leg=str(item["from_leg"]),
            to_leg=str(item["to_leg"]),
            days_before=int(item.get("days_before", 1)),
            days_after=int(item.get("days_after", 0)),
        )
        for item in raw_rules
        if isinstance(item, dict)
    )
    raw_connection = data.get("connection_rule", {})
    if not isinstance(raw_connection, dict):
        raise ValueError("connection_rule must be a mapping")
    connection_rule = ConnectionRule(
        min_layover_minutes=int(
            raw_connection.get("min_layover_minutes", 120)
        ),
        max_layover_minutes=int(
            raw_connection.get("max_layover_minutes", 24 * 60)
        ),
        airport_change_buffer_minutes=int(
            raw_connection.get("airport_change_buffer_minutes", 120)
        ),
        allow_airport_change=bool(
            raw_connection.get("allow_airport_change", False)
        ),
        allow_carrier_change=bool(
            raw_connection.get("allow_carrier_change", True)
        ),
        long_layover_minutes=int(
            raw_connection.get("long_layover_minutes", 12 * 60)
        ),
    )
    max_age_hours = float(data.get("max_evidence_age_hours", 24))
    return RoutePlaybook(
        id=str(data["id"]),
        legs=tuple(legs),
        anchor_leg=str(data["anchor_leg"]),
        date_rules=rules,
        connection_rule=connection_rule,
        max_evidence_age=timedelta(hours=max_age_hours),
        allow_generic_fallback=bool(data.get("allow_generic_fallback", True)),
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    phase_executor: PhaseExecutor | None = None,
    adapters: Mapping[str, AppAdapter] | None = None,
    command_runner: CommandRunner | None = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--playbook", required=True, help="YAML/JSON playbook path")
    parser.add_argument(
        "--seat",
        action="append",
        default=[],
        help="seat id; repeat or use --seats for multiple seats",
    )
    parser.add_argument(
        "--seats",
        default=None,
        help="comma-separated seat ids, e.g. seat1,seat2",
    )
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
    parser.add_argument("--seats-file", default="seats/rig.yaml")
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--db", default="var/travel.db")
    parser.add_argument("--out-dir", default="var/calendars")
    parser.add_argument("--receipts-dir", default="var/log/receipts")
    parser.add_argument("--run-dir", default=None)
    parser.add_argument("--max-parallel", type=int, default=2)
    parser.add_argument(
        "--no-split-search-dates",
        action="store_true",
        help="assign whole search groups instead of splitting dates across seats",
    )
    parser.add_argument("--manifest", default=None)
    args = parser.parse_args(argv)
    try:
        start = date.fromisoformat(args.start)
        end = date.fromisoformat(args.end)
        if end < start:
            raise ValueError("--end must not be before --start")
        if args.max_parallel < 1:
            raise ValueError("--max-parallel must be positive")
        raw_seats: list[str] = []
        for value in args.seat:
            raw_seats.extend(
                part.strip() for part in value.split(",") if part.strip()
            )
        if args.seats:
            raw_seats.extend(
                part.strip() for part in args.seats.split(",") if part.strip()
            )
        seats = tuple(
            dict.fromkeys(seat.casefold() for seat in raw_seats)
        )
        if not seats:
            raise ValueError("at least one --seat or --seats is required")
    except ValueError as exc:
        print(f"bad query: {exc}", file=sys.stderr)
        return 2
    try:
        playbook = load_playbook(Path(args.playbook))
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(f"bad playbook: {exc}", file=sys.stderr)
        return 2

    adapter_map = {
        key.casefold(): value
        for key, value in (adapters or builtin_adapters()).items()
    }
    missing_sources = sorted(
        {
            source
            for leg in playbook.legs
            for source in leg.sources
            if source not in adapter_map
        }
    )
    if missing_sources:
        print(
            "setup error: no adapter registered for sources: "
            + ", ".join(missing_sources),
            file=sys.stderr,
        )
        return 2
    calendar_sources = tuple(
        sorted(
            source
            for source, adapter in adapter_map.items()
            if adapter.supports_calendar
        )
    )
    now_fn = clock or (lambda: datetime.now(timezone.utc))
    request = OrchestrationRequest(
        date_range=DateRange(start, end),
        now=now_fn(),
        playbook=playbook,
        calendar_sources=calendar_sources,
        seats=seats,
        max_parallel=args.max_parallel,
        split_search_dates=not args.no_split_search_dates,
    )
    contexts: dict[str, ToolContext] = {}
    if args.run_dir:
        run_root = Path(args.run_dir)
        for seat in seats:
            contexts[seat] = ToolContext(
                seat=seat,
                seats_file=args.seats_file,
                console=args.console,
                db=str(run_root / seat / "travel.db"),
                out_dir=str(run_root / seat / "calendars"),
                receipts_dir=run_root / seat / "receipts",
                python=sys.executable,
            )
    elif len(seats) == 1:
        seat = seats[0]
        contexts[seat] = ToolContext(
            seat=seat,
            seats_file=args.seats_file,
            console=args.console,
            db=args.db,
            out_dir=args.out_dir,
            receipts_dir=Path(args.receipts_dir),
            python=sys.executable,
        )
    else:
        base_db = Path(args.db)
        out_root = Path(args.out_dir)
        receipts_root = Path(args.receipts_dir)
        for seat in seats:
            contexts[seat] = ToolContext(
                seat=seat,
                seats_file=args.seats_file,
                console=args.console,
                db=str(
                    base_db.with_name(
                        f"{base_db.stem}_{seat}{base_db.suffix}"
                    )
                ),
                out_dir=str(out_root / seat),
                receipts_dir=receipts_root / seat,
                python=sys.executable,
            )
    if phase_executor is not None:
        executor: PhaseExecutor = phase_executor
    else:
        executor = SubprocessPhaseExecutor(
            contexts=contexts,
            adapters=adapter_map,
            run_command=command_runner,
            clock=now_fn,
            max_workers=args.max_parallel,
        )
    result: OrchestrationResult = orchestrate(request, executor)
    manifest = result.to_manifest()
    slug = _slug(
        f"{playbook.id}_{start.isoformat()}_{end.isoformat()}"
    )
    if len(seats) > 1:
        slug = _slug(f"{slug}_{'_'.join(seats)}")
    manifest_path = Path(args.manifest or f"var/plans/{slug}.json")
    manifest["playbook_file"] = str(Path(args.playbook))
    manifest["seat"] = seats[0] if len(seats) == 1 else None
    manifest["seat_contexts"] = {
        seat: {
            "db": context.db,
            "out_dir": context.out_dir,
            "receipts_dir": str(context.receipts_dir),
        }
        for seat, context in contexts.items()
    }
    manifest["manifest_path"] = str(manifest_path)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    receipt_path = Path(args.receipts_dir) / f"orchestrator_{slug}.jsonl"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    append_receipt(
        receipt_path,
        {
            "tool": "orchestrate_route",
            "ok": result.ok,
            "error": result.error,
            "playbook_id": playbook.id,
            "seat": manifest["seat"],
            "seats": list(seats),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "manifest_path": str(manifest_path),
            "phases": len(result.phases),
        },
    )
    print(json.dumps(manifest, ensure_ascii=False))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
