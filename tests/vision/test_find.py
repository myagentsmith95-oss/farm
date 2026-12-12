"""Button finder: blue-text locator + enrolled template library (C153)."""

import cv2
import numpy as np

SCENES = "tests/vision/fixtures/buttons/scenes"
BUTTONS = ["accept", "skip", "continue", "install", "open", "gotit"]
# scene file + label region (0..1) where the button center must land.
PRESENT = {
    "accept": ("accept", (0.35, 0.35, 0.80, 0.65)),
    "install": ("install", (0.30, 0.05, 0.80, 0.40)),
    "open": ("open", (0.30, 0.05, 0.80, 0.40)),
    "continue": ("continue", (0.30, 0.30, 0.70, 0.80)),
    "gotit": ("gotit", (0.30, 0.35, 0.70, 0.75)),
    "skip": ("skip", (0.40, 0.05, 0.85, 0.40)),
}
# (template, scene-without-it): must stay below threshold.
ABSENT = [
    ("accept", "gotit"),
    ("install", "gotit"),
    ("open", "gotit"),
    ("install", "accept"),
    ("open", "accept"),
    ("continue", "skip"),
]


def _gray(path):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    assert img is not None, path
    return img


def test_blue_text_finds_both_tos_buttons():
    from farm.vision.find import find_blue_text

    frame = cv2.imread(f"{SCENES}/accept.png")
    assert frame is not None
    hits = find_blue_text(frame)
    assert len(hits) >= 2  # Decline + Accept (+ a Learn-more fragment)
    accept = max(hits, key=lambda h: h["cx"])
    h, w = frame.shape[:2]
    assert 0.45 <= accept["cx"] / w <= 0.80
    assert accept["w"] > 20 and accept["h"] > 10


def test_blue_text_empty_without_blue():
    from farm.vision.find import find_blue_text

    blank = np.full((100, 100, 3), 255, dtype=np.uint8)
    assert find_blue_text(blank) == []


def test_blue_text_synthetic_centroid():
    from farm.vision.find import find_blue_text

    img = np.full((100, 200, 3), 255, dtype=np.uint8)
    img[40:60, 120:180] = (255, 0, 0)  # BGR blue block
    hits = find_blue_text(img)
    assert len(hits) == 1
    assert abs(hits[0]["cx"] - 150) < 3 and abs(hits[0]["cy"] - 50) < 3


def test_find_button_hits_own_scene():
    from farm.vision.find import find_button

    for name, (scene, region) in PRESENT.items():
        hit = find_button(_gray(f"{SCENES}/{scene}.png"), name)
        assert hit is not None, name
        assert hit["score"] >= 0.9, (name, hit["score"])
        h, w = _gray(f"{SCENES}/{scene}.png").shape[:2]
        x0, y0, x1, y1 = region
        assert x0 <= hit["cx"] / w <= x1, name
        assert y0 <= hit["cy"] / h <= y1, name


def test_find_button_misses_other_scenes():
    from farm.vision.find import find_button

    for name, scene in ABSENT:
        hit = find_button(_gray(f"{SCENES}/{scene}.png"), name, threshold=0.99)
        assert hit is None, (name, scene)


def test_skip_needs_its_corner():
    """Gray-word templates correlate anywhere (0.92 on bare wallpaper),
    so Skip is searched in its top-right zone only. Same zone on the
    Home screen — structurally empty — returns None at default."""
    from farm.vision.find import find_button

    zone = (0.45, 0.0, 1.0, 0.35)
    hit = find_button(_gray(f"{SCENES}/skip.png"), "skip", region=zone)
    assert hit is not None and hit["score"] >= 0.9
    assert find_button(_gray(f"{SCENES}/home.png"), "skip", region=zone) is None


def test_library_eval_gate_is_clean():
    from farm.vision.eval import EvalCase, score_case, summarize

    results = []
    for name, (scene, region) in PRESENT.items():
        templ = _gray(f"tests/vision/fixtures/buttons/{name}.png")
        hit = score_case(EvalCase(f"{name}-present", _gray(f"{SCENES}/{scene}.png"), templ, region))
        assert hit.hit, (name, hit.score)
        results.append(hit)
    for name, scene in ABSENT:
        templ = _gray(f"tests/vision/fixtures/buttons/{name}.png")
        miss = score_case(
            EvalCase(f"{name}-absent-{scene}", _gray(f"{SCENES}/{scene}.png"), templ, None,
                     threshold=0.99)
        )
        assert miss.hit, (name, scene, miss.score)
        results.append(miss)
    assert summarize(results)["accuracy"] == 1.0
