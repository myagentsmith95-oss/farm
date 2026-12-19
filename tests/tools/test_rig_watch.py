"""Watchdog tick: transition logging, state file, alert decisions."""

import json

from farm.diag.verdicts import Report
from tools import rig_watch


def _report(verdict: str, detail: str = "d", fix: str = "f") -> Report:
    return Report(
        verdict=verdict,
        layer="test",
        detail=detail,
        fix_kind="host" if verdict != "ALL_OK" else "none",
        fix=fix,
    )


def test_first_run_writes_state_and_log(tmp_path):
    state = tmp_path / "rig-status.json"
    log = tmp_path / "rig-doctor.jsonl"
    result = rig_watch.record(_report("ALL_OK"), state, log, now=100.0)
    assert result["changed"] is True
    assert result["alert"] is False
    data = json.loads(state.read_text())
    assert data["verdict"] == "ALL_OK"
    assert data["checked_at"] == 100.0
    lines = log.read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["verdict"] == "ALL_OK"


def test_unchanged_verdict_does_not_append_log(tmp_path):
    state = tmp_path / "rig-status.json"
    log = tmp_path / "rig-doctor.jsonl"
    rig_watch.record(_report("ALL_OK"), state, log, now=100.0)
    result = rig_watch.record(_report("ALL_OK"), state, log, now=160.0)
    assert result["changed"] is False
    assert log.read_text().splitlines().__len__() == 1
    assert json.loads(state.read_text())["checked_at"] == 160.0


def test_transition_to_problem_alerts_and_logs(tmp_path):
    state = tmp_path / "rig-status.json"
    log = tmp_path / "rig-doctor.jsonl"
    rig_watch.record(_report("ALL_OK"), state, log, now=100.0)
    alerts = []
    result = rig_watch.record(
        _report("NO_SIGNAL", detail="seat2 dark", fix="look at phone"),
        state,
        log,
        now=160.0,
        notify=alerts.append,
    )
    assert result["changed"] is True
    assert result["alert"] is True
    assert len(alerts) == 1
    assert alerts[0].verdict == "NO_SIGNAL"
    lines = log.read_text().splitlines()
    assert [json.loads(line)["verdict"] for line in lines] == [
        "ALL_OK",
        "NO_SIGNAL",
    ]


def test_transition_back_to_ok_logs_recovery_without_alert(tmp_path):
    state = tmp_path / "rig-status.json"
    log = tmp_path / "rig-doctor.jsonl"
    rig_watch.record(_report("NO_SIGNAL"), state, log, now=100.0)
    alerts = []
    result = rig_watch.record(
        _report("ALL_OK"), state, log, now=160.0, notify=alerts.append
    )
    assert result["changed"] is True
    assert result["alert"] is False
    assert alerts == []
    assert len(log.read_text().splitlines()) == 2


def test_detail_change_is_logged_even_with_same_verdict(tmp_path):
    state = tmp_path / "rig-status.json"
    log = tmp_path / "rig-doctor.jsonl"
    rig_watch.record(_report("NO_SIGNAL", detail="seat2"), state, log, now=100.0)
    result = rig_watch.record(
        _report("NO_SIGNAL", detail="seat1+seat2"), state, log, now=160.0
    )
    assert result["changed"] is True
    assert len(log.read_text().splitlines()) == 2


def test_corrupt_state_file_is_treated_as_fresh(tmp_path):
    state = tmp_path / "rig-status.json"
    state.write_text("not json")
    log = tmp_path / "rig-doctor.jsonl"
    result = rig_watch.record(_report("ALL_OK"), state, log, now=100.0)
    assert result["changed"] is True
    assert json.loads(state.read_text())["verdict"] == "ALL_OK"


def test_notification_text_names_verdict_and_fix():
    text = rig_watch.notification_text(
        _report("NO_SIGNAL", detail="seat2 dark", fix="look at phone")
    )
    assert "NO_SIGNAL" in text
    assert "look at phone" in text


def test_notify_skips_without_session(monkeypatch):
    calls = []

    def fake_run(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(rig_watch.subprocess, "run", fake_run)
    monkeypatch.setattr(rig_watch.shutil, "which", lambda name: "/usr/bin/notify-send")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    assert rig_watch.notify(_report("NO_SIGNAL")) is False
    assert calls == []
