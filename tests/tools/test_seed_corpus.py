"""seed_corpus: byte-for-byte copies plus a hashed manifest."""
import json


def test_seed_build_copies_and_hashes(tmp_path):
    import cv2
    import numpy as np

    from tools.seed_corpus import build, jpeg_size

    run = tmp_path / "run"
    dev = run / "device-BOARD1--card-534d-2109-pci-x"
    dev.mkdir(parents=True)
    img = np.full((8, 6, 3), 9, dtype=np.uint8)
    _, buf = cv2.imencode(".jpg", img)
    (dev / "01-current.jpg").write_bytes(buf.tobytes())
    (run / "manifest.json").write_text(json.dumps({"mapping": {"BOARD1": "pci-x"}}))
    out = build(run, tmp_path / "seed-v1")
    doc = json.loads(out.read_text())
    assert doc["version"] == 1 and len(doc["frames"]) == 1
    frame = doc["frames"][0]
    assert frame["id"] == "BOARD1_01-current"
    copied = tmp_path / "seed-v1" / frame["file"]
    assert copied.read_bytes() == buf.tobytes()
    assert (frame["width"], frame["height"]) == (6, 8)
    assert jpeg_size(buf.tobytes()) == (6, 8)
