"""TemplateResolver: enrolled templates as tap targets (no literals in flows)."""

import cv2
import pytest

ICON_SCENES = "tests/vision/fixtures/icons/scenes"


def _igray(path):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    assert img is not None, path
    return img


def _view_for(shape):
    from farm.vision.frames import FrameView

    h, w = shape[:2]
    return FrameView(
        jpeg=b"", width=w, height=h,
        area=(0, 0, w - 1, h - 1),
        source="TEST", captured_ns=0,
    )


def test_finds_icon_center_in_display_px():
    from farm.runner.resolvers import TemplateResolver

    frame = _igray(f"{ICON_SCENES}/drawer.png")
    hit = TemplateResolver("reddit", library="icons").resolve(frame, _view_for(frame.shape))
    assert hit is not None
    assert hit["score"] >= 0.9
    h, w = frame.shape[:2]
    assert abs(hit["dx"] - 65 / 494 * 1080) < 60
    assert abs(hit["dy"] - 731 / 1080 * 2220) < 60


def test_misses_cleanly():
    from farm.runner.resolvers import TemplateResolver

    frame = _igray(f"{ICON_SCENES}/home.jpg")
    assert (
        TemplateResolver("reddit", library="icons").resolve(frame, _view_for(frame.shape))
        is None
    )


def test_rejects_unknown_library():
    from farm.runner.resolvers import TemplateResolver

    frame = _igray(f"{ICON_SCENES}/drawer.png")
    with pytest.raises(ValueError, match="library"):
        TemplateResolver("reddit", library="emojis").resolve(frame, _view_for(frame.shape))
