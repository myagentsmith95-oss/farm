"""Seat-aware phase scheduling and multi-seat orchestration."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from farm.travel.model import DateRange
from farm.travel.orchestration import (
    OrchestrationRequest,
    PhaseAction,
    PhaseOutcome,
    PhaseRequest,
    PhaseWave,
    orchestrate,
    schedule_phases,
    split_and_schedule_search,
    split_search_phase,
)
from farm.travel.route_plan import (
    AvailabilityStatus,
    DateWindowRule,
    LegSpec,
    RoutePlaybook,
)
from tests.travel.helpers import now


def _search_request(dates: tuple[date, ...], *, source: str = "tutu") -> PhaseRequest:
    return PhaseRequest(
        action=PhaseAction.SEARCH_DATES,
        source=source,
        origin="MOW",
        destination="AYT",
        start=min(dates),
        end=max(dates),
        dates=dates,
        leg_key="first",
    )


def _date_range(start: date, count: int) -> tuple[date, ...]:
    return tuple(start + timedelta(days=offset) for offset in range(count))


def test_split_search_phase_splits_dates_balanced_without_duplicates():
    dates = _date_range(date(2027, 1, 1), 7)
    request = _search_request(dates)
    chunks = split_search_phase(
        request, ("seat1", "seat2", "seat3"), max_chunks=3
    )
    assert [chunk.seat for chunk in chunks] == ["seat1", "seat2", "seat3"]
    assert [chunk.dates for chunk in chunks] == [
        dates[:3],
        dates[3:5],
        dates[5:],
    ]
    assert [day for chunk in chunks for day in chunk.dates] == list(dates)

    two = split_search_phase(request, ("seat1", "seat2"), max_chunks=2)
    assert [len(chunk.dates) for chunk in two] == [4, 3]
    one = split_search_phase(request, ("seat1",), max_chunks=2)
    assert len(one) == 1
    assert one[0].dates == dates


def test_split_search_phase_requires_search_dates_and_seats():
    request = _search_request(_date_range(date(2027, 1, 1), 2))
    with pytest.raises(ValueError, match="search_dates"):
        split_search_phase(
            PhaseRequest(
                action=PhaseAction.CALENDAR_SCAN,
                source="tutu",
                origin="MOW",
                destination="AYT",
                start=date(2027, 1, 1),
                end=date(2027, 1, 2),
            ),
            ("seat1",),
        )
    with pytest.raises(ValueError, match="at least one seat"):
        split_search_phase(request, ())
    with pytest.raises(ValueError, match="positive integer"):
        split_search_phase(request, ("seat1",), max_chunks=0)


def test_schedule_phases_limits_parallelism_and_one_phase_per_seat():
    dates = _date_range(date(2027, 1, 1), 4)
    base = _search_request(dates)
    phases = [
        replace(
            base,
            dates=(dates[index],),
            seat="seat1" if index % 2 == 0 else "seat2",
        )
        for index in range(4)
    ]
    waves = schedule_phases(phases, ("seat1", "seat2", "seat3"), max_parallel=2)
    assert len(waves) == 2
    assert all(isinstance(wave, PhaseWave) for wave in waves)
    assert [len(wave.phases) for wave in waves] == [2, 2]
    for wave in waves:
        seats = [phase.seat for phase in wave.phases]
        assert len(seats) == len(set(seats))
        assert set(seats) <= {"seat1", "seat2", "seat3"}

    unassigned = [
        replace(base, dates=(dates[index],)) for index in range(3)
    ]
    three = schedule_phases(
        unassigned, ("seat1", "seat2", "seat3"), max_parallel=3
    )
    assert len(three) == 1
    assert {phase.seat for phase in three[0].phases} == {
        "seat1",
        "seat2",
        "seat3",
    }


def test_schedule_phases_rejects_bad_pool_or_parallelism():
    request = _search_request(_date_range(date(2027, 1, 1), 1))
    with pytest.raises(ValueError, match="positive integer"):
        schedule_phases([request], ("seat1",), max_parallel=0)
    forced = PhaseRequest(
        action=request.action,
        source=request.source,
        origin=request.origin,
        destination=request.destination,
        start=request.start,
        end=request.end,
        dates=request.dates,
        leg_key=request.leg_key,
        seat="seat9",
    )
    with pytest.raises(ValueError, match="not in seat pool"):
        schedule_phases([forced], ("seat1",), max_parallel=1)


def test_split_and_schedule_search_runs_groups_in_parallel_waves():
    tutu_dates = _date_range(date(2027, 1, 1), 6)
    pegasus_dates = _date_range(date(2027, 1, 2), 4)
    requests = [
        _search_request(tutu_dates, source="tutu"),
        PhaseRequest(
            action=PhaseAction.SEARCH_DATES,
            source="pegasus",
            origin="AYT",
            destination="TLL",
            start=pegasus_dates[0],
            end=pegasus_dates[-1],
            dates=pegasus_dates,
            leg_key="second",
        ),
    ]
    waves = split_and_schedule_search(requests, ("seat1", "seat2"), max_parallel=2)
    assert len(waves) == 2
    assert [
        (phase.source, phase.seat, phase.dates)
        for phase in waves[0].phases
    ] == [
        ("tutu", "seat1", tutu_dates[:3]),
        ("tutu", "seat2", tutu_dates[3:]),
    ]
    assert [
        (phase.source, phase.seat, phase.dates)
        for phase in waves[1].phases
    ] == [
        ("pegasus", "seat1", pegasus_dates[:2]),
        ("pegasus", "seat2", pegasus_dates[2:]),
    ]


class WaveRecorder:
    def __init__(self) -> None:
        self.waves: list[tuple[PhaseRequest, ...]] = []
        self.calls: list[PhaseRequest] = []

    def run_wave(
        self, requests: tuple[PhaseRequest, ...] | list[PhaseRequest]
    ) -> tuple[PhaseOutcome, ...]:
        wave = tuple(requests)
        self.waves.append(wave)
        self.calls.extend(wave)
        outcomes: list[PhaseOutcome] = []
        for request in wave:
            if request.action is PhaseAction.CALENDAR_SCAN:
                if request.source == "pegasus":
                    observed = now() - timedelta(minutes=2)
                    statuses = {
                        date(2027, 1, 1): AvailabilityStatus.NO_SERVICE,
                        date(2027, 1, 2): AvailabilityStatus.AVAILABLE,
                        date(2027, 1, 3): AvailabilityStatus.NO_SERVICE,
                        date(2027, 1, 4): AvailabilityStatus.NO_SERVICE,
                        date(2027, 1, 5): AvailabilityStatus.NO_SERVICE,
                        date(2027, 1, 6): AvailabilityStatus.AVAILABLE,
                    }
                else:
                    observed = now() - timedelta(minutes=1)
                    statuses = {
                        day: AvailabilityStatus.AVAILABLE
                        for day in DateRange(
                            date(2027, 1, 1), date(2027, 1, 6)
                        ).all_dates()
                    }
                outcomes.append(
                    PhaseOutcome(
                        request=request,
                        ok=True,
                        observed_at=observed,
                        statuses=statuses,
                        summary={"seat": request.seat},
                    )
                )
            else:
                outcomes.append(
                    PhaseOutcome(
                        request=request,
                        ok=True,
                        summary={"seat": request.seat},
                    )
                )
        return tuple(outcomes)

    def run(self, request: PhaseRequest) -> PhaseOutcome:
        return self.run_wave((request,))[0]


def _playbook() -> RoutePlaybook:
    return RoutePlaybook(
        id="mow_ayt_tll",
        legs=(
            LegSpec("first", "MOW", "AYT", ("tutu",)),
            LegSpec("second", "AYT", "TLL", ("pegasus",)),
        ),
        anchor_leg="second",
        date_rules=(DateWindowRule("second", "first", days_before=1),),
    )


def test_orchestrate_runs_calendar_and_split_searches_across_two_seats():
    executor = WaveRecorder()
    request = OrchestrationRequest(
        date_range=DateRange(date(2027, 1, 1), date(2027, 1, 6)),
        now=now(),
        playbook=_playbook(),
        calendar_sources=("pegasus", "tutu"),
        seats=("seat1", "seat2"),
        max_parallel=2,
    )
    result = orchestrate(request, executor)

    assert result.ok is True
    assert len(executor.waves) == 3
    calendar_wave = executor.waves[0]
    assert [
        (phase.action, phase.source, phase.seat)
        for phase in calendar_wave
    ] == [
        (PhaseAction.CALENDAR_SCAN, "pegasus", "seat1"),
        (PhaseAction.CALENDAR_SCAN, "tutu", "seat2"),
    ]
    assert len(executor.waves[1]) == 2
    assert {phase.source for phase in executor.waves[1]} == {"tutu"}
    assert {phase.seat for phase in executor.waves[1]} == {"seat1", "seat2"}
    assert {
        day for phase in executor.waves[1] for day in phase.dates
    } == {
        date(2027, 1, 1),
        date(2027, 1, 2),
        date(2027, 1, 5),
        date(2027, 1, 6),
    }
    assert {phase.source for phase in executor.waves[2]} == {"pegasus"}
    assert {phase.seat for phase in executor.waves[2]} == {"seat1", "seat2"}
    assert {
        day for phase in executor.waves[2] for day in phase.dates
    } == {date(2027, 1, 2), date(2027, 1, 6)}

    manifest = result.to_manifest()
    assert manifest["seats"] == ["seat1", "seat2"]
    assert manifest["max_parallel"] == 2
    phase_records = manifest["phases"]
    assert isinstance(phase_records, list)
    assert all(record["seat"] for record in phase_records)


def test_orchestrate_can_assign_parallel_legs_without_splitting_dates():
    executor = WaveRecorder()
    request = OrchestrationRequest(
        date_range=DateRange(date(2027, 1, 1), date(2027, 1, 6)),
        now=now(),
        playbook=_playbook(),
        calendar_sources=("pegasus", "tutu"),
        seats=("seat1", "seat2"),
        max_parallel=2,
        split_search_dates=False,
    )
    result = orchestrate(request, executor)

    assert result.ok is True
    search_wave = executor.waves[1]
    assert [(phase.source, phase.seat) for phase in search_wave] == [
        ("tutu", "seat1"),
        ("pegasus", "seat2"),
    ]
    assert [phase.dates for phase in search_wave] == [
        (
            date(2027, 1, 1),
            date(2027, 1, 2),
            date(2027, 1, 5),
            date(2027, 1, 6),
        ),
        (date(2027, 1, 2), date(2027, 1, 6)),
    ]
    assert len(executor.waves) == 2
