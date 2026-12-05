"""Wake-on-DARK: sustained signal loss earns one automatic HOME key.

A seat that stays NO_SIGNAL past the grace period probably has a sleeping
link, not a dead one (the farm's HDMI chain flaps and self-recovers). One
proven-safe Key HOME attempts the wake; the cooldown stops tap storms while
a human investigates. Recovery clears the state, so a seat that heals and
sickens again is woken again.
"""


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class StubStream:
    def __init__(self, status="LIVE"):
        self.status = status


def test_live_seat_is_left_alone():
    from farm.console.wake import WakeOnDark
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    backend = FakeInputBackend()
    observer = ActionObserver(backend, InMemoryEventLog(), device_id="s1")
    watcher = WakeOnDark(
        {"s1": StubStream("LIVE")},
        {"s1": observer},
        dark_grace_s=10.0,
        cooldown_s=60.0,
        clock=FakeClock(),
    )
    watcher.poll()
    assert backend.performed == []


def test_brief_dark_is_left_alone():
    from farm.console.wake import WakeOnDark
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    clock = FakeClock()
    backend = FakeInputBackend()
    observer = ActionObserver(backend, InMemoryEventLog(), device_id="s1")
    watcher = WakeOnDark(
        {"s1": StubStream("NO_SIGNAL")},
        {"s1": observer},
        dark_grace_s=10.0,
        cooldown_s=60.0,
        clock=clock,
    )
    watcher.poll()
    clock.now += 5.0
    watcher.poll()
    assert backend.performed == []


def test_sustained_dark_gets_one_home_key():
    from farm.console.wake import WakeOnDark
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    clock = FakeClock()
    backend = FakeInputBackend()
    observer = ActionObserver(backend, InMemoryEventLog(), device_id="s1")
    watcher = WakeOnDark(
        {"s1": StubStream("NO_SIGNAL")},
        {"s1": observer},
        dark_grace_s=10.0,
        cooldown_s=60.0,
        clock=clock,
    )
    watcher.poll()
    clock.now += 11.0
    watcher.poll()
    assert [a.kind for a in backend.performed] == ["key"]
    assert backend.performed[0].code == "HOME"


def test_cooldown_stops_tap_storms():
    from farm.console.wake import WakeOnDark
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    clock = FakeClock()
    backend = FakeInputBackend()
    observer = ActionObserver(backend, InMemoryEventLog(), device_id="s1")
    watcher = WakeOnDark(
        {"s1": StubStream("NO_SIGNAL")},
        {"s1": observer},
        dark_grace_s=10.0,
        cooldown_s=60.0,
        clock=clock,
    )
    watcher.poll()
    clock.now += 11.0
    watcher.poll()
    clock.now += 11.0
    watcher.poll()
    assert len(backend.performed) == 1


def test_recovery_resets_state_and_rewakes():
    from farm.console.wake import WakeOnDark
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    clock = FakeClock()
    stream = StubStream("NO_SIGNAL")
    backend = FakeInputBackend()
    observer = ActionObserver(backend, InMemoryEventLog(), device_id="s1")
    watcher = WakeOnDark(
        {"s1": stream},
        {"s1": observer},
        dark_grace_s=10.0,
        cooldown_s=60.0,
        clock=clock,
    )
    watcher.poll()
    clock.now += 11.0
    watcher.poll()
    assert len(backend.performed) == 1
    stream.status = "LIVE"
    clock.now += 70.0
    watcher.poll()
    stream.status = "NO_SIGNAL"
    clock.now += 1.0
    watcher.poll()
    clock.now += 11.0
    watcher.poll()
    assert len(backend.performed) == 2


def test_failed_wake_backs_off_for_full_cooldown():
    from farm.console.wake import WakeOnDark
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    class FailingBackend(FakeInputBackend):
        def __init__(self):
            super().__init__()
            self.attempts = []

        def perform(self, action):
            self.attempts.append(action)
            raise RuntimeError("gone")

    clock = FakeClock()
    backend = FailingBackend()
    observer = ActionObserver(backend, InMemoryEventLog(), device_id="s1")
    watcher = WakeOnDark(
        {"s1": StubStream("NO_SIGNAL")},
        {"s1": observer},
        dark_grace_s=10.0,
        cooldown_s=100.0,
        poll_s=5.0,
        clock=clock,
    )
    watcher.poll()          # t=0: dark, grace not met
    clock.now += 11.0
    watcher.poll()          # t=11: first attempt, fails
    assert len(backend.attempts) == 1
    clock.now += 11.0
    watcher.poll()          # t=22: grace again, but cooldown active
    assert len(backend.attempts) == 1
    clock.now += 100.0
    watcher.poll()          # t=122: cooldown over, attempt again
    assert len(backend.attempts) == 2
