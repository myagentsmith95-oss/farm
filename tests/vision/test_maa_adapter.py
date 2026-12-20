"""Maa adapter behind Recognition: target mapping, filtering, protocol errors."""

import sys

import cv2
import numpy as np
import pytest

from farm.vision.frames import FrameView
from farm.vision.maa_adapter import MaaProcessEngine, _StdioClient
from farm.vision.recognition import (
    AllOfTarget,
    AnyOfTarget,
    ColorTarget,
    Detection,
    FeatureTarget,
    FrameImage,
    Recognition,
    RecognitionError,
    RecognitionUnavailable,
    TemplateTarget,
    TextTarget,
    UnsupportedTarget,
)


def _gray(shape=(1080, 1920)) -> np.ndarray:
    return np.zeros(shape, dtype=np.uint8)


def _frame(shape=(1080, 1920)) -> FrameImage:
    img = _gray(shape)
    h, w = img.shape
    view = FrameView(
        jpeg=b"",
        width=w,
        height=h,
        area=(0, 0, w - 1, h - 1),
        source="TEST",
        captured_ns=0,
    )
    return FrameImage.from_gray(img, view)


class FakeClient:
    def __init__(
        self,
        capabilities=("template", "ocr", "feature", "color", "and", "or"),
        hello_protocol: int = 1,
        recognize_reply=None,
    ) -> None:
        self.capabilities = list(capabilities)
        self.hello_protocol = hello_protocol
        self.recognize_reply = recognize_reply
        self.requests: list[dict] = []
        self.closed = False

    def request(self, payload: dict) -> dict:
        self.requests.append(payload)
        op = payload.get("op")
        if op == "hello":
            return {
                "ok": True,
                "protocol": self.hello_protocol,
                "engine": "maa",
                "capabilities": self.capabilities,
            }
        if op == "recognize":
            if self.recognize_reply is not None:
                return self.recognize_reply
            return {
                "ok": True,
                "detections": [
                    {"box": [910, 375, 98, 22], "score": 0.99, "text": "East London"},
                    {"box": [880, 420, 160, 24], "score": 0.98, "text": "Camera"},
                ],
            }
        return {"ok": False, "error": "unknown op"}

    def close(self) -> None:
        self.closed = True


def _engine(client: FakeClient) -> MaaProcessEngine:
    return MaaProcessEngine(command=("unused",), client=client)


def test_text_target_maps_to_ocr_roi_and_filters():
    client = FakeClient()
    engine = _engine(client)
    hits = engine.resolve(
        TextTarget("east london", region=(0.5, 0.0, 1.0, 0.5)),
        _frame(),
    )
    assert len(hits) == 1
    hit = hits[0]
    assert isinstance(hit, Detection)
    assert hit.text == "East London"
    assert hit.box == (910.0, 375.0, 98.0, 22.0)
    assert hit.engine == "maa"
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert reco["kind"] == "ocr"
    assert reco["params"]["expected"] == []
    assert reco["params"]["threshold"] == 0.3
    assert reco["params"]["roi"] == [960, 0, 960, 540]
    assert "model" not in reco["params"]


def test_text_target_explicit_model_maps_to_ocr_and_filters_cyrillic():
    client = FakeClient(
        recognize_reply={
            "ok": True,
            "detections": [
                {"box": [10, 20, 80, 24], "score": 0.99, "text": "Фильтры"}
            ],
        }
    )
    hits = _engine(client).resolve(TextTarget("фильтры", model="ru"), _frame())
    assert len(hits) == 1
    assert hits[0].text == "Фильтры"
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert reco["params"]["model"] == "ru"


def test_text_target_cyrillic_query_auto_routes_to_ru_model():
    client = FakeClient(
        recognize_reply={
            "ok": True,
            "detections": [
                {"box": [10, 20, 130, 24], "score": 0.98, "text": "Только туда"}
            ],
        }
    )
    hits = _engine(client).resolve(TextTarget("только туда"), _frame())
    assert len(hits) == 1
    assert hits[0].text == "Только туда"
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert reco["params"]["model"] == "ru"


def test_text_target_latin_query_omits_model_param():
    client = FakeClient()
    _engine(client).resolve(TextTarget("Camera"), _frame())
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert "model" not in reco["params"]


def test_cyrillic_text_target_inside_composite_passes_model():
    client = FakeClient(
        recognize_reply={
            "ok": True,
            "detections": [{"box": [1, 2, 3, 4], "score": 1.0}],
        }
    )
    target = AnyOfTarget((TextTarget("Прямые"), TextTarget("Direct")))
    _engine(client).resolve(target, _frame())
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    children = reco["params"]["any_of"]
    assert children[0]["model"] == "ru"
    assert "model" not in children[1]


def test_text_target_modes_exact_and_regex():
    client = FakeClient()
    engine = _engine(client)
    assert len(engine.resolve(TextTarget("Camera", mode="exact"), _frame())) == 1
    assert meets_engine(engine, TextTarget("camera$", mode="regex")) == 1
    assert meets_engine(engine, TextTarget("East", mode="exact")) == 0


def meets_engine(engine, target):
    return len(engine.resolve(target, _frame()))


def test_feature_target_maps_params():
    client = FakeClient(
        recognize_reply={
            "ok": True,
            "detections": [{"box": [10, 20, 30, 40], "score": 0.0}],
        }
    )
    engine = _engine(client)
    hits = engine.resolve(
        FeatureTarget(template="region.png", detector="ORB", count=5, ratio=0.7),
        _frame(),
    )
    assert len(hits) == 1
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert reco["kind"] == "feature"
    assert reco["params"]["template"] == ["region.png"]
    assert reco["params"]["detector"] == "ORB"
    assert reco["params"]["count"] == 5
    assert reco["params"]["ratio"] == 0.7


def test_color_target_maps_params():
    client = FakeClient(
        recognize_reply={
            "ok": True,
            "detections": [{"box": [714, 0, 493, 1080], "score": 0.0}],
        }
    )
    engine = _engine(client)
    hits = engine.resolve(
        ColorTarget(
            lower=((0, 80, 80),),
            upper=((25, 255, 255),),
            method=40,
            count=2,
            connected=True,
        ),
        _frame(),
    )
    assert len(hits) == 1
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert reco["kind"] == "color"
    assert reco["params"]["lower"] == [[0, 80, 80]]
    assert reco["params"]["upper"] == [[25, 255, 255]]
    assert reco["params"]["method"] == 40
    assert reco["params"]["count"] == 2
    assert reco["params"]["connected"] is True


def test_anyof_builds_or_inline_children():
    client = FakeClient(
        recognize_reply={
            "ok": True,
            "detections": [{"box": [1, 2, 3, 4], "score": 1.0}],
        }
    )
    engine = _engine(client)
    target = AnyOfTarget(
        (
            TextTarget("Continue"),
            ColorTarget(lower=((0, 0, 0),), upper=((10, 10, 10),)),
        )
    )
    engine.resolve(target, _frame())
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert reco["kind"] == "or"
    children = reco["params"]["any_of"]
    assert [c["recognition"] for c in children] == ["OCR", "ColorMatch"]
    assert children[0]["expected"] == [".*Continue.*"]


def test_allof_builds_and_inline_children():
    client = FakeClient(
        recognize_reply={
            "ok": True,
            "detections": [{"box": [1, 2, 3, 4], "score": 1.0}],
        }
    )
    engine = _engine(client)
    target = AllOfTarget(
        (FeatureTarget("icon.png"), TextTarget("OK", mode="exact")),
        box_index=1,
    )
    engine.resolve(target, _frame())
    reco = [r for r in client.requests if r["op"] == "recognize"][0]
    assert reco["kind"] == "and"
    assert reco["params"]["box_index"] == 1
    assert [c["recognition"] for c in reco["params"]["all_of"]] == [
        "FeatureMatch",
        "OCR",
    ]


def test_protocol_mismatch_raises_unavailable():
    client = FakeClient(hello_protocol=0)
    with pytest.raises(RecognitionUnavailable):
        _engine(client).resolve(TextTarget("x"), _frame())


def test_engine_error_response_raises_recognition_error():
    client = FakeClient(recognize_reply={"ok": False, "error": "engine: bad"})
    with pytest.raises(RecognitionError, match="bad"):
        _engine(client).resolve(TextTarget("x"), _frame())


def test_missing_capability_raises_unsupported_target():
    client = FakeClient(capabilities=("template",))
    with pytest.raises(UnsupportedTarget):
        _engine(client).resolve(TextTarget("x"), _frame())


def test_recognition_routes_template_local_and_text_remote():
    client = FakeClient()
    remote = _engine(client)
    rec = Recognition(remote_engine=remote)
    scene = cv2.imread(
        "tests/vision/fixtures/icons/scenes/drawer.png", cv2.IMREAD_GRAYSCALE
    )
    view = FrameView(
        jpeg=b"",
        width=scene.shape[1],
        height=scene.shape[0],
        area=(0, 0, scene.shape[1] - 1, scene.shape[0] - 1),
        source="TEST",
        captured_ns=0,
    )
    local_hits = rec.resolve(
        TemplateTarget("facebook", library="icons"), FrameImage.from_gray(scene, view)
    )
    assert local_hits and local_hits[0].engine == "opencv-template"
    assert not any(r["op"] == "recognize" for r in client.requests)
    remote_hits = rec.resolve(TextTarget("east london"), _frame())
    assert remote_hits and remote_hits[0].engine == "maa"
    health = rec.health()
    assert health.available is True
    assert "opencv-template+maa" == health.engine


def test_health_reports_unavailable_on_hello_failure():
    class DeadClient(FakeClient):
        def request(self, payload):
            raise RecognitionUnavailable("process down")

    health = _engine(DeadClient()).health()
    assert health.available is False
    assert "process down" in health.detail


def test_stdio_client_round_trip_and_timeout():
    script = (
        "import json,sys,time\n"
        "for line in sys.stdin:\n"
        "    m=json.loads(line)\n"
        "    if m.get('op')=='slow': time.sleep(2); continue\n"
        "    print(json.dumps({'id': m.get('id'), 'ok': True}), flush=True)\n"
    )
    client = _StdioClient(command=(sys.executable, "-u", "-c", script), timeout_s=0.5)
    try:
        reply = client.request({"op": "ping"})
        assert reply == {"id": 1, "ok": True}
        with pytest.raises(RecognitionUnavailable):
            client.request({"op": "slow"})
    finally:
        client.close()
