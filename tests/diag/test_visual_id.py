"""Visual seat identity from the HDMI frame: hue signature, fail-open."""

import cv2
import numpy as np

from farm.diag.visual_id import (
    ObservedVisualId,
    check_visual_id,
    measure_visual_id,
)


def _jpeg_with_hue(hue: float, sat: int = 200, val: int = 200) -> bytes:
    hsv = np.zeros((40, 40, 3), dtype=np.uint8)
    hsv[:, :] = (int(round(hue)), sat, val)  # cv2 hue is 0..179
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    ok, data = cv2.imencode(".jpg", bgr)
    assert ok
    return data.tobytes()


def test_measure_visual_id_returns_hue_and_saturation():
    observed = measure_visual_id(_jpeg_with_hue(14))
    assert observed is not None
    assert abs(observed.hue - 14) < 3
    assert observed.sat_fraction > 0.9


def test_measure_visual_id_unmeasured_on_gray_image():
    gray = np.full((40, 40, 3), 128, dtype=np.uint8)
    ok, data = cv2.imencode(".jpg", gray)
    assert ok
    observed = measure_visual_id(data.tobytes())
    assert observed is None or observed.sat_fraction < 0.1


def test_measure_visual_id_uses_area_crop():
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    hsv = np.zeros((40, 40, 3), dtype=np.uint8)
    hsv[:, :] = (157, 200, 200)
    frame[10:50, 20:60] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    ok, data = cv2.imencode(".jpg", frame)
    assert ok
    observed = measure_visual_id(data.tobytes(), area=(20, 10, 59, 49))
    assert observed is not None
    assert abs(observed.hue - 157) < 3
    assert observed.sat_fraction > 0.9


def test_check_visual_id_ok_within_tolerance():
    observed = ObservedVisualId(hue=150.0, sat_fraction=0.9)
    assert check_visual_id(159.0, 20.0, 0.5, observed) == "ok"


def test_check_visual_id_mismatch_on_opposite_hue():
    observed = ObservedVisualId(hue=14.0, sat_fraction=0.9)
    assert check_visual_id(159.0, 20.0, 0.5, observed) == "mismatch"


def test_check_visual_id_unknown_when_unsaturated():
    observed = ObservedVisualId(hue=159.0, sat_fraction=0.2)
    assert check_visual_id(159.0, 20.0, 0.5, observed) == "unknown"


def test_check_visual_id_unknown_when_no_observation():
    assert check_visual_id(159.0, 20.0, 0.5, None) == "unknown"


def test_hue_wraps_around_zero():
    observed = ObservedVisualId(hue=178.0, sat_fraction=0.9)
    assert check_visual_id(3.0, 20.0, 0.5, observed) == "ok"
