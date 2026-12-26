"""Generic route-calendar orchestration with a fake phase executor."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from farm.travel.model import DateRange
from farm.travel.orchestration import (
    OrchestrationRequest,
    PhaseAction,
    PhaseOutcome,
    PhaseRequest,
    orchestrate,
)
from farm.travel.route_plan import (
    AvailabilityStatus,
    DateWindowRule,
    FallbackReason,
    LegSpec,
    PlanBlockReason,
    RoutePlaybook,
    SkipReason,
)
from tests.travel.helpers import now


class FakeExecutor:
    def __init__(self, outcomes=None) -> None:
        self.calls: list[PhaseRequest] = []
        self.outcomes = outcomes or {}

    def run(self, request: PhaseRequest) -> PhaseOutcome:
        self.calls.append(request)
        key = (request.action, request.source, request.leg_key)
        handler = self.outcomes.get(key)
        if handler is None:
            return PhaseOutcome(request=request, ok=True)
        if callable(handler):
            return handler(request)
        return PhaseOutcome(request=request, ok=True, summary=dict(handler))


def _playbook() -> RoutePlaybook:
    return RoutePlaybook(
        id="mow_ayt_tll",
        legs=(
            LegSpec("first", "MOW", "AYT", ("tutu",)),
            LegSpec("second", "AYT", "TLL", ("pegasus",)),
        ),
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1),),
        max_evidence_age=timedelta(hours=24),
    )


def _anchor_calendar(request: PhaseRequest) -> PhaseOutcome:
    observed = now() - timedelta(minutes=2)
    return PhaseOutcome(
        request=request,
        ok=True,
        observed_at=observed,
        statuses={
            date(2027, 1, 1): AvailabilityStatus.NO_SERVICE,
            date(2027, 1, 2): AvailabilityStatus.AVAILABLE,
            date(2027, 1, 3): AvailabilityStatus.NO_SERVICE,
            date(2027, 1, 4): AvailabilityStatus.NO_SERVICE,
            date(2027, 1, 5): AvailabilityStatus.NO_SERVICE,
            date(2027, 1, 6): AvailabilityStatus.AVAILABLE,
        },
        summary={"calendar_days": {"flight": 2}},
    )


def _tutu_calendar(request: PhaseRequest) -> PhaseOutcome:
    observed = now() - timedelta(minutes=1)
    return PhaseOutcome(
        request=request,
        ok=True,
        observed_at=observed,
        statuses={
            day: AvailabilityStatus.AVAILABLE
            for day in DateRange(date(2027, 1, 1), date(2027, 1, 6)).all_dates()
        },
        summary={"counts": {"observed": 6}},
    )


def test_orchestrator_scans_anchor_first_then_searches_planned_dates():
    date_range = DateRange(date(2027, 1, 1), date(2027, 1, 6))
    executor = FakeExecutor(
        {
            (PhaseAction.CALENDAR_SCAN, "pegasus", "second"): _anchor_calendar,
            (PhaseAction.CALENDAR_SCAN, "tutu", "first"): _tutu_calendar,
            (PhaseAction.SEARCH_DATES, "tutu", "first"): {
                "quote_calls": 4
            },
            (PhaseAction.SEARCH_DATES, "pegasus", "second"): {
                "quote_calls": 2
            },
        }
    )
    request = OrchestrationRequest(
        date_range=date_range,
        now=now(),
        playbook=_playbook(),
        calendar_sources=("pegasus", "tutu"),
    )
    result = orchestrate(request, executor)

    assert result.ok is True
    assert result.error is None
    assert result.plan.fallback_used is False
    assert result.plan.blocked_reason is None
    assert [
        (call.action, call.source, call.leg_key, call.dates)
        for call in executor.calls
    ] == [
        (
            PhaseAction.CALENDAR_SCAN,
            "pegasus",
            "second",
            (),
        ),
        (
            PhaseAction.CALENDAR_SCAN,
            "tutu",
            "first",
            (),
        ),
        (
            PhaseAction.SEARCH_DATES,
            "tutu",
            "first",
            (
                date(2027, 1, 1),
                date(2027, 1, 2),
                date(2027, 1, 5),
                date(2027, 1, 6),
            ),
        ),
        (
            PhaseAction.SEARCH_DATES,
            "pegasus",
            "second",
            (date(2027, 1, 2), date(2027, 1, 6)),
        ),
    ]
    first_skips = [skip for skip in result.plan.skipped if skip.leg_key == "first"]
    assert {
        skip.travel_date
        for skip in first_skips
        if skip.reason is SkipReason.OUTSIDE_CONNECTION_WINDOW
    } == {date(2027, 1, 3), date(2027, 1, 4)}
    manifest = result.to_manifest()
    assert manifest["orchestration"] == "route_calendar_v1"
    assert manifest["ok"] is True
    assert manifest["playbook_id"] == "mow_ayt_tll"
    assert len(manifest["phases"]) == 4  # type: ignore[arg-type]
    assert manifest["plan"]["fallback_used"] is False  # type: ignore[index]
    anchor_skip = next(
        item
        for item in manifest["plan"]["skipped"]  # type: ignore[index]
        if item["leg_key"] == "second" and item["travel_date"] == "2027-01-01"
    )
    assert anchor_skip["reason"] == "no_anchor_service"
    assert anchor_skip["evidence"][0]["observed_at"] == (
        now() - timedelta(minutes=2)
    ).isoformat()


def test_failed_anchor_calendar_falls_back_and_searches_all_dates():
    date_range = DateRange(date(2027, 1, 1), date(2027, 1, 4))
    executor = FakeExecutor(
        {
            (PhaseAction.CALENDAR_SCAN, "pegasus", "second"): lambda request: (
                PhaseOutcome(
                    request=request,
                    ok=False,
                    error="calendar month unavailable",
                )
            ),
        }
    )
    request = OrchestrationRequest(
        date_range=date_range,
        now=now(),
        playbook=_playbook(),
        calendar_sources=("pegasus",),
    )
    result = orchestrate(request, executor)

    assert result.ok is True
    assert result.plan.fallback_used is True
    assert result.plan.fallback_reason is FallbackReason.ANCHOR_UNKNOWN
    search_calls = [
        call
        for call in executor.calls
        if call.action is PhaseAction.SEARCH_DATES
    ]
    assert [(call.source, call.dates) for call in search_calls] == [
        ("tutu", date_range.all_dates()),
        ("pegasus", date_range.all_dates()),
    ]
    assert result.phases[0].ok is False
    assert result.phases[0].error == "calendar month unavailable"


def test_calendar_not_parked_home_aborts_before_planning_or_search():
    date_range = DateRange(date(2027, 1, 1), date(2027, 1, 2))
    executor = FakeExecutor(
        {
            (PhaseAction.CALENDAR_SCAN, "pegasus", "second"): lambda request: (
                PhaseOutcome(
                    request=request,
                    ok=True,
                    parked_home=False,
                    error="park home failed",
                )
            ),
        }
    )
    request = OrchestrationRequest(
        date_range=date_range,
        now=now(),
        playbook=_playbook(),
        calendar_sources=("pegasus", "tutu"),
    )
    result = orchestrate(request, executor)

    assert result.ok is False
    assert "did not park Home" in (result.error or "")
    assert len(executor.calls) == 1
    assert executor.calls[0].action is PhaseAction.CALENDAR_SCAN


def test_search_phase_failure_stops_remaining_groups():
    date_range = DateRange(date(2027, 1, 1), date(2027, 1, 2))
    executor = FakeExecutor(
        {
            (PhaseAction.CALENDAR_SCAN, "pegasus", "second"): lambda request: (
                PhaseOutcome(
                    request=request,
                    ok=True,
                    observed_at=now(),
                    statuses={
                        date(2027, 1, 1): AvailabilityStatus.AVAILABLE,
                        date(2027, 1, 2): AvailabilityStatus.NO_SERVICE,
                    },
                )
            ),
            (PhaseAction.SEARCH_DATES, "tutu", "first"): lambda request: (
                PhaseOutcome(
                    request=request,
                    ok=False,
                    error="tutu search failed",
                )
            ),
        }
    )
    request = OrchestrationRequest(
        date_range=date_range,
        now=now(),
        playbook=_playbook(),
        calendar_sources=("pegasus",),
    )
    result = orchestrate(request, executor)

    assert result.ok is False
    assert "search phase tutu MOW->AYT failed" in (result.error or "")
    assert [(call.action, call.source) for call in executor.calls] == [
        (PhaseAction.CALENDAR_SCAN, "pegasus"),
        (PhaseAction.SEARCH_DATES, "tutu"),
    ]
    assert result.phases[-1].ok is False


def test_airport_mismatch_is_blocked_before_any_phase_runs():
    playbook = RoutePlaybook(
        id="mismatch",
        legs=(
            LegSpec("first", "MOW", "IST", ("tutu",)),
            LegSpec("second", "SAW", "TLL", ("pegasus",)),
        ),
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1),),
    )
    executor = FakeExecutor()
    result = orchestrate(
        OrchestrationRequest(
            date_range=DateRange(date(2027, 1, 1), date(2027, 1, 2)),
            now=now(),
            playbook=playbook,
            calendar_sources=("pegasus", "tutu"),
        ),
        executor,
    )

    assert result.ok is False
    assert result.plan.blocked_reason is PlanBlockReason.AIRPORT_MISMATCH
    assert "airport_mismatch" in (result.error or "")
    assert executor.calls == []
    assert result.phases == ()


def test_generic_mode_works_with_arbitrary_sources_and_no_calendar_scan():
    date_range = DateRange(date(2027, 1, 1), date(2027, 1, 2))
    executor = FakeExecutor()
    request = OrchestrationRequest(
        date_range=date_range,
        now=now(),
        legs=(
            LegSpec("first", "MOW", "AYT", ("tutu", "alt")),
            LegSpec("second", "AYT", "TLL", ("pegasus",)),
        ),
        calendar_sources=(),
    )
    result = orchestrate(request, executor)

    assert result.ok is True
    assert result.plan.playbook_id is None
    assert all(
        call.action is PhaseAction.SEARCH_DATES
        for call in executor.calls
    )
    assert [
        (call.source, call.leg_key, call.dates)
        for call in executor.calls
    ] == [
        ("tutu", "first", date_range.all_dates()),
        ("alt", "first", date_range.all_dates()),
        ("pegasus", "second", date_range.all_dates()),
    ]


def test_orchestration_request_validates_inputs():
    with pytest.raises(ValueError, match="timezone-aware"):
        OrchestrationRequest(
            date_range=DateRange(date(2027, 1, 1), date(2027, 1, 2)),
            now=datetime(2027, 1, 1, 12, 0),
        )
    with pytest.raises(ValueError, match="playbook or at least one leg"):
        orchestrate(
            OrchestrationRequest(
                date_range=DateRange(date(2027, 1, 1), date(2027, 1, 2)),
                now=now(),
            ),
            FakeExecutor(),
        )
