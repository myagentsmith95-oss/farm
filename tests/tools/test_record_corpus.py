"""record_corpus: one fresh full frame per shot, manifest with provenance."""
import json


def _frame(captured_ns, payload=b"\xff\xd8fakejpeg"):
    from farm.contracts.frame import Frame, FrameSource

    return Frame(width=1920, height=1080, captured_ns=captured_ns,
                 source=FrameSource.UVC, data=payload,
                 area=(713, 0, 1206, 1079))


def test_record_shot_waits_for_fresh_frame(tmp_path):
    from tools.record_corpus import record_shot

    frames = [_frame(100), _frame(100), _frame(300)]
    shot = record_shot(lambda: frames.pop(0), "drawer", tmp_path,
                       after_ns=200, timeout_s=5.0)
    assert shot["captured_ns"] == 300
    assert (tmp_path / shot["file"]).read_bytes() == b"\xff\xd8fakejpeg"
    assert shot["area"] == [713, 0, 1206, 1079]


def test_record_shot_times_out_on_stale_stream(tmp_path):
    import pytest

    from farm.contracts.errors import CaptureError
    from tools.record_corpus import record_shot

    with pytest.raises(CaptureError):
        record_shot(lambda: _frame(100), "drawer", tmp_path,
                    after_ns=200, timeout_s=0.05)


def test_build_manifest_hashes_shots(tmp_path):
    from tools.record_corpus import build_manifest, record_shot

    shot = record_shot(lambda: _frame(300), "home", tmp_path, after_ns=200)
    path = build_manifest(tmp_path, [shot], name="seed-v2", source="live seat2",
                          board="5C63002523")
    doc = json.loads(path.read_text())
    assert doc["version"] == 1 and doc["name"] == "seed-v2"
    assert len(doc["frames"]) == 1
    assert doc["frames"][0]["id"] == "home"
    assert len(doc["frames"][0]["sha256"]) == 64
