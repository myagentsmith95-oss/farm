"""find_then_tap over fakes: threshold gates the tap."""

import numpy as np
import pytest

from farm.contracts.errors import UnsupportedAction
from farm.contracts.models import InputMode
from farm.runner.find_tap import find_then_tap
from farm.testing.input import FakeInputBackend

MODES = [InputMode.HID, InputMode.ADB]


def _frame_with_square():
    frame = np.zeros((100, 100), dtype=np.uint8)
    frame[30:50, 40:60] = 255
    frame[36:44, 46:54] = 128
    return frame


def test_find_then_tap_hits_matched_center_through_hid():
    hid, adb = (
        FakeInputBackend(mode=InputMode.HID),
        FakeInputBackend(mode=InputMode.ADB),
    )
    backends = {InputMode.HID: hid, InputMode.ADB: adb}
    frame = _frame_with_square()
    templ = frame[30:50, 40:60].copy()
    match, used = find_then_tap(frame, templ, 0.9, MODES, backends)
    assert used is hid
    assert len(hid.performed) == 1
    tap = hid.performed[0]
    assert tap.x == pytest.approx(0.5, abs=0.01)
    assert tap.y == pytest.approx(0.4, abs=0.01)
    assert match.score >= 0.9


def test_low_score_never_taps():
    hid = FakeInputBackend(mode=InputMode.HID)
    backends = {InputMode.HID: hid}
    frame = np.zeros((60, 60), dtype=np.uint8)
    templ = np.full((10, 10), 200, dtype=np.uint8)
    templ[4:6, 4:6] = 50
    with pytest.raises(UnsupportedAction, match="score"):
        find_then_tap(frame, templ, 0.99, [InputMode.HID], backends)
    assert hid.performed == []
