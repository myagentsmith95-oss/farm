"""run_flow: sequenced find-tap-verify that refuses blind steps."""

import cv2
import numpy as np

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


class _Stub:
    """Resolver stub: queued display points (None = miss)."""

    def __init__(self, points):
        self.points = list(points)

    def resolve(self, frame_gray, view):
        if not self.points:
            return None
        point = self.points.pop(0)
        if point is None:
            return None
        return {"dx": float(point[0]), "dy": float(point[1]), "score": 1.0}


def _blank(shape=(200, 350)):
    return np.full(shape, 255, dtype=np.uint8)


def test_happy_path_two_steps_with_receipts(tmp_path):
    from farm.runner.navigate import Step, run_flow

    drawer, home = _igray(f"{ICON_SCENES}/drawer.png"), _igray(f"{ICON_SCENES}/home.jpg")
    white = _blank(home.shape)
    frames = [(drawer, _view_for(drawer.shape)), (home, _view_for(home.shape)),
              (home, _view_for(home.shape)), (white, _view_for(white.shape))]
    taps = []
    result = run_flow(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        steps=[Step(resolver=_Stub([(10, 20)])),
               Step(resolver=_Stub([(30, 40)]))],
        sleep=lambda s: None,
        log_path=tmp_path / "run.jsonl",
    )
    assert result["ok"] is True
    assert result["failed_step"] is None
    assert len(taps) == 2
    assert [r["ok"] for r in result["receipts"]] == [True, True]
    import json

    rows = [json.loads(line) for line in (tmp_path / "run.jsonl").read_text().splitlines()]
    assert len(rows) == 2 and all(r["ok"] for r in rows)


def test_flow_receipt_carries_detection_metadata(tmp_path):
    from farm.runner.navigate import Step, run_flow

    class MetaStub:
        def resolve(self, frame_gray, view):
            return {
                "dx": 10.0, "dy": 20.0, "score": 0.93,
                "name": "Continue", "text": "Continue",
                "label": "Continue", "engine": "maa", "latency_ms": 42.0,
            }

    drawer = _igray(f"{ICON_SCENES}/drawer.png")
    white = _blank(drawer.shape)
    frames = [
        (drawer, _view_for(drawer.shape)), (white, _view_for(white.shape)),
        (white, _view_for(white.shape)),
    ]
    taps_seen = []
    result = run_flow(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: taps_seen.append((dx, dy)),
        steps=[Step(resolver=MetaStub())],
        sleep=lambda s: None,
        log_path=tmp_path / "meta.jsonl",
    )
    assert result["ok"] is True
    receipt = result["receipts"][0]
    assert receipt["engine"] == "maa"
    assert receipt["text"] == "Continue"
    assert receipt["label"] == "Continue"
    assert receipt["latency_ms"] == 42.0
    assert receipt["name"] == "Continue"
    assert receipt["score"] == 0.93


def test_flow_stops_at_first_miss_without_tapping():
    from farm.runner.navigate import Step, run_flow

    drawer = _igray(f"{ICON_SCENES}/drawer.png")
    blank = _blank(drawer.shape)
    frames = [(drawer, _view_for(drawer.shape)), (blank, _view_for(blank.shape)),
              (blank, _view_for(blank.shape))]
    taps = []
    result = run_flow(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        steps=[Step(resolver=_Stub([(10, 20)])), Step(resolver=_Stub([None]))],
        sleep=lambda s: None,
    )
    assert result["ok"] is False
    assert result["failed_step"] == 1
    assert len(taps) == 1


def test_flow_retries_unchanged_screen_then_succeeds():
    from farm.runner.navigate import Step, run_flow

    drawer, home = _igray(f"{ICON_SCENES}/drawer.png"), _igray(f"{ICON_SCENES}/home.jpg")
    frames = [(drawer, _view_for(drawer.shape)), (drawer, _view_for(drawer.shape)),
              (drawer, _view_for(drawer.shape)), (home, _view_for(home.shape))]
    taps = []
    result = run_flow(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        steps=[Step(resolver=_Stub([(10, 20), (10, 20)]), tries=2)],
        sleep=lambda s: None,
    )
    assert result["ok"] is True
    assert result["receipts"][0]["tries"] == 2
    assert len(taps) == 2


def test_visible_expectation_uses_second_target():
    from farm.runner.navigate import Step, run_flow
    from farm.runner.resolvers import TemplateResolver

    white, drawer = _blank(), _igray(f"{ICON_SCENES}/drawer.png")
    frames = [(white, _view_for(white.shape)), (drawer, _view_for(drawer.shape))]
    taps = []
    result = run_flow(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        steps=[Step(resolver=_Stub([(5, 5)]), expect="visible",
                    want=TemplateResolver("reddit", library="icons"))],
        sleep=lambda s: None,
    )
    assert result["ok"] is True


def test_gone_expectation_fails_when_target_lingers():
    from farm.runner.navigate import Step, run_flow
    from farm.runner.resolvers import TemplateResolver

    drawer = _igray(f"{ICON_SCENES}/drawer.png")
    frames = [(drawer, _view_for(drawer.shape)) for _ in range(4)]
    result = run_flow(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: None,
        steps=[Step(resolver=_Stub([(5, 5)]), expect="gone",
                    want=TemplateResolver("reddit", library="icons"))],
        sleep=lambda s: None,
    )
    assert result["ok"] is False


def test_template_step_end_to_end_on_fixtures():
    from farm.runner.navigate import Step, run_flow
    from farm.runner.resolvers import TemplateResolver

    drawer, home = _igray(f"{ICON_SCENES}/drawer.png"), _igray(f"{ICON_SCENES}/home.jpg")
    frames = [(drawer, _view_for(drawer.shape)), (home, _view_for(home.shape))]
    taps = []
    result = run_flow(
        fetch=lambda: frames.pop(0),
        tap_display=lambda dx, dy: taps.append((dx, dy)),
        steps=[Step(resolver=TemplateResolver("reddit", library="icons"))],
        sleep=lambda s: None,
    )
    assert result["ok"] is True
    h, w = drawer.shape[:2]
    import pytest

    assert taps[0][0] == pytest.approx(65 / 494 * 1080, abs=60.0)
