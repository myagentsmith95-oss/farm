"""Generic route orchestrator CLI, playbook loader and subprocess adapters."""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timezone
from pathlib import Path

from farm.travel.calendar import (
    CalendarPriceObservation,
    ObservationStatus,
    ScanRun,
)
from farm.travel.model import Money
from farm.travel.orchestration import (
    PhaseAction,
    PhaseOutcome,
    PhaseRequest,
)
from farm.travel.route_plan import AvailabilityStatus
from farm.travel.store import TravelStore
from tools import orchestrate_route
from tools.orchestrate_route import (
    CommandResult,
    SubprocessPhaseExecutor,
    ToolContext,
    load_playbook,
)

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def _log_path(argv: list[str]) -> Path:
    return Path(argv[argv.index("--log") + 1])


def _write_summary(argv: list[str], summary: dict[str, object]) -> None:
    path = _log_path(argv)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(summary) + "\n")


def test_load_playbook_reads_example_route(tmp_path):
    playbook = load_playbook(
        Path("docs/playbooks/mow_ayt_tll.yaml")
    )
    assert playbook.id == "mow_ayt_tll"
    assert [leg.key for leg in playbook.legs] == ["first", "second"]
    assert playbook.anchor_leg == "second"
    assert playbook.leg("first").sources == ("tutu",)
    assert playbook.leg("second").sources == ("pegasus",)
    assert playbook.date_rules[0].days_before == 1
    assert playbook.connection_rule.allow_airport_change is False


def test_load_playbook_rejects_non_mapping(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("- not-a-mapping\n", encoding="utf-8")
    try:
        load_playbook(path)
    except ValueError as exc:
        assert "mapping" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_subprocess_executor_runs_pegasus_calendar_phase(tmp_path):
    context = ToolContext(
        seat="seat1",
        db=str(tmp_path / "travel.db"),
        out_dir=str(tmp_path / "calendars"),
        receipts_dir=tmp_path / "receipts",
    )
    calls: list[list[str]] = []

    def runner(argv):
        calls.append(list(argv))
        log_path = _log_path(list(argv))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # An older receipt line must not be mistaken for this phase's result.
        log_path.write_text(
            json.dumps({"ok": False, "error": "old"}) + "\n",
            encoding="utf-8",
        )
        _write_summary(
            list(argv),
            {
                "ok": True,
                "parked_home": True,
                "phase": "calendar-only",
                "observed_at": NOW.isoformat(),
                "calendar_days": {
                    "flight": ["2027-01-02"],
                    "no_flight": ["2027-01-01", "2027-01-03"],
                    "ambiguous": [],
                },
            },
        )
        return CommandResult(returncode=0, stdout="", stderr="")

    executor = SubprocessPhaseExecutor(
        context,
        run_command=runner,
        clock=lambda: NOW,
    )
    request = PhaseRequest(
        action=PhaseAction.CALENDAR_SCAN,
        source="pegasus",
        origin="AYT",
        destination="TLL",
        start=date(2027, 1, 1),
        end=date(2027, 1, 3),
        leg_key="second",
    )
    outcome = executor.run(request)

    assert outcome.ok is True
    assert outcome.parked_home is True
    assert outcome.observed_at == NOW
    assert outcome.statuses == {
        date(2027, 1, 1): AvailabilityStatus.NO_SERVICE,
        date(2027, 1, 2): AvailabilityStatus.AVAILABLE,
        date(2027, 1, 3): AvailabilityStatus.NO_SERVICE,
    }
    assert outcome.summary["phase"] == "calendar-only"
    assert outcome.summary["receipt_log"] == str(_log_path(calls[0]))
    argv = calls[0]
    assert argv[0] == context.python
    assert argv[1].endswith("source_calendar_verify.py")
    assert "--calendar-only" in argv
    assert argv[argv.index("--source") + 1] == "pegasus"
    assert argv[argv.index("--origin") + 1] == "AYT"
    assert argv[argv.index("--destination") + 1] == "TLL"
    assert argv[argv.index("--seat") + 1] == "seat1"


def test_subprocess_executor_reads_tutu_calendar_observations_from_store(tmp_path):
    db = tmp_path / "travel.db"
    context = ToolContext(
        seat="seat1",
        db=str(db),
        out_dir=str(tmp_path / "calendars"),
        receipts_dir=tmp_path / "receipts",
    )

    def runner(argv):
        values = list(argv)
        db_path = Path(values[values.index("--db") + 1])
        with TravelStore(db_path) as store:
            store.save_calendar_scan(
                ScanRun(
                    source="tutu",
                    origin_city="MOW",
                    destination_city="AYT",
                    date_start=date(2027, 1, 1),
                    date_end=date(2027, 1, 2),
                    seat="seat1",
                    retrieved_at=NOW,
                    observations=(
                        CalendarPriceObservation(
                            source="tutu",
                            origin_city="MOW",
                            destination_city="AYT",
                            travel_date=date(2027, 1, 1),
                            status=ObservationStatus.OBSERVED,
                            observed_at=NOW,
                            price=Money(100000, "RUB"),
                        ),
                        CalendarPriceObservation(
                            source="tutu",
                            origin_city="MOW",
                            destination_city="AYT",
                            travel_date=date(2027, 1, 2),
                            status=ObservationStatus.UNAVAILABLE,
                            observed_at=NOW,
                        ),
                    ),
                )
            )
        _write_summary(
            values,
            {
                "ok": True,
                "parked_home": True,
                "observed_at": NOW.isoformat(),
                "counts": {"observed": 1, "unavailable": 1},
            },
        )
        return CommandResult(returncode=0, stdout="", stderr="")

    executor = SubprocessPhaseExecutor(
        context,
        run_command=runner,
        clock=lambda: NOW,
    )
    request = PhaseRequest(
        action=PhaseAction.CALENDAR_SCAN,
        source="tutu",
        origin="MOW",
        destination="AYT",
        start=date(2027, 1, 1),
        end=date(2027, 1, 2),
        leg_key="first",
    )
    outcome = executor.run(request)

    assert outcome.ok is True
    assert outcome.statuses == {
        date(2027, 1, 1): AvailabilityStatus.AVAILABLE,
        date(2027, 1, 2): AvailabilityStatus.NO_SERVICE,
    }
    assert outcome.observed_at == NOW


def test_subprocess_executor_reports_missing_adapter_and_missing_receipt(tmp_path):
    context = ToolContext(
        seat="seat1",
        db=str(tmp_path / "travel.db"),
        receipts_dir=tmp_path / "receipts",
    )
    executor = SubprocessPhaseExecutor(
        context,
        run_command=lambda argv: CommandResult(returncode=1, stderr="boom"),
        clock=lambda: NOW,
    )
    unknown = executor.run(
        PhaseRequest(
            action=PhaseAction.SEARCH_DATES,
            source="unknownapp",
            origin="MOW",
            destination="AYT",
            start=date(2027, 1, 1),
            end=date(2027, 1, 1),
            dates=(date(2027, 1, 1),),
        )
    )
    assert unknown.ok is False
    assert "no adapter registered" in (unknown.error or "")

    failed = executor.run(
        PhaseRequest(
            action=PhaseAction.SEARCH_DATES,
            source="pegasus",
            origin="AYT",
            destination="TLL",
            start=date(2027, 1, 1),
            end=date(2027, 1, 1),
            dates=(date(2027, 1, 1),),
        )
    )
    assert failed.ok is False
    assert failed.parked_home is False
    assert "exit 1: boom" in (failed.error or "")


class FakeOrchestratorExecutor:
    def __init__(self) -> None:
        self.requests: list[PhaseRequest] = []

    def run(self, request: PhaseRequest) -> PhaseOutcome:
        self.requests.append(request)
        if request.action is PhaseAction.CALENDAR_SCAN:
            if request.source == "pegasus":
                return PhaseOutcome(
                    request=request,
                    ok=True,
                    observed_at=NOW,
                    statuses={
                        date(2027, 1, 1): AvailabilityStatus.NO_SERVICE,
                        date(2027, 1, 2): AvailabilityStatus.AVAILABLE,
                        date(2027, 1, 3): AvailabilityStatus.NO_SERVICE,
                    },
                )
            return PhaseOutcome(
                request=request,
                ok=True,
                observed_at=NOW,
                statuses={
                    day: AvailabilityStatus.AVAILABLE
                    for day in (
                        date(2027, 1, 1),
                        date(2027, 1, 2),
                        date(2027, 1, 3),
                    )
                },
            )
        return PhaseOutcome(request=request, ok=True)


def test_orchestrate_route_cli_writes_manifest_with_fake_executor(tmp_path, capsys):
    executor = FakeOrchestratorExecutor()
    manifest_path = tmp_path / "manifest.json"
    receipts_dir = tmp_path / "receipts"
    code = orchestrate_route.main(
        [
            "--playbook", "docs/playbooks/mow_ayt_tll.yaml",
            "--seat", "seat1",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--db", str(tmp_path / "travel.db"),
            "--out-dir", str(tmp_path / "calendars"),
            "--receipts-dir", str(receipts_dir),
            "--manifest", str(manifest_path),
        ],
        phase_executor=executor,
        clock=lambda: NOW,
    )
    assert code == 0
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["ok"] is True
    assert manifest["seat"] == "seat1"
    assert manifest["playbook_id"] == "mow_ayt_tll"
    assert manifest["manifest_path"] == str(manifest_path)
    search_requests = [
        request
        for request in executor.requests
        if request.action is PhaseAction.SEARCH_DATES
    ]
    # Pegasus has only Jan 2; D-1 adds Jan 1. Jan 3 is not searched.
    assert [
        (request.source, request.dates) for request in search_requests
    ] == [
        ("tutu", (date(2027, 1, 1), date(2027, 1, 2))),
        ("pegasus", (date(2027, 1, 2),)),
    ]
    receipt_lines = (
        receipts_dir / "orchestrator_mow_ayt_tll_2027-01-01_2027-01-03.jsonl"
    ).read_text(encoding="utf-8").splitlines()
    assert len(receipt_lines) == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is True


def test_orchestrate_route_cli_rejects_unknown_source_adapter(tmp_path, capsys):
    playbook_path = tmp_path / "custom.yaml"
    playbook_path.write_text(
        """
id: custom
legs:
  first:
    origin: MOW
    destination: AYT
    sources: [newapp]
anchor_leg: first
""",
        encoding="utf-8",
    )
    code = orchestrate_route.main(
        [
            "--playbook", str(playbook_path),
            "--seat", "seat1",
            "--start", "2027-01-01",
            "--end", "2027-01-01",
            "--db", str(tmp_path / "travel.db"),
        ],
        clock=lambda: NOW,
    )
    assert code == 2
    assert "no adapter registered for sources: newapp" in capsys.readouterr().err


def test_subprocess_executor_runs_wave_across_seat_contexts_in_parallel(tmp_path):
    contexts = {
        "seat1": ToolContext(
            seat="seat1",
            db=str(tmp_path / "seat1" / "travel.db"),
            out_dir=str(tmp_path / "seat1" / "calendars"),
            receipts_dir=tmp_path / "seat1" / "receipts",
        ),
        "seat2": ToolContext(
            seat="seat2",
            db=str(tmp_path / "seat2" / "travel.db"),
            out_dir=str(tmp_path / "seat2" / "calendars"),
            receipts_dir=tmp_path / "seat2" / "receipts",
        ),
    }
    barrier = threading.Barrier(2)
    calls: list[list[str]] = []
    lock = threading.Lock()

    def runner(argv):
        values = list(argv)
        with lock:
            calls.append(values)
        barrier.wait(timeout=3.0)
        _write_summary(
            values,
            {
                "ok": True,
                "parked_home": True,
                "observed_at": NOW.isoformat(),
                "calendar_days": {
                    "flight": ["2027-01-02"],
                    "no_flight": ["2027-01-01"],
                    "ambiguous": [],
                },
            },
        )
        return CommandResult(returncode=0, stdout="", stderr="")

    executor = SubprocessPhaseExecutor(
        contexts=contexts,
        run_command=runner,
        clock=lambda: NOW,
        max_workers=2,
    )
    requests = (
        PhaseRequest(
            action=PhaseAction.CALENDAR_SCAN,
            source="pegasus",
            origin="AYT",
            destination="TLL",
            start=date(2027, 1, 1),
            end=date(2027, 1, 2),
            leg_key="second",
            seat="seat1",
        ),
        PhaseRequest(
            action=PhaseAction.CALENDAR_SCAN,
            source="tutu",
            origin="MOW",
            destination="AYT",
            start=date(2027, 1, 1),
            end=date(2027, 1, 2),
            leg_key="first",
            seat="seat2",
        ),
    )
    outcomes = executor.run_wave(requests)
    assert len(outcomes) == 2
    assert all(outcome.ok and outcome.parked_home for outcome in outcomes)
    assert {outcome.request.seat for outcome in outcomes} == {"seat1", "seat2"}
    assert len(calls) == 2
    for argv in calls:
        seat = argv[argv.index("--seat") + 1]
        assert str(contexts[seat].db) in argv
        assert str(contexts[seat].out_dir) in argv
    for outcome in outcomes:
        log_path = outcome.summary["receipt_log"]
        assert f"/{outcome.request.seat}/receipts/" in str(log_path)
        assert outcome.request.seat in str(log_path)


def test_orchestrate_route_cli_supports_two_seats_and_per_seat_contexts(
    tmp_path, capsys
):
    executor = FakeOrchestratorExecutor()
    manifest_path = tmp_path / "manifest.json"
    run_dir = tmp_path / "run"
    code = orchestrate_route.main(
        [
            "--playbook", "docs/playbooks/mow_ayt_tll.yaml",
            "--seats", "seat1,seat2",
            "--start", "2027-01-01",
            "--end", "2027-01-03",
            "--run-dir", str(run_dir),
            "--max-parallel", "2",
            "--manifest", str(manifest_path),
        ],
        phase_executor=executor,
        clock=lambda: NOW,
    )
    assert code == 0
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["ok"] is True
    assert manifest["seats"] == ["seat1", "seat2"]
    assert manifest["seat"] is None
    assert manifest["max_parallel"] == 2
    assert manifest["seat_contexts"]["seat1"]["db"] == str(
        run_dir / "seat1" / "travel.db"
    )
    assert manifest["seat_contexts"]["seat2"]["db"] == str(
        run_dir / "seat2" / "travel.db"
    )
    assert [request.seat for request in executor.requests[:2]] == [
        "seat1",
        "seat2",
    ]
    search_requests = [
        request
        for request in executor.requests
        if request.action is PhaseAction.SEARCH_DATES
    ]
    assert {request.seat for request in search_requests} == {"seat1", "seat2"}
    assert len(search_requests) >= 3
    capsys.readouterr()
