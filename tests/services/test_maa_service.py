"""Maa service protocol v1: stdio JSON lines, engine-injected (no Maa in CI)."""

import io
import json


def _run_script(lines, engine):
    from services.maa_service import server

    stdin = io.StringIO("".join(lines))
    stdout = io.StringIO()
    server.serve(stdin, stdout, engine)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


class FakeEngine:
    name = "fake"
    capabilities = ("template", "ocr", "and")

    def __init__(self):
        self.calls = []

    def recognize(self, kind, image_b64, params):
        self.calls.append((kind, params))
        if kind == "ocr":
            return [
                {
                    "box": [10, 20, 100, 30],
                    "score": 0.99,
                    "text": "Continue",
                }
            ]
        if kind == "bad":
            raise ValueError("unsupported kind")
        return [{"box": [44, 708, 44, 48], "score": 0.999}]


def test_ping_round_trip():
    replies = _run_script(['{"id": 1, "op": "ping"}\n'], FakeEngine())
    assert replies == [{"id": 1, "ok": True}]


def test_hello_reports_protocol_engine_and_capabilities():
    replies = _run_script(['{"id": 2, "op": "hello"}\n'], FakeEngine())
    assert replies[0]["id"] == 2
    assert replies[0]["ok"] is True
    assert replies[0]["protocol"] == 1
    assert replies[0]["engine"] == "fake"
    assert replies[0]["capabilities"] == ["template", "ocr", "and"]


def test_recognize_kind_params_returns_detections():
    replies = _run_script(
        [
            '{"id": 3, "op": "recognize", "kind": "ocr", '
            '"image_b64": "e30=", "params": {"expected": ["Continue"]}}\n'
        ],
        FakeEngine(),
    )
    assert replies[0]["id"] == 3
    assert replies[0]["ok"] is True
    assert replies[0]["detections"][0]["text"] == "Continue"
    assert replies[0]["detections"][0]["score"] == 0.99


def test_legacy_template_fields_map_to_template_kind():
    engine = FakeEngine()
    replies = _run_script(
        [
            '{"id": 4, "op": "recognize", "image_b64": "e30=", '
            '"template": "reddit", "threshold": 0.9}\n'
        ],
        engine,
    )
    assert replies[0]["ok"] is True
    assert replies[0]["detections"][0]["score"] == 0.999
    assert engine.calls == [("template", {"template": "reddit", "threshold": 0.9})]


def test_engine_exception_becomes_structured_error():
    replies = _run_script(
        [
            '{"id": 5, "op": "recognize", "kind": "bad", '
            '"image_b64": "e30=", "params": {}}\n',
            '{"id": 6, "op": "ping"}\n',
        ],
        FakeEngine(),
    )
    assert replies[0]["ok"] is False
    assert "unsupported kind" in replies[0]["error"]
    assert replies[1] == {"id": 6, "ok": True}


def test_malformed_line_errors_without_dying():
    engine = FakeEngine()
    replies = _run_script(["not json\n", '{"id": 7, "op": "ping"}\n'], engine)
    assert replies[0]["id"] is None
    assert replies[0]["ok"] is False
    assert replies[1] == {"id": 7, "ok": True}
    assert engine.calls == []


def test_unknown_op_errors():
    replies = _run_script(['{"id": 8, "op": "click"}\n'], FakeEngine())
    assert replies[0]["ok"] is False


def test_recognize_rejects_non_object_params():
    replies = _run_script(
        [
            '{"id": 9, "op": "recognize", "kind": "ocr", '
            '"image_b64": "e30=", "params": [1, 2]}\n'
        ],
        FakeEngine(),
    )
    assert replies[0]["ok"] is False
    assert "params" in replies[0]["error"]


def test_recognize_rejects_missing_image():
    replies = _run_script(
        ['{"id": 10, "op": "recognize", "kind": "ocr", "params": {}}\n'],
        FakeEngine(),
    )
    assert replies[0]["ok"] is False


def test_serve_survives_blank_lines():
    replies = _run_script(["\n", "   \n", '{"id": 11, "op": "ping"}\n'], FakeEngine())
    assert replies == [{"id": 11, "ok": True}]
