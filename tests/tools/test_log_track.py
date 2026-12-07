"""log_track: human show, dry-run replay list, no accidental injection."""

from farm.contracts.actions import Tap


def _write_track(tmp_path):
    from farm.contracts.event_log import Event
    from farm.runner.track import dump_jsonl

    events = [
        Event(
            seq=1,
            ts_ns=1_000_000_000,
            kind="action.performed",
            device_id="seat2",
            data={"action": Tap(x=0.5, y=0.5).model_dump(mode="json"), "mode": "hid"},
        ),
        Event(
            seq=2, ts_ns=2_000_000_000, kind="wake.check", device_id="seat2", data={}
        ),
    ]
    path = tmp_path / "t.jsonl"
    dump_jsonl(path, events)
    return path


def test_sink_receives_every_append_in_order():
    from farm.runner.event_log import InMemoryEventLog

    seen = []
    log = InMemoryEventLog(sink=lambda e: seen.append(e.seq))
    log.append("action.performed", device_id="seat2")
    log.append("wake.check", device_id="seat2")
    assert seen == [1, 2]
    log.close if hasattr(log, "close") else None


def test_show_and_replay_dry_run(capsys, tmp_path):
    from tools.log_track import main

    path = _write_track(tmp_path)
    assert main(["show", "--event-log", str(path)]) == 0
    out = capsys.readouterr().out
    assert "TAP" in out and "TRACK 2/2" in out
    assert main(["show", "--event-log", str(path), "--last", "1"]) == 0
    assert "TRACK 1/2" in capsys.readouterr().out
    assert main(["replay", "--event-log", str(path)]) == 2
    assert main(["replay", "--event-log", str(path), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert '"kind":"tap"' in out.replace(" ", "") and "REPLAY-DRY 1 actions" in out
