"""Router: profile order + supports() picks the backend per action."""

import pytest

from farm.contracts.actions import Key, Pinch, Tap
from farm.contracts.errors import UnsupportedAction
from farm.contracts.models import InputMode
from farm.control.action_router import route_action
from farm.testing.input import FakeInputBackend


def _hid_only():
    return FakeInputBackend(mode=InputMode.HID)


def test_hid_first_takes_tap():
    hid, adb = _hid_only(), FakeInputBackend(mode=InputMode.ADB)
    backends = {InputMode.HID: hid, InputMode.ADB: adb}
    assert (
        route_action(Tap(x=0.5, y=0.5), [InputMode.HID, InputMode.ADB], backends) is hid
    )
    assert (
        route_action(Tap(x=0.5, y=0.5), [InputMode.ADB, InputMode.HID], backends) is adb
    )


def test_app_switch_falls_through_hid_to_adb():
    hid = FakeInputBackend(mode=InputMode.HID, supported_kinds=["tap"])
    adb = FakeInputBackend(mode=InputMode.ADB)
    backends = {InputMode.HID: hid, InputMode.ADB: adb}
    assert (
        route_action(Key(code="APP_SWITCH"), [InputMode.HID, InputMode.ADB], backends)
        is adb
    )


def test_no_supporting_backend_raises():
    hid = FakeInputBackend(mode=InputMode.HID, supported_kinds=["tap"])
    with pytest.raises(UnsupportedAction):
        route_action(Key(code="APP_SWITCH"), [InputMode.HID], {InputMode.HID: hid})
    with pytest.raises(UnsupportedAction):
        route_action(Tap(x=0.1, y=0.1), [InputMode.HID], {})


def test_pinch_needs_hid_even_when_adb_is_preferred():
    hid = FakeInputBackend(mode=InputMode.HID)
    adb = FakeInputBackend(
        mode=InputMode.ADB, supported_kinds=["tap", "swipe", "key", "text"]
    )
    backends = {InputMode.HID: hid, InputMode.ADB: adb}
    assert (
        route_action(
            Pinch(x=0.5, y=0.5, spread=0.1, duration_ms=600),
            [InputMode.ADB, InputMode.HID],
            backends,
        )
        is hid
    )
