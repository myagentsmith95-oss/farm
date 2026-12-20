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


ICON_SCENES = "tests/vision/fixtures/icons/scenes"


def _igray(path):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    assert img is not None, path
    return img


def test_expect_present_hits_and_reports_score():
    from farm.runner.loop import expect_present

    result = expect_present(_igray(f"{ICON_SCENES}/drawer.png"), "reddit", library="icons")
    assert result["present"] is True
    assert result["score"] >= 0.9


def test_expect_present_misses_cleanly():
    from farm.runner.loop import expect_present

    result = expect_present(_igray(f"{ICON_SCENES}/home.jpg"), "reddit", library="icons")
    assert result["present"] is False
    assert result["score"] == 0.0


def test_expect_absent_is_the_inverse():
    from farm.runner.loop import expect_absent

    assert expect_absent(_igray(f"{ICON_SCENES}/home.jpg"), "reddit", library="icons")["absent"] is True
    assert expect_absent(_igray(f"{ICON_SCENES}/drawer.png"), "reddit", library="icons")["absent"] is False


def test_expect_honors_region_and_library():
    from farm.runner.loop import expect_present

    drawer = _igray(f"{ICON_SCENES}/drawer.png")
    # reddit lives bottom-left; a top-right box must miss it.
    result = expect_present(drawer, "reddit", library="icons", region=(0.6, 0.0, 1.0, 0.4))
    assert result["present"] is False
    # buttons library holds accept, icons library does not.
    assert expect_present(_gray(f"{SCENES}/accept.png"), "accept")["present"] is True


class _StubTargetRecognition:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def resolve(self, target, frame):
        self.calls.append(target)
        return self.hits


def test_expect_target_text_present_and_absent():
    from farm.runner.loop import expect_target, expect_target_absent
    from farm.vision.recognition import Detection, TextTarget

    target = TextTarget("Continue")
    rec = _StubTargetRecognition([
        Detection(box=(1, 2, 3, 4), score=0.9, text="Continue", engine="maa")
    ])
    gray = np.zeros((10, 10), dtype=np.uint8)
    present = expect_target(gray, target, recognition=rec)
    assert present["present"] is True
    assert present["score"] == 0.9
    assert expect_target_absent(gray, target, recognition=rec)["absent"] is False
    empty = _StubTargetRecognition([])
    assert expect_target(gray, target, recognition=empty)["present"] is False
    assert expect_target_absent(gray, target, recognition=empty)["absent"] is True


def test_append_receipt_writes_jsonl(tmp_path):
    from farm.runner.loop import append_receipt

    path = tmp_path / "run.jsonl"
    append_receipt(path, {"step": "find", "ok": True, "score": 1.0})
    append_receipt(path, {"step": "tap", "ok": False})
    import json

    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["step"] for r in rows] == ["find", "tap"]
    assert rows[0]["score"] == 1.0
