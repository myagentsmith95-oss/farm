"""Generic route-calendar orchestration over cheap calendar and search phases.

The orchestrator is source-agnostic: callers supply a declarative route plan
(or generic legs), the set of sources that support cheap calendar scans, and a
PhaseExecutor implementation that knows how to run one phase on a source/app.
The engine itself has no phone, OCR, subprocess, app or storage imports.

Execution order:

1. Run cheap calendar scans for calendar-capable sources, anchor leg first.
   Failed calendar scans are recorded as uncertainty and never prune dates.
2. Convert calendar outcomes into AvailabilityEvidence and call
   farm.travel.route_plan.plan_route.
3. Group the resulting SearchTasks by (leg, source) and run one explicit
   search-dates phase per group. Search failures stop the remaining work.
4. Return the plan, phase outcomes and a JSON-serializable manifest explaining
   every searched and skipped date.

Other apps plug in by implementing PhaseExecutor and declaring which sources
support calendar scans; neither the planner nor the orchestrator depends on
Tutu or Pegasus.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol

from farm.travel.model import DateRange
from farm.travel.route_plan import (
    AvailabilityEvidence,
    AvailabilityStatus,
    LegSpec,
    PlanResult,
    RoutePlaybook,
    SearchTask,
    SkipDecision,
    plan_route,
)


class PhaseAction(StrEnum):
    CALENDAR_SCAN = "calendar_scan"
    SEARCH_DATES = "search_dates"


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _normalize_source(value: str) -> str:
    text = value.strip().casefold()
    if not text:
        raise ValueError("source must not be empty")
    return text


def _normalize_code(value: str, name: str) -> str:
    text = value.strip().upper()
    if not text:
        raise ValueError(f"{name} must not be empty")
    return text


def _normalize_seat(value: str) -> str:
    return value.strip().casefold()


@dataclass(frozen=True)
class PhaseRequest:
    """One cheap calendar or explicit search phase for a single source/leg."""

    action: PhaseAction
    source: str
    origin: str
    destination: str
    start: date
    end: date
    dates: tuple[date, ...] = ()
    leg_key: str = ""
    direct_only: bool = True
    seat: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.action, PhaseAction):
            raise ValueError("action must be PhaseAction")
        source = _normalize_source(self.source)
        origin = _normalize_code(self.origin, "origin")
        destination = _normalize_code(self.destination, "destination")
        if not isinstance(self.start, date) or not isinstance(self.end, date):
            raise ValueError("phase start/end must be dates")
        if self.end < self.start:
            raise ValueError("phase end must not be before start")
        dates = tuple(dict.fromkeys(self.dates))
        for day in dates:
            if not isinstance(day, date):
                raise ValueError("phase dates must be dates")
            if not self.start <= day <= self.end:
                raise ValueError("phase date outside start/end")
        leg_key = self.leg_key.strip()
        seat = _normalize_seat(self.seat)
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "destination", destination)
        object.__setattr__(self, "dates", dates)
        object.__setattr__(self, "leg_key", leg_key)
        object.__setattr__(self, "seat", seat)


@dataclass(frozen=True)
class PhaseWave:
    """Phases that may run concurrently on distinct seats."""

    phases: tuple[PhaseRequest, ...]

    def __post_init__(self) -> None:
        phases = tuple(self.phases)
        seats = [phase.seat for phase in phases]
        if any(not seat for seat in seats):
            raise ValueError("every phase in a wave needs a seat")
        if len(seats) != len(set(seats)):
            raise ValueError("a seat can run only one phase per wave")
        object.__setattr__(self, "phases", phases)


def normalize_seats(seats: Sequence[str]) -> tuple[str, ...]:
    normalized = tuple(
        dict.fromkeys(_normalize_seat(seat) for seat in seats)
    )
    if any(not seat for seat in normalized):
        raise ValueError("seat id must not be empty")
    return normalized


def split_search_phase(
    request: PhaseRequest,
    seats: Sequence[str],
    *,
    max_chunks: int | None = None,
) -> tuple[PhaseRequest, ...]:
    """Split an explicit search-dates request into balanced seat chunks."""
    if request.action is not PhaseAction.SEARCH_DATES:
        raise ValueError("only search_dates phases can be split by date")
    normalized_seats = normalize_seats(seats)
    if not normalized_seats:
        raise ValueError("at least one seat is required")
    if not request.dates:
        raise ValueError("search phase needs at least one date")
    limit = len(normalized_seats)
    if max_chunks is not None:
        if isinstance(max_chunks, bool) or max_chunks < 1:
            raise ValueError("max_chunks must be a positive integer")
        limit = min(limit, max_chunks)
    chunk_count = min(limit, len(request.dates))
    base, extra = divmod(len(request.dates), chunk_count)
    chunks: list[PhaseRequest] = []
    offset = 0
    for index in range(chunk_count):
        size = base + (1 if index < extra else 0)
        dates = request.dates[offset : offset + size]
        offset += size
        chunks.append(
            replace(request, dates=dates, seat=normalized_seats[index])
        )
    return tuple(chunks)


def schedule_phases(
    phases: Sequence[PhaseRequest],
    seats: Sequence[str],
    max_parallel: int = 1,
) -> tuple[PhaseWave, ...]:
    """Pack phases into waves with one phase per seat and bounded parallelism."""
    normalized_seats = normalize_seats(seats)
    if not normalized_seats:
        raise ValueError("at least one seat is required")
    if isinstance(max_parallel, bool) or max_parallel < 1:
        raise ValueError("max_parallel must be a positive integer")
    limit = min(max_parallel, len(normalized_seats))
    pending = list(phases)
    waves: list[PhaseWave] = []
    while pending:
        used: set[str] = set()
        wave: list[PhaseRequest] = []
        remaining: list[PhaseRequest] = []
        for request in pending:
            if len(wave) >= limit:
                remaining.append(request)
                continue
            if request.seat:
                if request.seat not in normalized_seats:
                    raise ValueError(
                        f"phase seat is not in seat pool: {request.seat!r}"
                    )
                if request.seat in used:
                    remaining.append(request)
                    continue
                seat = request.seat
            else:
                free = [
                    seat for seat in normalized_seats if seat not in used
                ]
                if not free:
                    remaining.append(request)
                    continue
                seat = free[0]
            scheduled = (
                request if request.seat else replace(request, seat=seat)
            )
            wave.append(scheduled)
            used.add(seat)
        if not wave:
            raise ValueError("could not schedule phases onto seats")
        waves.append(PhaseWave(tuple(wave)))
        pending = remaining
    return tuple(waves)


def split_and_schedule_search(
    requests: Sequence[PhaseRequest],
    seats: Sequence[str],
    max_parallel: int = 1,
) -> tuple[PhaseWave, ...]:
    """Split each search request across available workers and schedule waves."""
    normalized_seats = normalize_seats(seats)
    if not normalized_seats:
        raise ValueError("at least one seat is required")
    if isinstance(max_parallel, bool) or max_parallel < 1:
        raise ValueError("max_parallel must be a positive integer")
    workers = min(len(normalized_seats), max_parallel)
    split_requests: list[PhaseRequest] = []
    for request in requests:
        if request.action is PhaseAction.SEARCH_DATES:
            split_requests.extend(
                split_search_phase(
                    request,
                    normalized_seats[:workers],
                    max_chunks=workers,
                )
            )
        else:
            split_requests.append(request)
    return schedule_phases(split_requests, normalized_seats, max_parallel)


@dataclass(frozen=True)
class PhaseOutcome:
    """Result of one phase; calendar outcomes carry date-level availability."""

    request: PhaseRequest
    ok: bool
    observed_at: datetime | None = None
    expires_at: datetime | None = None
    statuses: dict[date, AvailabilityStatus] = field(default_factory=dict)
    summary: dict[str, object] = field(default_factory=dict)
    error: str | None = None
    parked_home: bool = True

    def __post_init__(self) -> None:
        if self.observed_at is not None:
            _require_aware(self.observed_at, "observed_at")
        if self.expires_at is not None:
            _require_aware(self.expires_at, "expires_at")
            if self.observed_at is not None and self.expires_at < self.observed_at:
                raise ValueError("expires_at must not be before observed_at")
        statuses = dict(self.statuses)
        for day, status in statuses.items():
            if not isinstance(day, date):
                raise ValueError("calendar status keys must be dates")
            if not isinstance(status, AvailabilityStatus):
                raise ValueError("calendar status values must be AvailabilityStatus")
        object.__setattr__(self, "statuses", statuses)
        object.__setattr__(self, "summary", dict(self.summary))


class PhaseExecutor(Protocol):
    """Runs one phase on one source/app and returns evidence or search status."""

    def run(self, request: PhaseRequest) -> PhaseOutcome:
        ...


@dataclass(frozen=True)
class OrchestrationRequest:
    date_range: DateRange
    now: datetime
    playbook: RoutePlaybook | None = None
    legs: tuple[LegSpec, ...] = ()
    calendar_sources: tuple[str, ...] = ()
    evidence: tuple[AvailabilityEvidence, ...] = ()
    seats: tuple[str, ...] = ()
    max_parallel: int = 1
    split_search_dates: bool = True

    def __post_init__(self) -> None:
        _require_aware(self.now, "now")
        legs = tuple(self.legs)
        calendar_sources = tuple(
            dict.fromkeys(
                _normalize_source(source) for source in self.calendar_sources
            )
        )
        evidence = tuple(self.evidence)
        seats = normalize_seats(self.seats)
        if isinstance(self.max_parallel, bool) or self.max_parallel < 1:
            raise ValueError("max_parallel must be a positive integer")
        object.__setattr__(self, "legs", legs)
        object.__setattr__(self, "calendar_sources", calendar_sources)
        object.__setattr__(self, "evidence", evidence)
        object.__setattr__(self, "seats", seats)


@dataclass(frozen=True)
class OrchestrationResult:
    request: OrchestrationRequest
    plan: PlanResult
    phases: tuple[PhaseOutcome, ...]
    ok: bool
    error: str | None = None

    def to_manifest(self) -> dict[str, object]:
        """Return a JSON-safe record of the plan, phases and skip reasons."""
        plan = self.plan
        return {
            "orchestration": "route_calendar_v1",
            "ok": self.ok,
            "error": self.error,
            "playbook_id": plan.playbook_id,
            "date_range": {
                "start": self.request.date_range.start.isoformat(),
                "end": self.request.date_range.end.isoformat(),
            },
            "calendar_sources": list(self.request.calendar_sources),
            "seats": list(self.request.seats),
            "max_parallel": self.request.max_parallel,
            "plan": {
                "fallback_used": plan.fallback_used,
                "fallback_reason": (
                    plan.fallback_reason.value
                    if plan.fallback_reason is not None
                    else None
                ),
                "blocked_reason": (
                    plan.blocked_reason.value
                    if plan.blocked_reason is not None
                    else None
                ),
                "tasks": [_task_record(task) for task in plan.tasks],
                "skipped": [_skip_record(skip) for skip in plan.skipped],
            },
            "phases": [_phase_record(outcome) for outcome in self.phases],
        }


def _task_record(task: SearchTask) -> dict[str, object]:
    return {
        "source": task.source,
        "leg_key": task.leg_key,
        "origin": task.origin,
        "destination": task.destination,
        "travel_date": task.travel_date.isoformat(),
    }


def _skip_record(skip: SkipDecision) -> dict[str, object]:
    return {
        "sources": list(skip.sources),
        "leg_key": skip.leg_key,
        "origin": skip.origin,
        "destination": skip.destination,
        "travel_date": skip.travel_date.isoformat(),
        "reason": skip.reason.value,
        "evidence": [
            {
                "source": item.source,
                "origin": item.origin,
                "destination": item.destination,
                "travel_date": item.travel_date.isoformat(),
                "status": item.status.value,
                "observed_at": item.observed_at.isoformat(),
                "expires_at": (
                    item.expires_at.isoformat()
                    if item.expires_at is not None
                    else None
                ),
            }
            for item in skip.evidence
        ],
    }


def _phase_record(outcome: PhaseOutcome) -> dict[str, object]:
    request = outcome.request
    return {
        "action": request.action.value,
        "seat": request.seat,
        "source": request.source,
        "origin": request.origin,
        "destination": request.destination,
        "leg_key": request.leg_key,
        "start": request.start.isoformat(),
        "end": request.end.isoformat(),
        "dates": [day.isoformat() for day in request.dates],
        "direct_only": request.direct_only,
        "ok": outcome.ok,
        "error": outcome.error,
        "parked_home": outcome.parked_home,
        "observed_at": (
            outcome.observed_at.isoformat()
            if outcome.observed_at is not None
            else None
        ),
        "statuses": {
            day.isoformat(): status.value
            for day, status in sorted(outcome.statuses.items())
        },
        "summary": dict(outcome.summary),
    }


def _safe_run(executor: PhaseExecutor, request: PhaseRequest) -> PhaseOutcome:
    try:
        outcome = executor.run(request)
    except Exception as exc:  # noqa: BLE001 - phase failure is data
        return PhaseOutcome(
            request=request,
            ok=False,
            error=f"{type(exc).__name__}: {exc}",
            parked_home=False,
        )
    return outcome


def _run_wave(
    executor: PhaseExecutor,
    requests: Sequence[PhaseRequest],
) -> tuple[PhaseOutcome, ...]:
    wave_runner = getattr(executor, "run_wave", None)
    if callable(wave_runner):
        outcomes = tuple(wave_runner(requests))
        if len(outcomes) != len(requests):
            raise ValueError(
                "wave executor returned a wrong number of outcomes"
            )
        return outcomes
    return tuple(_safe_run(executor, request) for request in requests)


def _calendar_request(leg: LegSpec, source: str, date_range: DateRange) -> PhaseRequest:
    return PhaseRequest(
        action=PhaseAction.CALENDAR_SCAN,
        source=source,
        origin=leg.origin,
        destination=leg.destination,
        start=date_range.start,
        end=date_range.end,
        leg_key=leg.key,
        direct_only=leg.direct_only,
    )


def _search_request(
    leg: LegSpec,
    source: str,
    date_range: DateRange,
    dates: Sequence[date],
) -> PhaseRequest:
    return PhaseRequest(
        action=PhaseAction.SEARCH_DATES,
        source=source,
        origin=leg.origin,
        destination=leg.destination,
        start=date_range.start,
        end=date_range.end,
        dates=tuple(dates),
        leg_key=leg.key,
        direct_only=leg.direct_only,
    )


def _ordered_legs(
    playbook: RoutePlaybook | None,
    legs: Sequence[LegSpec],
) -> tuple[LegSpec, ...]:
    if playbook is None:
        return tuple(legs)
    anchor = playbook.leg(playbook.anchor_leg)
    return (anchor,) + tuple(leg for leg in legs if leg.key != anchor.key)


def orchestrate(
    request: OrchestrationRequest,
    executor: PhaseExecutor,
) -> OrchestrationResult:
    """Execute cheap calendar scans, plan route dates, then search tasks."""
    playbook = request.playbook
    legs = playbook.legs if playbook is not None else request.legs
    if not legs:
        raise ValueError("orchestration needs a playbook or at least one leg")
    precheck = plan_route(
        playbook,
        request.evidence,
        request.date_range,
        now=request.now,
        legs=None if playbook is not None else legs,
    )
    if precheck.blocked_reason is not None:
        return OrchestrationResult(
            request=request,
            plan=precheck,
            phases=(),
            ok=False,
            error=f"route blocked: {precheck.blocked_reason.value}",
        )

    phases: list[PhaseOutcome] = []
    evidence: list[AvailabilityEvidence] = list(request.evidence)
    calendar_sources = set(request.calendar_sources)
    fatal_error: str | None = None
    calendar_requests: list[PhaseRequest] = []
    for leg in _ordered_legs(playbook, legs):
        for source in leg.sources:
            if source not in calendar_sources:
                continue
            calendar_requests.append(
                _calendar_request(leg, source, request.date_range)
            )
    if request.seats:
        calendar_waves = tuple(
            wave.phases
            for wave in schedule_phases(
                calendar_requests, request.seats, request.max_parallel
            )
        )
    else:
        calendar_waves = tuple(
            (phase,) for phase in calendar_requests
        )
    for wave in calendar_waves:
        outcomes = _run_wave(executor, wave)
        phases.extend(outcomes)
        for outcome in outcomes:
            phase_request = outcome.request
            if not outcome.parked_home:
                fatal_error = (
                    f"calendar phase {phase_request.source} "
                    f"{phase_request.origin}->{phase_request.destination} "
                    f"did not park Home: {outcome.error or 'unknown error'}"
                )
                break
            if not outcome.ok:
                # Failed calendar scan is uncertainty, not proof of no service.
                continue
            observed_at = outcome.observed_at or request.now
            for day, status in sorted(outcome.statuses.items()):
                if not request.date_range.contains(day):
                    continue
                evidence.append(
                    AvailabilityEvidence(
                        source=phase_request.source,
                        origin=phase_request.origin,
                        destination=phase_request.destination,
                        travel_date=day,
                        status=status,
                        observed_at=observed_at,
                        expires_at=outcome.expires_at,
                        notes=(
                            f"orchestrated calendar phase "
                            f"({phase_request.leg_key})",
                        ),
                    )
                )
        if fatal_error is not None:
            break

    plan = plan_route(
        playbook,
        evidence,
        request.date_range,
        now=request.now,
        legs=None if playbook is not None else legs,
    )
    if fatal_error is not None:
        return OrchestrationResult(
            request=request,
            plan=plan,
            phases=tuple(phases),
            ok=False,
            error=fatal_error,
        )
    if plan.blocked_reason is not None:
        return OrchestrationResult(
            request=request,
            plan=plan,
            phases=tuple(phases),
            ok=False,
            error=f"route blocked: {plan.blocked_reason.value}",
        )

    search_requests: list[PhaseRequest] = []
    for leg in legs:
        for source in leg.sources:
            dates = [
                task.travel_date
                for task in plan.tasks
                if task.leg_key == leg.key and task.source == source
            ]
            if not dates:
                continue
            search_requests.append(
                _search_request(leg, source, request.date_range, dates)
            )
    if request.seats:
        if request.split_search_dates:
            raw_search_waves = split_and_schedule_search(
                search_requests, request.seats, request.max_parallel
            )
        else:
            raw_search_waves = schedule_phases(
                search_requests, request.seats, request.max_parallel
            )
        search_waves = tuple(
            wave.phases for wave in raw_search_waves
        )
    else:
        search_waves = tuple(
            (phase,) for phase in search_requests
        )
    for wave in search_waves:
        outcomes = _run_wave(executor, wave)
        phases.extend(outcomes)
        for outcome in outcomes:
            phase_request = outcome.request
            if not outcome.parked_home:
                return OrchestrationResult(
                    request=request,
                    plan=plan,
                    phases=tuple(phases),
                    ok=False,
                    error=(
                        f"search phase {phase_request.source} "
                        f"{phase_request.origin}->{phase_request.destination} "
                        f"did not park Home: "
                        f"{outcome.error or 'unknown error'}"
                    ),
                )
            if not outcome.ok:
                return OrchestrationResult(
                    request=request,
                    plan=plan,
                    phases=tuple(phases),
                    ok=False,
                    error=(
                        f"search phase {phase_request.source} "
                        f"{phase_request.origin}->{phase_request.destination} "
                        f"failed: {outcome.error or 'unknown error'}"
                    ),
                )

    return OrchestrationResult(
        request=request,
        plan=plan,
        phases=tuple(phases),
        ok=True,
    )
