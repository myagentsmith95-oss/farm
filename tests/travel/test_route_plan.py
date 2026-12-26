"""Pure route/date planner: playbook propagation, fallback and unions."""

from datetime import date, datetime, timedelta

import pytest

from farm.travel.model import ConnectionRule, DateRange
from farm.travel.route_plan import (
    AvailabilityEvidence,
    AvailabilityStatus,
    DateWindowRule,
    FallbackReason,
    LegSpec,
    PlanBlockReason,
    RoutePlaybook,
    SkipReason,
    plan_route,
)
from tests.travel.helpers import now

JAN_1_10 = DateRange(date(2027, 1, 1), date(2027, 1, 10))


def _evidence(
    *,
    source: str,
    origin: str,
    destination: str,
    day: date,
    status: AvailabilityStatus,
    observed_at: datetime | None = None,
    expires_at: datetime | None = None,
) -> AvailabilityEvidence:
    return AvailabilityEvidence(
        source=source,
        origin=origin,
        destination=destination,
        travel_date=day,
        status=status,
        observed_at=observed_at or now(),
        expires_at=expires_at,
    )


def _two_leg_playbook() -> RoutePlaybook:
    return RoutePlaybook(
        id="mow_ayt_tll",
        legs=(
            LegSpec("first", "MOW", "AYT", ("tutu",)),
            LegSpec("second", "AYT", "TLL", ("pegasus",)),
        ),
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1, days_after=0),),
        max_evidence_age=timedelta(hours=24),
    )


def _all_anchor_evidence(
    date_range: DateRange,
    *,
    available: set[date],
    observed_at: datetime | None = None,
    available_status_when_absent: AvailabilityStatus = AvailabilityStatus.NO_SERVICE,
) -> list[AvailabilityEvidence]:
    items = []
    for day in date_range.all_dates():
        status = (
            AvailabilityStatus.AVAILABLE
            if day in available
            else available_status_when_absent
        )
        items.append(
            _evidence(
                source="pegasus",
                origin="AYT",
                destination="TLL",
                day=day,
                status=status,
                observed_at=observed_at,
            )
        )
    return items


def test_playbook_derives_first_leg_dates_from_anchor_d_and_d_minus_one() -> None:
    evidence = _all_anchor_evidence(JAN_1_10, available={date(2027, 1, 2), date(2027, 1, 6)})
    result = plan_route(_two_leg_playbook(), evidence, JAN_1_10, now=now())

    assert result.blocked_reason is None
    assert result.fallback_used is False
    assert result.fallback_reason is None
    first_dates = {
        task.travel_date for task in result.tasks if task.leg_key == "first"
    }
    second_dates = {
        task.travel_date for task in result.tasks if task.leg_key == "second"
    }
    assert first_dates == {
        date(2027, 1, 1),
        date(2027, 1, 2),
        date(2027, 1, 5),
        date(2027, 1, 6),
    }
    assert second_dates == {date(2027, 1, 2), date(2027, 1, 6)}
    assert {
        (task.leg_key, task.source, task.origin, task.destination)
        for task in result.tasks
    } == {
        ("first", "tutu", "MOW", "AYT"),
        ("second", "pegasus", "AYT", "TLL"),
    }

    first_skips = [skip for skip in result.skipped if skip.leg_key == "first"]
    assert {
        skip.travel_date
        for skip in first_skips
        if skip.reason is SkipReason.OUTSIDE_CONNECTION_WINDOW
    } == {
        date(2027, 1, 3),
        date(2027, 1, 4),
        date(2027, 1, 7),
        date(2027, 1, 8),
        date(2027, 1, 9),
        date(2027, 1, 10),
    }

    second_skips = [skip for skip in result.skipped if skip.leg_key == "second"]
    assert {skip.travel_date for skip in second_skips} == {
        date(2027, 1, 1),
        date(2027, 1, 3),
        date(2027, 1, 4),
        date(2027, 1, 5),
        date(2027, 1, 7),
        date(2027, 1, 8),
        date(2027, 1, 9),
        date(2027, 1, 10),
    }
    assert all(
        skip.reason is SkipReason.NO_ANCHOR_SERVICE for skip in second_skips
    )
    jan1 = next(skip for skip in second_skips if skip.travel_date == date(2027, 1, 1))
    assert len(jan1.evidence) == 1
    assert jan1.evidence[0].source == "pegasus"
    assert jan1.evidence[0].observed_at == now()


def test_playbook_clips_propagated_dates_to_requested_range() -> None:
    evidence = _all_anchor_evidence(JAN_1_10, available={date(2027, 1, 1)})
    result = plan_route(_two_leg_playbook(), evidence, JAN_1_10, now=now())

    first_dates = {
        task.travel_date for task in result.tasks if task.leg_key == "first"
    }
    # D-1 would be Dec 31, outside the requested range.
    assert first_dates == {date(2027, 1, 1)}
    second_dates = {
        task.travel_date for task in result.tasks if task.leg_key == "second"
    }
    assert second_dates == {date(2027, 1, 1)}


def test_unknown_anchor_evidence_falls_back_without_pruning_dates() -> None:
    result = plan_route(_two_leg_playbook(), (), JAN_1_10, now=now())

    assert result.fallback_used is True
    assert result.fallback_reason is FallbackReason.ANCHOR_UNKNOWN
    assert result.blocked_reason is None
    assert {task.travel_date for task in result.tasks if task.leg_key == "first"} == set(
        JAN_1_10.all_dates()
    )
    assert {task.travel_date for task in result.tasks if task.leg_key == "second"} == set(
        JAN_1_10.all_dates()
    )
    assert result.skipped == ()


def test_stale_anchor_evidence_falls_back_and_records_reason() -> None:
    observed = now() - timedelta(hours=25)
    evidence = _all_anchor_evidence(
        JAN_1_10,
        available=set(JAN_1_10.all_dates()),
        observed_at=observed,
    )
    result = plan_route(_two_leg_playbook(), evidence, JAN_1_10, now=now())

    assert result.fallback_used is True
    assert result.fallback_reason is FallbackReason.ANCHOR_STALE
    assert len([task for task in result.tasks if task.leg_key == "first"]) == 10
    assert len([task for task in result.tasks if task.leg_key == "second"]) == 10


def test_evidence_expiry_and_max_age_are_both_enforced() -> None:
    reference = now()
    stale_by_expiry = _evidence(
        source="tutu",
        origin="MOW",
        destination="AYT",
        day=date(2027, 1, 1),
        status=AvailabilityStatus.NO_SERVICE,
        observed_at=reference - timedelta(minutes=5),
        expires_at=reference - timedelta(minutes=1),
    )
    assert stale_by_expiry.is_fresh(reference, timedelta(hours=24)) is False

    too_old_for_max_age = _evidence(
        source="tutu",
        origin="MOW",
        destination="AYT",
        day=date(2027, 1, 1),
        status=AvailabilityStatus.NO_SERVICE,
        observed_at=reference - timedelta(hours=2),
        expires_at=reference + timedelta(hours=1),
    )
    assert too_old_for_max_age.is_fresh(reference, timedelta(hours=1)) is False

    fresh = _evidence(
        source="tutu",
        origin="MOW",
        destination="AYT",
        day=date(2027, 1, 1),
        status=AvailabilityStatus.NO_SERVICE,
        observed_at=reference - timedelta(minutes=5),
        expires_at=reference + timedelta(minutes=5),
    )
    assert fresh.is_fresh(reference, timedelta(hours=1)) is True


def test_anchor_all_no_service_falls_back_and_can_be_blocked() -> None:
    evidence = _all_anchor_evidence(JAN_1_10, available=set())
    result = plan_route(_two_leg_playbook(), evidence, JAN_1_10, now=now())

    assert result.fallback_used is True
    assert result.fallback_reason is FallbackReason.ANCHOR_NO_AVAILABLE_DATES
    assert {task.travel_date for task in result.tasks if task.leg_key == "first"} == set(
        JAN_1_10.all_dates()
    )
    # Explicit no-service evidence on the anchor remains skipped.
    assert all(task.leg_key == "first" for task in result.tasks)
    assert {
        skip.travel_date for skip in result.skipped if skip.leg_key == "second"
    } == set(JAN_1_10.all_dates())

    strict = RoutePlaybook(
        id="strict",
        legs=_two_leg_playbook().legs,
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1),),
        allow_generic_fallback=False,
    )
    blocked = plan_route(strict, (), JAN_1_10, now=now())
    assert blocked.blocked_reason is PlanBlockReason.ANCHOR_UNAVAILABLE
    assert blocked.tasks == ()
    assert blocked.skipped == ()


def test_airport_mismatch_blocks_playbook_and_generic_plan() -> None:
    playbook = RoutePlaybook(
        id="istanbul_mismatch",
        legs=(
            LegSpec("first", "MOW", "IST", ("tutu",)),
            LegSpec("second", "SAW", "TLL", ("pegasus",)),
        ),
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1),),
    )
    result = plan_route(playbook, (), JAN_1_10, now=now())
    assert result.blocked_reason is PlanBlockReason.AIRPORT_MISMATCH
    assert result.tasks == ()
    assert result.skipped == ()

    generic = plan_route(
        None,
        (),
        JAN_1_10,
        now=now(),
        legs=(
            LegSpec("first", "MOW", "IST", ("tutu",)),
            LegSpec("second", "SAW", "TLL", ("pegasus",)),
        ),
    )
    assert generic.blocked_reason is PlanBlockReason.AIRPORT_MISMATCH


def test_generic_plan_unions_sources_and_skips_only_explicit_no_service() -> None:
    legs = (LegSpec("first", "MOW", "AYT", ("tutu", "alt")),)
    evidence = (
        # Tutu says no service, alternate provider is unknown -> search alt.
        _evidence(
            source="tutu",
            origin="MOW",
            destination="AYT",
            day=date(2027, 1, 1),
            status=AvailabilityStatus.NO_SERVICE,
        ),
        _evidence(
            source="alt",
            origin="MOW",
            destination="AYT",
            day=date(2027, 1, 1),
            status=AvailabilityStatus.UNKNOWN,
        ),
        # Both explicitly no service -> safe to skip both.
        _evidence(
            source="tutu",
            origin="MOW",
            destination="AYT",
            day=date(2027, 1, 2),
            status=AvailabilityStatus.NO_SERVICE,
        ),
        _evidence(
            source="alt",
            origin="MOW",
            destination="AYT",
            day=date(2027, 1, 2),
            status=AvailabilityStatus.NO_SERVICE,
        ),
        # Stale no-service is not trusted -> alt remains searchable.
        _evidence(
            source="tutu",
            origin="MOW",
            destination="AYT",
            day=date(2027, 1, 3),
            status=AvailabilityStatus.NO_SERVICE,
            observed_at=now() - timedelta(hours=25),
        ),
    )
    date_range = DateRange(date(2027, 1, 1), date(2027, 1, 3))
    result = plan_route(None, evidence, date_range, now=now(), legs=legs)

    assert result.fallback_used is False
    task_pairs = {(task.source, task.travel_date) for task in result.tasks}
    assert task_pairs == {
        ("alt", date(2027, 1, 1)),
        ("alt", date(2027, 1, 3)),
        ("tutu", date(2027, 1, 3)),
    }
    jan1_skip = next(
        skip for skip in result.skipped if skip.travel_date == date(2027, 1, 1)
    )
    assert jan1_skip.reason is SkipReason.NO_SERVICE
    assert jan1_skip.sources == ("tutu",)
    jan2_skip = next(
        skip for skip in result.skipped if skip.travel_date == date(2027, 1, 2)
    )
    assert jan2_skip.sources == ("tutu", "alt")
    assert len(jan2_skip.evidence) == 2


def test_playbook_anchor_uses_union_of_anchor_sources() -> None:
    playbook = RoutePlaybook(
        id="multi_anchor",
        legs=(
            LegSpec("first", "MOW", "AYT", ("tutu",)),
            LegSpec("second", "AYT", "TLL", ("pegasus", "other")),
        ),
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1),),
    )
    evidence = []
    for day in JAN_1_10.all_dates():
        pegasus_available = day == date(2027, 1, 2)
        other_available = day == date(2027, 1, 6)
        evidence.append(
            _evidence(
                source="pegasus",
                origin="AYT",
                destination="TLL",
                day=day,
                status=(
                    AvailabilityStatus.AVAILABLE
                    if pegasus_available
                    else AvailabilityStatus.NO_SERVICE
                ),
            )
        )
        evidence.append(
            _evidence(
                source="other",
                origin="AYT",
                destination="TLL",
                day=day,
                status=(
                    AvailabilityStatus.AVAILABLE
                    if other_available
                    else AvailabilityStatus.NO_SERVICE
                ),
            )
        )
    result = plan_route(playbook, evidence, JAN_1_10, now=now())

    assert result.fallback_used is False
    anchor_tasks = {
        (task.source, task.travel_date)
        for task in result.tasks
        if task.leg_key == "second"
    }
    assert anchor_tasks == {
        ("pegasus", date(2027, 1, 2)),
        ("other", date(2027, 1, 6)),
    }
    first_dates = {
        task.travel_date for task in result.tasks if task.leg_key == "first"
    }
    assert first_dates == {
        date(2027, 1, 1),
        date(2027, 1, 2),
        date(2027, 1, 5),
        date(2027, 1, 6),
    }


def test_route_playbook_requires_rules_for_all_non_anchor_legs() -> None:
    with pytest.raises(ValueError, match="missing date rules"):
        RoutePlaybook(
            id="broken",
            legs=(
                LegSpec("first", "MOW", "AYT", ("tutu",)),
                LegSpec("second", "AYT", "TLL", ("pegasus",)),
            ),
            anchor_leg="second",
        )


def test_planner_requires_aware_now_and_generic_legs() -> None:
    naive = datetime(2027, 1, 1, 12, 0)
    with pytest.raises(ValueError, match="timezone-aware"):
        plan_route(_two_leg_playbook(), (), JAN_1_10, now=naive)
    with pytest.raises(ValueError, match="generic planning needs legs"):
        plan_route(None, (), JAN_1_10, now=now())


def test_playbook_connection_rule_can_allow_airport_change() -> None:
    playbook = RoutePlaybook(
        id="allow_change",
        legs=(
            LegSpec("first", "MOW", "IST", ("tutu",)),
            LegSpec("second", "SAW", "TLL", ("pegasus",)),
        ),
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1),),
        connection_rule=ConnectionRule(allow_airport_change=True),
    )
    result = plan_route(playbook, (), JAN_1_10, now=now())
    assert result.blocked_reason is None
    assert result.fallback_reason is FallbackReason.ANCHOR_UNKNOWN
