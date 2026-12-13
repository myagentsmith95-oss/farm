"""Auto-enroll templates from ADB bounds + console frames (setup-time only)."""

import cv2
import numpy as np


def _frame():
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    img[300:360, 800:900] = (255, 120, 40)  # vivid widget block
    img[315:345, 815:885] = (255, 255, 255)  # bright glyph, high variance crop
    img[330:336, 812:888] = (10, 10, 10)  # dark glyph detail
    return img


def test_node_center_from_bounds():
    from tools.enroll_template import node_center

    assert node_center((800, 300, 900, 360)) == (850.0, 330.0)


def test_display_box_to_frame_pixels_uses_area():
    from tools.enroll_template import display_box_to_frame

    area = (714, 0, 1206, 1079)
    x0, y0, x1, y1 = display_box_to_frame((540, 706, 620, 780), area, 1920, 1080)
    assert (x1 - x0) > 0 and (y1 - y0) > 0
    # round-trips through FrameView mapping
    from farm.vision.frames import FrameView

    view = FrameView(
        jpeg=b"", width=1920, height=1080, area=area,
        source="TEST", captured_ns=0,
    )
    dx, dy = view.full_to_display((x0 + x1) / 2, (y0 + y1) / 2)
    assert abs(dx - 580) < 4 and abs(dy - 743) < 4


def test_crop_template_cuts_badge_margin():
    from tools.enroll_template import crop_template

    tpl = crop_template(_frame(), (800, 300, 900, 360), inset=12)
    assert tpl.shape == (36, 76, 3)
    assert float(tpl.std()) > 20.0


def test_crop_template_clamps_inset_on_thin_boxes():
    from tools.enroll_template import crop_template

    tpl = crop_template(_frame(), (810, 320, 890, 340), inset=12)
    assert tpl.shape[0] >= 8 and tpl.shape[1] >= 8


def test_gate_passes_when_template_matches_scene():
    from tools.enroll_template import crop_template, gate_check

    frame = _frame()
    tpl = crop_template(frame, (800, 300, 900, 360), inset=12)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    result = gate_check(gray, cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY), 0.9)
    assert result["hit"] is True
    assert result["score"] >= 0.99


def test_gate_fails_on_wrong_pixels():
    from tools.enroll_template import gate_check

    gray = cv2.cvtColor(_frame(), cv2.COLOR_BGR2GRAY)
    other = np.full((36, 76), 200, dtype=np.uint8)
    result = gate_check(gray, other, 0.9)
    assert result["hit"] is False
