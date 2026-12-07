"""ADB backend: contract suite + argv mapping over a fake transport."""

import pytest

from farm.adapters.adb_backend import AdbBackend, backend_for_profile
from farm.contracts.actions import Key, Swipe, Tap, Text
from farm.contracts.errors import InputError, UnsupportedAction
from farm.contracts.models import InputMode
from tests.contracts.input_backend_suite import SAMPLE_ACTIONS, InputBackendContract


class FakeTransport:
    def __init__(self, code: int = 0):
        self.sent: list[list[str]] = []
        self.code = code

    def run(self, argv, timeout_s):
        self.sent.append(list(argv))
        return self.code, b"", b"" if self.code == 0 else b"FAIL"


def make_backend(**overrides):
    args = {"serial": "emulator-5554", "display_w": 1080, "display_h": 2220}
    args.update(overrides)
    return AdbBackend(**args)


class TestAdbBackendContract(InputBackendContract):
    def make_backend(self):
        return make_backend(transport=FakeTransport())


def test_tap_maps_normalized_to_display_pixels():
    transport = FakeTransport()
    backend = make_backend(transport=transport)
    backend.perform(Tap(x=0.5, y=0.25))
    assert transport.sent == [["shell", "input", "tap", "540", "555"]]


def test_swipe_maps_all_corners_with_duration():
    transport = FakeTransport()
    backend = make_backend(transport=transport)
    backend.perform(Swipe(x1=0, y1=1, x2=1, y2=0, duration_ms=250))
    assert transport.sent == [
        ["shell", "input", "swipe", "0", "2219", "1079", "0", "250"]
    ]


def test_keyevent_codes_cover_app_switch_unlike_hid():
    transport = FakeTransport()
    backend = make_backend(transport=transport)
    assert backend.supports(Key(code="APP_SWITCH"))
    backend.perform(Key(code="APP_SWITCH"))
    assert transport.sent == [["shell", "input", "keyevent", "187"]]
    backend.perform(Key(code="HOME", count=2))
    assert transport.sent[-2:] == [["shell", "input", "keyevent", "3"]] * 2


def test_pinch_has_no_adb_verb_and_stays_hid_only():
    from farm.contracts.actions import Pinch
    from farm.contracts.errors import UnsupportedAction

    transport = FakeTransport()
    backend = make_backend(transport=transport)
    assert not backend.supports(Pinch(x=0.5, y=0.5, spread=0.1, duration_ms=600))
    with pytest.raises(UnsupportedAction, match="multi-touch"):
        backend.perform(Pinch(x=0.5, y=0.5, spread=0.1, duration_ms=600))
    assert transport.sent == []


def test_text_uses_hid_charset_with_adb_space_escape():
    transport = FakeTransport()
    backend = make_backend(transport=transport)
    backend.perform(Text(value="a b"))
    assert transport.sent == [["shell", "input", "text", "a%sb"]]
    with pytest.raises(ValueError, match="charset"):
        backend.perform(Text(value="héllo"))


def test_failing_adb_raises_input_error():
    backend = make_backend(transport=FakeTransport(code=1))
    with pytest.raises(InputError, match="adb"):
        backend.perform(Tap(x=0.5, y=0.5))


def test_closed_backend_rejects_everything():
    backend = make_backend(transport=FakeTransport())
    backend.close()
    assert not backend.supports(Tap(x=0.5, y=0.5))
    with pytest.raises(InputError):
        backend.perform(Tap(x=0.5, y=0.5))
    backend.close()


def test_backend_for_profile_follows_mode_order():
    hid, adb = object(), object()
    assert backend_for_profile([InputMode.HID, InputMode.ADB], hid, adb) is hid
    assert backend_for_profile([InputMode.ADB, InputMode.HID], hid, adb) is adb
    assert backend_for_profile([InputMode.ADB], hid, None) is None
    assert backend_for_profile([], hid, adb) is None
    assert all(isinstance(a, object) for a in SAMPLE_ACTIONS)
    assert not isinstance(object(), UnsupportedAction)
