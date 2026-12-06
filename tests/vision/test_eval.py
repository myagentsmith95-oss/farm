"""Eval runner over synthetic + real seed pairs (chrome, close_all)."""

import cv2
import numpy as np

from farm.vision.eval import EvalCase, score_case, summarize
from farm.vision.match import crop_region_pixels

V1 = "corpus/seed-v1/images"
V3 = "corpus/seed-v3/images"
CHROME_V1 = (0.42, 0.28, 0.58, 0.38)
CLOSE_ALL_V3 = (0.45, 0.725, 0.55, 0.78)


def _gray(path):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    assert img is not None
    return img


def _square():
    frame = np.zeros((100, 100), dtype=np.uint8)
    frame[30:50, 40:60] = 255
    frame[36:44, 46:54] = 128
    return frame


def test_synthetic_present_and_absent():
    frame = _square()
    templ = frame[30:50, 40:60].copy()
    hit = score_case(EvalCase("present", frame, templ, (0.3, 0.2, 0.7, 0.6)))
    assert hit.hit and hit.score >= 0.9
    other = np.full((10, 10), 200, dtype=np.uint8)
    other[4:6, 4:6] = 50
    miss = score_case(EvalCase("absent", frame, other, None, threshold=0.99))
    assert miss.hit


def test_chrome_cross_frame_hits_and_summarizes():
    a = _gray(f"{V1}/5C63002523_01-current.jpg")
    b = _gray(f"{V1}/5C63002523_03-after-swipe-2.jpg")
    templ = crop_region_pixels(a, CHROME_V1)
    results = [score_case(EvalCase("chrome-cross", b, templ, CHROME_V1))]
    summary = summarize(results)
    assert summary["accuracy"] == 1.0


def test_close_all_history_hits_empty_misses():
    hist = _gray(f"{V3}/5C63002523_recents-history-full.jpg")
    empty = _gray(f"{V3}/5C63002523_recents-empty-full.jpg")
    templ = crop_region_pixels(hist, CLOSE_ALL_V3)
    pos = score_case(EvalCase("closeall-present", hist, templ, CLOSE_ALL_V3))
    neg = score_case(EvalCase("closeall-absent", empty, templ, CLOSE_ALL_V3))
    assert pos.hit
    assert not neg.hit
    assert summarize([pos, neg])["accuracy"] == 0.5
