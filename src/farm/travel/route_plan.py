"""Pure route/date planning for cheap-first source searches.

The planner turns cheap calendar/availability evidence into an explicit list of
expensive per-source searches. It is deliberately free of phone, OCR, app and
storage imports; callers supply AvailabilityEvidence and execute SearchTasks.

Two modes:

* RoutePlaybook: validated corridor rules (anchor leg + date-window propagation).
  Unknown, stale or all-no-service anchor evidence falls back to a generic
  unpruned plan instead of silently dropping dates.
* Generic mode (playbook=None, legs=...): union availability across sources on
  each leg; skip only dates where every configured source explicitly reports
  no service.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum

from farm.travel.model import ConnectionRule, DateRange


class AvailabilityStatus(StrEnum):
    AVAILABLE = "available"
    NO_SERVICE = "no_service"
    UNKNOWN = "unknown"


class SkipReason(StrEnum):
    NO_SERVICE = "no_service"
    NO_ANCHOR_SERVICE = "no_anchor_service"
    OUTSIDE_CONNECTION_WINDOW = "outside_connection_window"


class FallbackReason(StrEnum):
    ANCHOR_UNKNOWN = "anchor_unknown"
    ANCHOR_STALE = "anchor_stale"
    ANCHOR_NO_AVAILABLE_DATES = "anchor_no_available_dates"


class PlanBlockReason(StrEnum):
    AIRPORT_MISMATCH = "airport_mismatch"
    ANCHOR_UNAVAILABLE = "anchor_unavailable"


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


@dataclass(frozen=True)
class AvailabilityEvidence:
    """One source's date-level flight/availability observation."""

    source: str
    origin: str
    destination: str
    travel_date: date
    status: AvailabilityStatus
    observed_at: datetime
    expires_at: datetime | None = None
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", _normalize_source(self.source))
        object.__setattr__(self, "origin", _normalize_code(self.origin, "origin"))
        object.__setattr__(
            self, "destination", _normalize_code(self.destination, "destination")
        )
        if not isinstance(self.travel_date, date):
            raise ValueError("travel_date must be a date")
        if not isinstance(self.status, AvailabilityStatus):
            raise ValueError("status must be AvailabilityStatus")
        _require_aware(self.observed_at, "observed_at")
        if self.expires_at is not None:
            _require_aware(self.expires_at, "expires_at")
            if self.expires_at < self.observed_at:
                raise ValueError("expires_at must not be before observed_at")
        object.__setattr__(self, "notes", tuple(str(note) for note in self.notes))

    def is_fresh(self, now: datetime, max_age: timedelta) -> bool:
        _require_aware(now, "now")
        if now >= self.observed_at + max_age:
            return False
        if self.expires_at is not None and now >= self.expires_at:
            return False
        return True


@dataclass(frozen=True)
class LegSpec:
    """One directed leg and the sources allowed to search it."""

    key: str
    origin: str
    destination: str
    sources: tuple[str, ...]
    direct_only: bool = True

    def __post_init__(self) -> None:
        key = self.key.strip()
        if not key:
            raise ValueError("leg key must not be empty")
        sources = tuple(dict.fromkeys(_normalize_source(source) for source in self.sources))
        if not sources:
            raise ValueError("leg must have at least one source")
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "origin", _normalize_code(self.origin, "origin"))
        object.__setattr__(
            self, "destination", _normalize_code(self.destination, "destination")
        )
        object.__setattr__(self, "sources", sources)


@dataclass(frozen=True)
class DateWindowRule:
    """Derive target dates from anchor dates using inclusive day offsets.

    ``to_leg_date = from_leg_date + offset`` for offset in
    ``range(-days_before, days_after + 1)``.
    """

    from_leg: str
    to_leg: str
    days_before: int = 1
    days_after: int = 0

    def __post_init__(self) -> None:
        from_leg = self.from_leg.strip()
        to_leg = self.to_leg.strip()
        if not from_leg or not to_leg:
            raise ValueError("date rule leg keys must not be empty")
        if from_leg == to_leg:
            raise ValueError("date rule must connect two different legs")
        if isinstance(self.days_before, bool) or self.days_before < 0:
            raise ValueError("days_before must be a non-negative integer")
        if isinstance(self.days_after, bool) or self.days_after < 0:
            raise ValueError("days_after must be a non-negative integer")
        object.__setattr__(self, "from_leg", from_leg)
        object.__setattr__(self, "to_leg", to_leg)

    @property
    def offsets(self) -> range:
        return range(-self.days_before, self.days_after + 1)


@dataclass(frozen=True)
class RoutePlaybook:
    """Declarative known-corridor search plan."""

    id: str
    legs: tuple[LegSpec, ...]
    anchor_leg: str
    date_rules: tuple[DateWindowRule, ...] = ()
    connection_rule: ConnectionRule = field(
        default_factory=lambda: ConnectionRule(allow_airport_change=False)
    )
    max_evidence_age: timedelta = timedelta(hours=24)
    allow_generic_fallback: bool = True

    def __post_init__(self) -> None:
        playbook_id = self.id.strip()
        if not playbook_id:
            raise ValueError("playbook id must not be empty")
        legs = tuple(self.legs)
        if not legs:
            raise ValueError("playbook needs at least one leg")
        keys = [leg.key for leg in legs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate leg keys in playbook")
        anchor = self.anchor_leg.strip()
        if anchor not in keys:
            raise ValueError(f"anchor leg is not defined: {anchor!r}")
        rules = tuple(self.date_rules)
        targets: set[str] = set()
        for rule in rules:
            if rule.from_leg != anchor:
                raise ValueError(
                    "date rules must propagate directly from the anchor leg"
                )
            if rule.to_leg not in keys:
                raise ValueError(f"date rule target is not defined: {rule.to_leg!r}")
            if rule.to_leg in targets:
                raise ValueError(f"duplicate date rule target: {rule.to_leg!r}")
            targets.add(rule.to_leg)
        expected_targets = set(keys) - {anchor}
        missing = sorted(expected_targets - targets)
        if missing:
            raise ValueError(f"legs missing date rules: {missing}")
        if not isinstance(self.connection_rule, ConnectionRule):
            raise ValueError("connection_rule must be ConnectionRule")
        if self.max_evidence_age <= timedelta(0):
            raise ValueError("max_evidence_age must be positive")
        object.__setattr__(self, "id", playbook_id)
        object.__setattr__(self, "legs", legs)
        object.__setattr__(self, "anchor_leg", anchor)
        object.__setattr__(self, "date_rules", rules)

    def leg(self, key: str) -> LegSpec:
        for leg in self.legs:
            if leg.key == key:
                return leg
        raise KeyError(key)

    @property
    def rule_by_target(self) -> dict[str, DateWindowRule]:
        return {rule.to_leg: rule for rule in self.date_rules}


@dataclass(frozen=True)
class SearchTask:
    source: str
    origin: str
    destination: str
    travel_date: date
    leg_key: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", _normalize_source(self.source))
        object.__setattr__(self, "origin", _normalize_code(self.origin, "origin"))
        object.__setattr__(
            self, "destination", _normalize_code(self.destination, "destination")
        )
        if not isinstance(self.travel_date, date):
            raise ValueError("travel_date must be a date")
        leg_key = self.leg_key.strip()
        if not leg_key:
            raise ValueError("leg_key must not be empty")
        object.__setattr__(self, "leg_key", leg_key)


@dataclass(frozen=True)
class SkipDecision:
    sources: tuple[str, ...]
    origin: str
    destination: str
    travel_date: date
    leg_key: str
    reason: SkipReason
    evidence: tuple[AvailabilityEvidence, ...] = ()

    def __post_init__(self) -> None:
        sources = tuple(
            dict.fromkeys(_normalize_source(source) for source in self.sources)
        )
        if not sources:
            raise ValueError("skip decision needs at least one source")
        object.__setattr__(self, "sources", sources)
        object.__setattr__(self, "origin", _normalize_code(self.origin, "origin"))
        object.__setattr__(
            self, "destination", _normalize_code(self.destination, "destination")
        )
        if not isinstance(self.travel_date, date):
            raise ValueError("travel_date must be a date")
        leg_key = self.leg_key.strip()
        if not leg_key:
            raise ValueError("leg_key must not be empty")
        object.__setattr__(self, "leg_key", leg_key)
        if not isinstance(self.reason, SkipReason):
            raise ValueError("reason must be SkipReason")
        object.__setattr__(self, "evidence", tuple(self.evidence))


@dataclass(frozen=True)
class PlanResult:
    playbook_id: str | None
    tasks: tuple[SearchTask, ...]
    skipped: tuple[SkipDecision, ...]
    fallback_used: bool = False
    fallback_reason: FallbackReason | None = None
    blocked_reason: PlanBlockReason | None = None


@dataclass(frozen=True)
class _SourceAssessment:
    status: AvailabilityStatus
    evidence: tuple[AvailabilityEvidence, ...]
    stale: bool


def _evidence_index(
    evidence: Iterable[AvailabilityEvidence],
) -> dict[tuple[str, str, str, date], tuple[AvailabilityEvidence, ...]]:
    grouped: dict[tuple[str, str, str, date], list[AvailabilityEvidence]] = {}
    for item in evidence:
        key = (item.source, item.origin, item.destination, item.travel_date)
        grouped.setdefault(key, []).append(item)
    return {key: tuple(value) for key, value in grouped.items()}


def _assess_source(
    *,
    source: str,
    leg: LegSpec,
    day: date,
    index: dict[tuple[str, str, str, date], tuple[AvailabilityEvidence, ...]],
    now: datetime,
    max_age: timedelta,
) -> _SourceAssessment:
    records = index.get((source, leg.origin, leg.destination, day), ())
    fresh = tuple(item for item in records if item.is_fresh(now, max_age))
    stale = len(fresh) < len(records)
    if not fresh:
        return _SourceAssessment(
            status=AvailabilityStatus.UNKNOWN,
            evidence=(),
            stale=stale,
        )
    if any(item.status is AvailabilityStatus.AVAILABLE for item in fresh):
        return _SourceAssessment(
            status=AvailabilityStatus.AVAILABLE,
            evidence=fresh,
            stale=False,
        )
    if any(item.status is AvailabilityStatus.UNKNOWN for item in fresh):
        return _SourceAssessment(
            status=AvailabilityStatus.UNKNOWN,
            evidence=fresh,
            stale=False,
        )
    return _SourceAssessment(
        status=AvailabilityStatus.NO_SERVICE,
        evidence=fresh,
        stale=False,
    )


def _assess_leg_day(
    leg: LegSpec,
    day: date,
    index: dict[tuple[str, str, str, date], tuple[AvailabilityEvidence, ...]],
    now: datetime,
    max_age: timedelta,
) -> dict[str, _SourceAssessment]:
    return {
        source: _assess_source(
            source=source,
            leg=leg,
            day=day,
            index=index,
            now=now,
            max_age=max_age,
        )
        for source in leg.sources
    }


def _check_continuity(
    legs: Sequence[LegSpec],
    rule: ConnectionRule,
) -> PlanBlockReason | None:
    for first, second in zip(legs, legs[1:]):
        if first.destination != second.origin and not rule.allow_airport_change:
            return PlanBlockReason.AIRPORT_MISMATCH
    return None


def _sorted_tasks(
    tasks: Iterable[SearchTask], legs: Sequence[LegSpec]
) -> tuple[SearchTask, ...]:
    leg_order = {leg.key: index for index, leg in enumerate(legs)}
    return tuple(
        sorted(
            tasks,
            key=lambda task: (
                leg_order.get(task.leg_key, len(leg_order)),
                task.travel_date,
                task.source,
            ),
        )
    )


def _sorted_skips(
    skips: Iterable[SkipDecision], legs: Sequence[LegSpec]
) -> tuple[SkipDecision, ...]:
    leg_order = {leg.key: index for index, leg in enumerate(legs)}
    return tuple(
        sorted(
            skips,
            key=lambda skip: (
                leg_order.get(skip.leg_key, len(leg_order)),
                skip.travel_date,
                skip.sources,
                skip.reason.value,
            ),
        )
    )


def _generic_plan(
    *,
    playbook_id: str | None,
    legs: Sequence[LegSpec],
    evidence: Iterable[AvailabilityEvidence],
    leg_dates: dict[str, Sequence[date]],
    now: datetime,
    max_age: timedelta,
    fallback_used: bool,
    fallback_reason: FallbackReason | None,
) -> PlanResult:
    index = _evidence_index(evidence)
    tasks: list[SearchTask] = []
    skips: list[SkipDecision] = []
    for leg in legs:
        for day in leg_dates.get(leg.key, ()):
            assessments = _assess_leg_day(leg, day, index, now, max_age)
            skip_sources: list[str] = []
            skip_evidence: list[AvailabilityEvidence] = []
            for source in leg.sources:
                assessment = assessments[source]
                if assessment.status is AvailabilityStatus.NO_SERVICE:
                    skip_sources.append(source)
                    skip_evidence.extend(assessment.evidence)
                else:
                    tasks.append(
                        SearchTask(
                            source=source,
                            origin=leg.origin,
                            destination=leg.destination,
                            travel_date=day,
                            leg_key=leg.key,
                        )
                    )
            if skip_sources:
                skips.append(
                    SkipDecision(
                        sources=tuple(skip_sources),
                        origin=leg.origin,
                        destination=leg.destination,
                        travel_date=day,
                        leg_key=leg.key,
                        reason=SkipReason.NO_SERVICE,
                        evidence=tuple(skip_evidence),
                    )
                )
    return PlanResult(
        playbook_id=playbook_id,
        tasks=_sorted_tasks(tasks, legs),
        skipped=_sorted_skips(skips, legs),
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        blocked_reason=None,
    )


def _playbook_plan(
    playbook: RoutePlaybook,
    evidence: Iterable[AvailabilityEvidence],
    date_range: DateRange,
    *,
    now: datetime,
) -> PlanResult:
    block = _check_continuity(playbook.legs, playbook.connection_rule)
    if block is not None:
        return PlanResult(
            playbook_id=playbook.id,
            tasks=(),
            skipped=(),
            blocked_reason=block,
        )
    evidence_tuple = tuple(evidence)
    index = _evidence_index(evidence_tuple)
    anchor = playbook.leg(playbook.anchor_leg)
    rules = playbook.rule_by_target
    all_dates = date_range.all_dates()
    all_date_set = set(all_dates)

    anchor_assessments: dict[date, dict[str, _SourceAssessment]] = {}
    anchor_available: set[date] = set()
    any_stale = False
    any_unknown = False
    for day in all_dates:
        assessments = _assess_leg_day(
            anchor, day, index, now, playbook.max_evidence_age
        )
        anchor_assessments[day] = assessments
        for assessment in assessments.values():
            if assessment.status is AvailabilityStatus.UNKNOWN:
                any_unknown = True
                if assessment.stale:
                    any_stale = True
        if any(
            assessment.status is AvailabilityStatus.AVAILABLE
            for assessment in assessments.values()
        ):
            anchor_available.add(day)

    fallback_reason: FallbackReason | None = None
    if any_stale:
        fallback_reason = FallbackReason.ANCHOR_STALE
    elif any_unknown:
        fallback_reason = FallbackReason.ANCHOR_UNKNOWN
    elif not anchor_available:
        fallback_reason = FallbackReason.ANCHOR_NO_AVAILABLE_DATES

    if fallback_reason is not None:
        if not playbook.allow_generic_fallback:
            return PlanResult(
                playbook_id=playbook.id,
                tasks=(),
                skipped=(),
                fallback_used=False,
                blocked_reason=PlanBlockReason.ANCHOR_UNAVAILABLE,
            )
        return _generic_plan(
            playbook_id=playbook.id,
            legs=playbook.legs,
            evidence=evidence_tuple,
            leg_dates={leg.key: all_dates for leg in playbook.legs},
            now=now,
            max_age=playbook.max_evidence_age,
            fallback_used=True,
            fallback_reason=fallback_reason,
        )

    tasks: list[SearchTask] = []
    skips: list[SkipDecision] = []
    for day in all_dates:
        assessments = anchor_assessments[day]
        skip_sources: list[str] = []
        skip_evidence: list[AvailabilityEvidence] = []
        for source in anchor.sources:
            assessment = assessments[source]
            if assessment.status is AvailabilityStatus.AVAILABLE:
                tasks.append(
                    SearchTask(
                        source=source,
                        origin=anchor.origin,
                        destination=anchor.destination,
                        travel_date=day,
                        leg_key=anchor.key,
                    )
                )
            else:
                skip_sources.append(source)
                skip_evidence.extend(assessment.evidence)
        if skip_sources:
            skips.append(
                SkipDecision(
                    sources=tuple(skip_sources),
                    origin=anchor.origin,
                    destination=anchor.destination,
                    travel_date=day,
                    leg_key=anchor.key,
                    reason=SkipReason.NO_ANCHOR_SERVICE,
                    evidence=tuple(skip_evidence),
                )
            )

    for leg in playbook.legs:
        if leg.key == anchor.key:
            continue
        rule = rules[leg.key]
        candidates: set[date] = set()
        for anchor_day in anchor_available:
            for offset in rule.offsets:
                day = anchor_day + timedelta(days=offset)
                if day in all_date_set:
                    candidates.add(day)
        for missing in sorted(all_date_set - candidates):
            skips.append(
                SkipDecision(
                    sources=leg.sources,
                    origin=leg.origin,
                    destination=leg.destination,
                    travel_date=missing,
                    leg_key=leg.key,
                    reason=SkipReason.OUTSIDE_CONNECTION_WINDOW,
                )
            )
        for day in sorted(candidates):
            assessments = _assess_leg_day(
                leg, day, index, now, playbook.max_evidence_age
            )
            skip_sources = []
            skip_evidence = []
            for source in leg.sources:
                assessment = assessments[source]
                if assessment.status is AvailabilityStatus.NO_SERVICE:
                    skip_sources.append(source)
                    skip_evidence.extend(assessment.evidence)
                else:
                    tasks.append(
                        SearchTask(
                            source=source,
                            origin=leg.origin,
                            destination=leg.destination,
                            travel_date=day,
                            leg_key=leg.key,
                        )
                    )
            if skip_sources:
                skips.append(
                    SkipDecision(
                        sources=tuple(skip_sources),
                        origin=leg.origin,
                        destination=leg.destination,
                        travel_date=day,
                        leg_key=leg.key,
                        reason=SkipReason.NO_SERVICE,
                        evidence=tuple(skip_evidence),
                    )
                )
    return PlanResult(
        playbook_id=playbook.id,
        tasks=_sorted_tasks(tasks, playbook.legs),
        skipped=_sorted_skips(skips, playbook.legs),
        fallback_used=False,
        fallback_reason=None,
        blocked_reason=None,
    )


def plan_route(
    playbook: RoutePlaybook | None,
    evidence: Iterable[AvailabilityEvidence],
    date_range: DateRange,
    *,
    now: datetime,
    legs: Sequence[LegSpec] | None = None,
) -> PlanResult:
    """Plan expensive per-source searches from cheap availability evidence.

    When ``playbook`` is given, its anchor dates propagate to other legs only
    if anchor evidence for the full needed range is fresh and conclusive, at
    least one anchor date is available, and airport continuity holds.
    Otherwise a conservative unpruned fallback plan is returned (or the route
    is blocked when generic fallback is disabled).

    When ``playbook`` is None, ``legs`` describe a generic linear route and
    every leg is planned over ``date_range``; dates are skipped only when every
    source on that leg explicitly reports no service.
    """
    _require_aware(now, "now")
    if playbook is not None:
        return _playbook_plan(playbook, evidence, date_range, now=now)
    if legs is None:
        raise ValueError("generic planning needs legs")
    legs_tuple = tuple(legs)
    if not legs_tuple:
        raise ValueError("at least one leg is required")
    rule = ConnectionRule(allow_airport_change=False)
    block = _check_continuity(legs_tuple, rule)
    if block is not None:
        return PlanResult(
            playbook_id=None,
            tasks=(),
            skipped=(),
            blocked_reason=block,
        )
    return _generic_plan(
        playbook_id=None,
        legs=legs_tuple,
        evidence=evidence,
        leg_dates={leg.key: date_range.all_dates() for leg in legs_tuple},
        now=now,
        max_age=timedelta(hours=24),
        fallback_used=False,
        fallback_reason=None,
    )
