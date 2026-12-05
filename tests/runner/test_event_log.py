"""Production in-memory EventLog: the supervisor's single writer."""
from farm.runner.event_log import InMemoryEventLog
from farm.testing.clock import FakeClock
from tests.contracts.event_log_suite import EventLogContract, EventLogRig


class TestRunnerEventLog(EventLogContract):
    def make_rig(self):
        clock = FakeClock()
        return EventLogRig(log=InMemoryEventLog(clock_ns=clock.now_ns), clock=clock)


def test_concurrent_appends_keep_gapless_unique_seqs():
    import threading

    log = InMemoryEventLog()
    errors: list[BaseException] = []

    def write_many():
        try:
            for _ in range(200):
                log.append("action.performed", device_id="s", data={})
        except BaseException as exc:  # noqa: BLE001 — fail the test below
            errors.append(exc)

    threads = [threading.Thread(target=write_many) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10.0)
    assert not errors
    assert all(not thread.is_alive() for thread in threads)
    seqs = [event.seq for event in log.since(0)]
    assert sorted(seqs) == list(range(1, 8 * 200 + 1))
    stamps = [event.ts_ns for event in log.since(0)]
    assert all(b >= a for a, b in zip(stamps, stamps[1:]))


def test_bounded_retention_drops_oldest_and_clamps_since():
    log = InMemoryEventLog(max_events=5)
    for _ in range(8):
        log.append("tick", device_id="s")
    assert log.latest_seq() == 8
    kept = log.since(0)
    assert [event.seq for event in kept] == [4, 5, 6, 7, 8]
    # A trimmed-away sequence clamps to the retained suffix, not an error.
    assert [event.seq for event in log.since(3)] == [4, 5, 6, 7, 8]
    assert [event.seq for event in log.since(7)] == [8]
    assert log.since(8) == []


def test_latest_seq_tracks_appends():
    log = InMemoryEventLog()
    assert log.latest_seq() == 0
    log.append("tick", device_id="s")
    log.append("tick", device_id="s")
    assert log.latest_seq() == 2


def test_max_events_rejects_non_positive():
    import pytest

    with pytest.raises(ValueError):
        InMemoryEventLog(max_events=0)
