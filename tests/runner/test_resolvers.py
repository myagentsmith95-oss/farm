"""TemplateResolver: enrolled templates as tap targets (no literals in flows)."""

import cv2
import numpy as np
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


class _StubRecognition:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def resolve(self, target, frame):
        self.calls.append((target, frame))
        return self.hits


def test_recognition_resolver_wraps_any_target_and_carries_metadata():
    from farm.runner.resolvers import RecognitionResolver
    from farm.vision.frames import FrameView
    from farm.vision.recognition import Detection, TextTarget

    hit = Detection(
        box=(100, 200, 40, 20), score=0.95, text="Continue",
        label="Continue", engine="maa", latency_ms=12.5,
    )
    rec = _StubRecognition([hit])
    view = FrameView(
        jpeg=b"", width=1920, height=1080,
        area=(0, 0, 1919, 1079), source="TEST", captured_ns=0,
    )
    gray = np.zeros((1080, 1920), dtype=np.uint8)
    resolver = RecognitionResolver(TextTarget("Continue"), rec)
    result = resolver.resolve(gray, view)
    assert result is not None
    assert result["name"] == "Continue"
    assert result["dx"] == 68
    assert result["dy"] == 432
    assert result["score"] == 0.95
    assert result["text"] == "Continue"
    assert result["label"] == "Continue"
    assert result["engine"] == "maa"
    assert result["latency_ms"] == 12.5
    assert isinstance(rec.calls[0][0], TextTarget)


def test_recognition_resolver_miss_returns_none():
    from farm.runner.resolvers import RecognitionResolver
    from farm.vision.frames import FrameView
    from farm.vision.recognition import TextTarget

    rec = _StubRecognition([])
    view = FrameView(
        jpeg=b"", width=100, height=100,
        area=(0, 0, 99, 99), source="TEST", captured_ns=0,
    )
    assert RecognitionResolver(TextTarget("x"), rec).resolve(
        np.zeros((100, 100), dtype=np.uint8), view
    ) is None


def test_recognition_resolver_prefers_view_jpeg_color_when_present():
    from farm.runner.resolvers import RecognitionResolver
    from farm.vision.frames import FrameView
    from farm.vision.recognition import TemplateTarget

    img = np.zeros((20, 30, 3), dtype=np.uint8)
    img[:, :, 2] = 200
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    view = FrameView(
        jpeg=buf.tobytes(), width=30, height=20,
        area=(0, 0, 29, 19), source="uvc", captured_ns=0,
    )
    rec = _StubRecognition([])
    RecognitionResolver(TemplateTarget("x"), rec).resolve(
        np.zeros((20, 30), dtype=np.uint8), view
    )
    frame = rec.calls[0][1]
    assert frame.bgr.shape == (20, 30, 3)
    assert int(frame.bgr[0, 0, 2]) > 150
