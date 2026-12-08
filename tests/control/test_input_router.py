"""The action observer: every successful perform() becomes an event."""

import pytest

from farm.contracts.actions import Key, Swipe, Tap, Text
from farm.contracts.errors import InputError, UnsupportedAction
from farm.contracts.input import InputBackend
from farm.control.input_router import ActionObserver
from farm.testing.clock import FakeClock
from farm.testing.event_log import FakeEventLog
from farm.testing.input import FakeInputBackend
from tests.contracts.input_backend_suite import InputBackendContract


def make_observer(supported_kinds=None, device_id="seat-01"):
    inner = (
        FakeInputBackend()
        if supported_kinds is None
        else FakeInputBackend(supported_kinds=supported_kinds)
    )
    log = FakeEventLog(clock_ns=FakeClock().now_ns)
    return inner, ActionObserver(inner, log, device_id=device_id), log


class TestObservedBackend(InputBackendContract):
    def make_backend(self) -> InputBackend:
        return make_observer()[1]


def test_perform_emits_one_event_per_action():
    inner, observer, log = make_observer()
    actions = [
        Tap(x=0.5, y=0.5),
        Swipe(x1=0.1, y1=0.2, x2=0.8, y2=0.9, duration_ms=250),
        Key(code="HOME"),
        Text(value="hello world"),
    ]
    for action in actions:
        observer.perform(action)
    assert inner.performed == actions
    events = log.since(0)
    assert [e.kind for e in events] == ["action.performed"] * 4
    assert [e.seq for e in events] == [1, 2, 3, 4]
    assert all(e.device_id == "seat-01" for e in events)
    assert events[0].data["action"]["kind"] == "tap"
    assert events[3].data["action"] == {"kind": "text", "value": "hello world"}
    assert all(e.data["mode"] == "hid" for e in events)


def test_unsupported_action_emits_nothing():
    inner, observer, log = make_observer(supported_kinds=("tap",))
    with pytest.raises(UnsupportedAction):
        observer.perform(Key(code="HOME"))
    assert inner.performed == []
    assert log.since(0) == []


def test_closed_backend_emits_nothing():
    inner, observer, log = make_observer()
    observer.close()
    assert inner.closed is True
    with pytest.raises(InputError):
        observer.perform(Tap(x=0.5, y=0.5))
    assert log.since(0) == []


def test_supports_and_close_delegate():
    inner, observer, _ = make_observer(supported_kinds=("tap",))
    assert observer.supports(Tap(x=0.1, y=0.1)) is True
    assert observer.supports(Key(code="HOME")) is False
    observer.close()
    observer.close()
    assert inner.closed is True


def test_device_id_is_optional():
    _, observer, log = make_observer(device_id=None)
    observer.perform(Tap(x=0.5, y=0.5))
    assert log.since(0)[0].device_id is None


def test_device_serial_rides_along_when_known():
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    log = InMemoryEventLog()
    observer = ActionObserver(
        FakeInputBackend(), log, device_id="seat2", device_serial="S1"
    )
    observer.perform(Tap(x=0.5, y=0.5))
    assert log.since(0)[-1].data["device_serial"] == "S1"


def test_device_serial_omitted_when_unknown():
    from farm.control.input_router import ActionObserver
    from farm.runner.event_log import InMemoryEventLog
    from farm.testing.input import FakeInputBackend

    log = InMemoryEventLog()
    observer = ActionObserver(FakeInputBackend(), log, device_id="seat2")
    observer.perform(Tap(x=0.5, y=0.5))
    assert "device_serial" not in log.since(0)[-1].data
