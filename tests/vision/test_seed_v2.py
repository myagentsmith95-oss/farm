"""Seed corpus v2: full 1920x1080 frames with area, live dev-seat session."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "corpus" / "seed-v2"


def test_v2_manifest_lists_committed_full_frames():
    from farm.vision.corpus import load_manifest

    frames = load_manifest(ROOT)
    assert len(frames) == 3
    total = 0
    for frame in frames:
        data = (ROOT / frame.file).read_bytes()
        assert data[:2] == b"\xff\xd8"
        assert (frame.width, frame.height) == (1920, 1080)
        import hashlib

        assert hashlib.sha256(data).hexdigest() == frame.sha256
        total += len(data)
    assert total <= 1024 * 1024


def test_v2_labels_are_full_frame_with_onboarding_state():
    from farm.vision.corpus import load_labels, load_manifest

    ids = {frame.id for frame in load_manifest(ROOT)}
    labels = load_labels(ROOT)
    assert {label.frame_id for label in labels} == ids
    assert {label.state for label in labels} == {"home", "drawer", "onboarding"}
    for label in labels:
        assert label.coords == "full"
        for region in label.regions:
            assert 0.0 <= region.x0 < region.x1 <= 1.0
            assert 0.0 <= region.y0 < region.y1 <= 1.0
            assert region.coords == "full"
            assert region.source == "eyeballed-v1"


def test_v1_labels_default_to_crop_coords():
    from farm.vision.corpus import load_labels

    root = Path(__file__).resolve().parents[2] / "corpus" / "seed-v1"
    for label in load_labels(root):
        assert label.coords == "crop"
        assert all(region.coords == "crop" for region in label.regions)


def test_loader_rejects_unknown_coords(tmp_path):
    import shutil

    from farm.vision.corpus import load_labels

    shutil.copytree(ROOT, tmp_path / "seed-v2")
    doc = json.loads((tmp_path / "seed-v2" / "labels.json").read_text())
    doc["labels"][0]["regions"][0]["coords"] = "fisheye"
    (tmp_path / "seed-v2" / "labels.json").write_text(json.dumps(doc))
    try:
        load_labels(tmp_path / "seed-v2")
    except ValueError:
        return
    raise AssertionError("unknown coords must raise ValueError")
