"""Seed corpus v3: recents with real history + empty state (close_all enrolled)."""

from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[2] / "corpus" / "seed-v3"
CLOSE_ALL = (0.45, 0.725, 0.55, 0.78)


def test_v3_manifest_lists_committed_full_frames():
    import hashlib

    from farm.vision.corpus import load_manifest

    frames = load_manifest(ROOT)
    assert len(frames) == 2
    total = 0
    for frame in frames:
        data = (ROOT / frame.file).read_bytes()
        assert data[:2] == b"\xff\xd8"
        assert (frame.width, frame.height) == (1920, 1080)
        assert hashlib.sha256(data).hexdigest() == frame.sha256
        total += len(data)
    assert total <= 1024 * 1024


def test_v3_labels_use_recents_state_with_close_all():
    from farm.vision.corpus import load_labels, load_manifest

    ids = {frame.id for frame in load_manifest(ROOT)}
    labels = load_labels(ROOT)
    assert {label.frame_id for label in labels} == ids
    assert {label.state for label in labels} == {"recents"}
    hist = next(label for label in labels if label.regions)
    assert hist.regions[0].name == "close_all"
    assert hist.coords == "full"


def test_close_all_template_scores_history_not_empty():
    from farm.vision.corpus import load_manifest
    from farm.vision.match import center_in_region, crop_region_pixels, match_template

    frames = {frame.id: frame for frame in load_manifest(ROOT)}
    hist = cv2.imread(
        str(ROOT / frames["5C63002523_recents-history-full"].file), cv2.IMREAD_GRAYSCALE
    )
    empty = cv2.imread(
        str(ROOT / frames["5C63002523_recents-empty-full"].file), cv2.IMREAD_GRAYSCALE
    )
    templ = crop_region_pixels(hist, CLOSE_ALL)
    pos = match_template(hist, templ)
    assert pos.score >= 0.99
    h, w = hist.shape
    cx, cy = pos.center
    assert center_in_region(cx, cy, CLOSE_ALL, w, h)
    neg = match_template(empty, templ)
    assert not (
        neg.score >= 0.9
        and center_in_region(*neg.center, CLOSE_ALL, *empty.shape[::-1])
    )
