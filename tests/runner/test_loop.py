"""Closed loop: find -> tap -> verify the screen moved (C154)."""

import cv2
import numpy as np
import pytest

SCENES = "tests/vision/fixtures/buttons/scenes"


def _gray(path):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    assert img is not None, path
    return img


def _view_for(shape):
    from farm.vision.frames import FrameView

    h, w = shape[:2]
    return FrameView(
        jpeg=b"", width=w, height=h, area=(0, 0, w - 1, h - 1),
        source="TEST", captured_ns=0,
    )


def test_images_differ_spots_change():
    from farm.runner.loop import images_differ

    same = _gray(f"{SCENES}/accept.png")
    other = _gray(f"{SCENES}/gotit.png")
    assert images_differ(same, same.copy()) is False
    assert images_differ(same, other) is True


def test_happy_path_taps_button_center_and_verifies():
    from farm.runner.loop import closed_tap

    before = _gray(f"{SCENES}/skip.png")
    after = np.full(before.shape, 255, dtype=np.uint8)
    frames = [(before, _view_for(before.shape)), (after, _view_for(after.shape))]
    taps = []
    result = closed_tap(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        button="skip",
        region=(0.45, 0.0, 1.0, 0.35),
        sleep=lambda s: None,
    )
    assert result["ok"] is True
    assert result["tries"] == 1
    assert len(taps) == 1
    # skip word center in scene px (~220, ~55), mapped to display.
    # Tight enough to catch an axis swap (which would land hundreds off).
    h, w = before.shape[:2]
    assert taps[0] == (
        pytest.approx(220 * 1080 / w, abs=15.0),
        pytest.approx(55 * 2220 / h, abs=15.0),
    )


def test_button_never_found_taps_nothing():
    from farm.runner.loop import closed_tap

    blank = np.full((200, 350), 255, dtype=np.uint8)
    taps = []
    result = closed_tap(
        fetch=lambda: (blank, _view_for(blank.shape)),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        button="accept",
        sleep=lambda s: None,
    )
    assert result["ok"] is False
    assert taps == []


def test_unchanged_screen_fails_after_retries():
    from farm.runner.loop import closed_tap

    frame = _gray(f"{SCENES}/accept.png")
    taps = []
    result = closed_tap(
        fetch=lambda: (frame, _view_for(frame.shape)),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        button="accept",
        tries=2,
        sleep=lambda s: None,
    )
    assert result["ok"] is False
    assert result["tries"] == 2
    assert len(taps) == 2


def test_below_threshold_never_taps():
    from farm.runner.loop import closed_tap

    frame = _gray(f"{SCENES}/gotit.png")
    taps = []
    result = closed_tap(
        fetch=lambda: (frame, _view_for(frame.shape)),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        button="accept",
        sleep=lambda s: None,
    )
    assert result["ok"] is False
    assert taps == []


def test_library_dir_override_is_honored(tmp_path):
    import shutil

    from farm.runner.loop import closed_tap

    # Wrong pixels under the right name: the override dir is really used.
    shutil.copy(
        "tests/vision/fixtures/buttons/gotit.png", tmp_path / "accept.png"
    )
    frame = _gray(f"{SCENES}/accept.png")
    taps = []
    result = closed_tap(
        fetch=lambda: (frame, _view_for(frame.shape)),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        button="accept",
        library_dir=tmp_path,
        sleep=lambda s: None,
    )
    assert result["ok"] is False
    assert taps == []
