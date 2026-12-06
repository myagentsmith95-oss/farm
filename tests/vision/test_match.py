"""Matcher MVP: synthetic pins + corpus-scored chrome_icon (seed-v1)."""

from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2] / "corpus" / "seed-v1" / "images"
CHROME = (0.42, 0.28, 0.58, 0.38)  # seat-2 drawer chrome_icon (labels.json)


def _gray(path):
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    assert img is not None
    return img


def test_synthetic_square_found_exactly():
    from farm.vision.match import match_template

    frame = np.zeros((100, 100), dtype=np.uint8)
    frame[30:50, 40:60] = 255
    frame[36:44, 46:54] = 128  # break uniformity: CCOEFF needs variance
    templ = frame[30:50, 40:60].copy()
    m = match_template(frame, templ)
    assert m.score >= 0.99
    assert (m.x, m.y) == (40, 30)


def test_rejects_bad_inputs():
    from farm.vision.match import match_template

    with __import__("pytest").raises(ValueError):
        match_template(
            np.zeros((10, 10, 3), dtype=np.uint8), np.zeros((4, 4), dtype=np.uint8)
        )
    with __import__("pytest").raises(ValueError):
        match_template(
            np.zeros((4, 4), dtype=np.uint8), np.zeros((10, 10), dtype=np.uint8)
        )


def test_chrome_icon_self_match_scores_one():
    from farm.vision.match import center_in_region, crop_region_pixels, match_template

    img = _gray(ROOT / "5C63002523_01-current.jpg")
    h, w = img.shape
    templ = crop_region_pixels(img, CHROME)
    m = match_template(img, templ)
    assert m.score >= 0.99
    cx, cy = m.center
    assert center_in_region(cx, cy, CHROME, w, h)


def test_chrome_icon_cross_frame_match_scores_high():
    from farm.vision.match import center_in_region, crop_region_pixels, match_template

    a = _gray(ROOT / "5C63002523_01-current.jpg")
    b = _gray(ROOT / "5C63002523_03-after-swipe-2.jpg")
    h, w = b.shape
    templ = crop_region_pixels(a, CHROME)
    m = match_template(b, templ)
    assert m.score >= 0.9
    cx, cy = m.center
    assert center_in_region(cx, cy, CHROME, w, h)
