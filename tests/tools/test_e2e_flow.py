"""End-to-end app flow tool: drawer -> find icon -> tap -> verify -> home."""

import cv2
import numpy as np

from farm.contracts.actions import Swipe, Tap
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection
from tools import e2e_flow


def _jpeg_view(img: np.ndarray) -> FrameView:
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    h, w = img.shape[:2]
    return FrameView(
        jpeg=buf.tobytes(),
        width=w,
        height=h,
        area=(0, 0, w - 1, h - 1),
        source="uvc",
        captured_ns=0,
    )


class FakeBackend:
    def __init__(self) -> None:
        self.actions: list[object] = []
        self.closed = False

    def handshake(self) -> None:
        pass

    def sync_resolution(self) -> None:
        pass

    def perform(self, action) -> None:
        self.actions.append(action)

    def close(self) -> None:
        self.closed = True


def _drawer_scene():
    return cv2.imread(
        "tests/vision/fixtures/icons/scenes/drawer.png", cv2.IMREAD_GRAYSCALE
    )


def test_wait_until_visible_retries_until_target_appears():
    drawer = _drawer_scene()
    blank = np.zeros(drawer.shape, dtype=np.uint8)
    frames = [_jpeg_view(blank), _jpeg_view(blank), _jpeg_view(drawer)]
    sleeps = []
    assert (
        e2e_flow.wait_until_visible(
            lambda url, seat: frames.pop(0),
            "http://x",
            "seat1",
            "facebook",
            attempts=5,
            poll_s=0.1,
            sleep=sleeps.append,
        )
        is True
    )
    assert len(sleeps) == 2


def test_wait_until_visible_gives_up_after_attempts():
    blank = np.zeros((1080, 494), dtype=np.uint8)
    sleeps = []
    assert (
        e2e_flow.wait_until_visible(
            lambda url, seat: _jpeg_view(blank),
            "http://x",
            "seat1",
            "facebook",
            attempts=3,
            poll_s=0.1,
            sleep=sleeps.append,
        )
        is False
    )
    assert len(sleeps) == 2


def test_flow_finds_taps_verifies_and_parks_home(tmp_path, capsys):
    drawer = _drawer_scene()
    after = np.full(drawer.shape, 255, dtype=np.uint8)
    frames = [_jpeg_view(drawer), _jpeg_view(drawer), _jpeg_view(after)]
    backend = FakeBackend()
    log = tmp_path / "e2e.jsonl"

    code = e2e_flow.main(
        ["--seat", "seat1", "--app", "facebook", "--log", str(log)],
        fetch=lambda url, seat: frames.pop(0),
        open_backend=lambda seat: backend,
        sleep=lambda s: None,
    )
    assert code == 0
    assert [type(a) for a in backend.actions] == [Tap, Swipe, Tap, Tap]
    assert log.is_file()
    text = log.read_text()
    assert '"ok": true' in text
    assert '"facebook"' in text or "score" in text
    out = capsys.readouterr().out
    assert '"ok": true' in out
    assert backend.closed is True


def test_flow_miss_does_not_tap_target_and_still_parks(tmp_path):
    blank = np.zeros((1080, 494), dtype=np.uint8)
    backend = FakeBackend()
    log = tmp_path / "e2e.jsonl"

    code = e2e_flow.main(
        ["--seat", "seat1", "--app", "facebook", "--log", str(log)],
        fetch=lambda url, seat: _jpeg_view(blank),
        open_backend=lambda seat: backend,
        sleep=lambda s: None,
    )
    assert code == 1
    # home tap, drawer swipe, then park home — no blind icon tap
    assert [type(a) for a in backend.actions] == [Tap, Swipe, Tap]
    assert backend.closed is True
    assert '"ok": false' in log.read_text()


class FakeRecognition:
    def __init__(self, text="Camera") -> None:
        self.text = text
        self.targets = []
        self.frames = []
        self.closed = False

    def resolve(self, target, frame):
        self.targets.append(target)
        self.frames.append(frame)
        return [
            Detection(
                box=(100, 200, 40, 20),
                score=0.99,
                text=self.text,
                label=self.text,
                engine="maa",
                latency_ms=7.5,
            )
        ]

    def close(self) -> None:
        self.closed = True


def test_text_flow_uses_recognition_metadata_and_closes(tmp_path, capsys):
    home = cv2.imread(
        "tests/vision/fixtures/icons/scenes/home.jpg", cv2.IMREAD_GRAYSCALE
    )
    after = np.full(home.shape, 255, dtype=np.uint8)
    frames = [_jpeg_view(home), _jpeg_view(home), _jpeg_view(after)]
    backend = FakeBackend()
    recognition = FakeRecognition()
    log = tmp_path / "text.jsonl"

    code = e2e_flow.main(
        ["--seat", "seat1", "--text", "Camera", "--log", str(log)],
        fetch=lambda url, seat: frames.pop(0),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        sleep=lambda s: None,
    )
    assert code == 0
    # home, target tap, park home — no drawer swipe for text flow
    assert [type(a) for a in backend.actions] == [Tap, Tap, Tap]
    assert recognition.closed is True
    assert type(recognition.targets[0]).__name__ == "TextTarget"
    # color frame reaches recognition (JPEG path), not gray-only zeros
    assert recognition.frames[0].bgr.shape == (home.shape[0], home.shape[1], 3)
    text = log.read_text()
    assert '"engine": "maa"' in text
    assert '"text": "Camera"' in text
    assert '"latency_ms": 7.5' in text
    assert backend.closed is True
    assert '"ok": true' in capsys.readouterr().out
