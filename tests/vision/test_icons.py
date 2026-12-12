"""App-icon finder: LinkedIn, Reddit, Gmail, Facebook (C155)."""

import cv2

SCENES = "tests/vision/fixtures/icons/scenes"


def _gray(path):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    assert img is not None, path
    return img


def test_all_four_present_in_their_scenes():
    from farm.vision.find import find_icon

    cases = [
        ("facebook", f"{SCENES}/drawer.png"),
        ("reddit", f"{SCENES}/drawer.png"),
        ("linkedin", f"{SCENES}/ms_folder.png"),
        ("gmail", f"{SCENES}/google_folder.png"),
    ]
    for name, scene in cases:
        hit = find_icon(_gray(scene), name)
        assert hit is not None, name
        assert hit["score"] >= 0.9, (name, hit["score"])


def test_inner_icons_absent_from_closed_drawer():
    from farm.vision.find import find_icon

    drawer = _gray(f"{SCENES}/drawer.png")
    assert find_icon(drawer, "linkedin") is None
    assert find_icon(drawer, "gmail") is None


def test_icons_absent_from_home():
    from farm.vision.find import find_icon

    home = _gray(f"{SCENES}/home.jpg")
    for name in ["facebook", "reddit", "linkedin", "gmail"]:
        assert find_icon(home, name) is None, name


def test_unknown_icon_raises():
    import pytest

    from farm.vision.find import find_icon

    with pytest.raises(ValueError, match="no enrolled icon"):
        find_icon(_gray(f"{SCENES}/drawer.png"), "tiktok")
