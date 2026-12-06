"""Clean park over fakes: order fixed, backend follows profile order."""

from farm.contracts.models import InputMode
from farm.control.scenarios import clean_park
from farm.testing.input import FakeInputBackend


def test_clean_park_runs_recents_close_all_home_in_order():
    hid = FakeInputBackend(mode=InputMode.HID)
    backends = {InputMode.HID: hid}
    assert clean_park([InputMode.HID], backends) == ["recents", "close-all", "home"]
    kinds = [a.kind for a in hid.performed]
    assert kinds == ["tap", "tap", "key", "key"]


def test_clean_park_prefers_adb_when_profile_says_so():
    hid = FakeInputBackend(mode=InputMode.HID)
    adb = FakeInputBackend(mode=InputMode.ADB)
    backends = {InputMode.HID: hid, InputMode.ADB: adb}
    clean_park([InputMode.ADB, InputMode.HID], backends)
    assert len(adb.performed) == 4
    assert hid.performed == []
