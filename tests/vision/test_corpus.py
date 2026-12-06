"""Seed corpus v1: real phone frames + human labels, CI-runnable subset."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "corpus" / "seed-v1"


def test_manifest_lists_committed_frames_with_hashes():
    from farm.vision.corpus import load_manifest

    frames = load_manifest(ROOT)
    assert len(frames) == 6
    total = 0
    for frame in frames:
        data = (ROOT / frame.file).read_bytes()
        assert data[:2] == b"\xff\xd8"
        import hashlib

        assert hashlib.sha256(data).hexdigest() == frame.sha256
        total += len(data)
    assert total <= 1024 * 1024


def test_labels_reference_manifest_frames_with_valid_geometry():
    from farm.vision.corpus import load_labels, load_manifest

    ids = {frame.id for frame in load_manifest(ROOT)}
    labels = load_labels(ROOT)
    assert len(labels) == 6
    for label in labels:
        assert label.frame_id in ids
        assert label.state in ("drawer", "home")
        for region in label.regions:
            assert 0.0 <= region.x0 < region.x1 <= 1.0
            assert 0.0 <= region.y0 < region.y1 <= 1.0
            assert region.source == "eyeballed-v1"


def test_loader_joins_frames_with_labels():
    from farm.vision.corpus import load_seed_corpus

    joined = load_seed_corpus(ROOT)
    assert len(joined) == 6
    states = {label.state for _, label in joined}
    assert states == {"drawer", "home"}


def test_loader_rejects_unknown_state(tmp_path):
    import shutil

    from farm.vision.corpus import load_labels

    shutil.copytree(ROOT, tmp_path / "seed-v1")
    doc = json.loads((tmp_path / "seed-v1" / "labels.json").read_text())
    doc["labels"][0]["state"] = "settings"
    (tmp_path / "seed-v1" / "labels.json").write_text(json.dumps(doc))
    try:
        load_labels(tmp_path / "seed-v1")
    except ValueError:
        return
    raise AssertionError("unknown state must raise ValueError")
