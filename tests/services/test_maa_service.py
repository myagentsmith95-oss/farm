"""Maa service protocol: stdio JSON lines, engine-injected (no Maa in CI)."""

import io
import json


def _run_script(lines, engine):
    from services.maa_service import server

    stdin = io.StringIO("".join(lines))
    stdout = io.StringIO()
    server.serve(stdin, stdout, engine)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


class FakeEngine:
    def __init__(self):
        self.calls = []

    def recognize(self, image_b64, template, threshold):
        self.calls.append((template, threshold))
        return [{"box": [44, 708, 44, 48], "score": 0.999}]


def test_ping_round_trip():
    replies = _run_script(['{"id": 1, "op": "ping"}\n'], FakeEngine())
    assert replies == [{"id": 1, "ok": True}]


def test_recognize_returns_boxes():
    replies = _run_script(
        ['{"id": 2, "op": "recognize", "image_b64": "e30=", "template": "reddit", "threshold": 0.9}\n'],
        FakeEngine(),
    )
    assert replies[0]["id"] == 2
    assert replies[0]["detections"][0]["score"] == 0.999


def test_malformed_line_errors_without_dying():
    engine = FakeEngine()
    replies = _run_script(['not json\n', '{"id": 3, "op": "ping"}\n'], engine)
    assert replies[0]["id"] is None
    assert replies[0]["ok"] is False
    assert replies[1] == {"id": 3, "ok": True}
    assert engine.calls == []


def test_unknown_op_errors():
    replies = _run_script(['{"id": 4, "op": "click"}\n'], FakeEngine())
    assert replies[0]["ok"] is False
