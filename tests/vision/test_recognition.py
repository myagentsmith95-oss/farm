"""Recognition deep module: targets, detections, frame images, adapter seam."""

import cv2
import numpy as np
import pytest

from farm.vision.frames import FrameView
from farm.vision.recognition import (
    Detection,
    FrameImage,
    Recognition,
    RecognitionHealth,
    TemplateTarget,
)

SCENES = "tests/vision/fixtures/icons/scenes"


def _gray(path: str) -> np.ndarray:
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    assert img is not None, path
    return img


def _view_for(shape) -> FrameView:
    h, w = shape[:2]
    return FrameView(
        jpeg=b"",
        width=w,
        height=h,
        area=(0, 0, w - 1, h - 1),
        source="TEST",
        captured_ns=0,
    )


def test_template_target_finds_icon_and_reports_detection():
    drawer = _gray(f"{SCENES}/drawer.png")
    view = _view_for(drawer.shape)
    frame = FrameImage.from_gray(drawer, view)
    detections = Recognition().resolve(TemplateTarget("reddit", library="icons"), frame)
    assert len(detections) == 1
    hit = detections[0]
    assert hit.score >= 0.9
    assert hit.engine == "opencv-template"
    assert hit.latency_ms >= 0.0
    assert hit.label == "reddit"
    dx, dy = hit.center_display(view)
    assert 0 <= dx <= 1080
    assert 0 <= dy <= 2220


def test_template_target_clean_miss_returns_empty_list():
    home = _gray(f"{SCENES}/home.jpg")
    frame = FrameImage.from_gray(home, _view_for(home.shape))
    assert Recognition().resolve(TemplateTarget("reddit", library="icons"), frame) == []


def test_unknown_library_raises_value_error():
    scene = _gray(f"{SCENES}/drawer.png")
    frame = FrameImage.from_gray(scene, _view_for(scene.shape))
    with pytest.raises(ValueError):
        Recognition().resolve(TemplateTarget("reddit", library="emojis"), frame)


def test_unknown_icon_raises_value_error():
    scene = _gray(f"{SCENES}/drawer.png")
    frame = FrameImage.from_gray(scene, _view_for(scene.shape))
    with pytest.raises(ValueError, match="no enrolled icon"):
        Recognition().resolve(TemplateTarget("tiktok", library="icons"), frame)


def test_frame_image_from_view_decodes_bgr_and_gray():
    img = np.zeros((20, 30, 3), dtype=np.uint8)
    img[:, :, 2] = 200
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    view = FrameView(
        jpeg=buf.tobytes(),
        width=30,
        height=20,
        area=(0, 0, 29, 19),
        source="uvc",
        captured_ns=0,
    )
    frame = FrameImage.from_view(view)
    assert frame.view == view
    assert frame.bgr.shape == (20, 30, 3)
    assert frame.gray.shape == (20, 30)


def test_frame_image_decode_failure_is_explicit():
    view = FrameView(
        jpeg=b"not a jpeg",
        width=10,
        height=10,
        area=(0, 0, 9, 9),
        source="uvc",
        captured_ns=0,
    )
    with pytest.raises(ValueError, match="decode"):
        FrameImage.from_view(view)


def test_detection_center_display_maps_through_view_area():
    view = FrameView(
        jpeg=b"",
        width=1920,
        height=1080,
        area=(713, 0, 1206, 1079),
        source="uvc",
        captured_ns=0,
    )
    det = Detection(box=(910.5, 490.0, 99.0, 100.0), score=0.9)
    dx, dy = det.center_display(view)
    assert dx == pytest.approx(540, abs=2)
    assert dy == pytest.approx(1110, abs=2)


def test_engine_seam_accepts_injected_engine():
    class FakeEngine:
        name = "fake"

        def __init__(self):
            self.calls = []

        def resolve(self, target, frame):
            self.calls.append(target)
            return [Detection(box=(1, 2, 3, 4), score=0.5, engine="fake")]

        def health(self):
            return RecognitionHealth(available=True, engine="fake", detail="ok")

    engine = FakeEngine()
    scene = _gray(f"{SCENES}/drawer.png")
    frame = FrameImage.from_gray(scene, _view_for(scene.shape))
    rec = Recognition(engine=engine)
    hits = rec.resolve(TemplateTarget("x"), frame)
    assert hits[0].engine == "fake"
    assert len(engine.calls) == 1
    assert rec.health().available is True
    assert rec.health().engine == "fake"


def test_default_health_reports_available():
    health = Recognition().health()
    assert health.available is True
    assert health.engine == "opencv-template"


def test_frame_image_from_gray_or_view_prefers_color_jpeg():
    img = np.zeros((20, 30, 3), dtype=np.uint8)
    img[:, :, 2] = 210
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    view = FrameView(
        jpeg=buf.tobytes(),
        width=30,
        height=20,
        area=(0, 0, 29, 19),
        source="uvc",
        captured_ns=0,
    )
    gray = np.zeros((20, 30), dtype=np.uint8)
    frame = FrameImage.from_gray_or_view(gray, view)
    assert frame.bgr.shape == (20, 30, 3)
    assert int(frame.bgr[0, 0, 2]) > 150
    plain = FrameImage.from_gray_or_view(gray)
    assert plain.view is None
    assert plain.gray.shape == (20, 30)


def test_recognition_close_closes_remote_and_local_engines():
    class CloseEngine:
        name = "closeable"

        def __init__(self) -> None:
            self.closed = False

        def resolve(self, target, frame):
            return []

        def health(self):
            return RecognitionHealth(available=True, engine="closeable")

        def close(self) -> None:
            self.closed = True

    local, remote = CloseEngine(), CloseEngine()
    rec = Recognition(engine=local, remote_engine=remote)
    rec.close()
    assert local.closed is True
    assert remote.closed is True
    Recognition().close()  # local default engine has no close, still safe
