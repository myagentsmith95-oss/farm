"""Generic pixel-region measurements for app snapshot classifiers."""

from __future__ import annotations

import numpy as np

from farm.vision.pixels import (
    bgr_chroma,
    box_pixel_bounds,
    color_ink_stats,
    crop_bounds,
    gray_ink_stats,
    mean_abs_patch_difference,
    median_bgr,
)


def test_box_bounds_pad_clip_and_invalid():
    assert box_pixel_bounds(
        (10.5, 20.2, 30.0, 15.4),
        image_width=100,
        image_height=80,
    ) == (10, 20, 41, 36)
    assert box_pixel_bounds(
        (2, 3, 8, 8),
        image_width=100,
        image_height=80,
        pad_x=4,
        pad_y=3,
    ) == (0, 0, 14, 14)
    assert box_pixel_bounds(
        (95, 70, 20, 20), image_width=100, image_height=80
    ) == (95, 70, 100, 80)
    assert box_pixel_bounds((0, 0, 0, 5), image_width=100, image_height=80) is None


def test_crop_and_median_bgr():
    image = np.zeros((10, 10, 3), dtype=np.uint8)
    image[2:5, 3:7] = (10, 20, 30)
    crop = crop_bounds(image, (3, 2, 7, 5))
    assert crop.shape == (3, 4, 3)
    assert tuple(median_bgr(crop)) == (10, 20, 30)
    assert bgr_chroma(median_bgr(crop)) == 20.0


def test_color_ink_stats_separates_ink_from_background():
    crop = np.full((20, 20, 3), 240, dtype=np.uint8)
    crop[5:10, 5:10] = 20
    pixels, ratio = color_ink_stats(crop)
    assert pixels == 25
    assert ratio == 25 / 400


def test_gray_ink_stats_measures_boldness_ratio():
    crop = np.full((20, 20), 220, dtype=np.uint8)
    crop[4:8, 4:12] = 240  # ignore brighter glare in background percentile
    crop[5:15, 5:15] = 40
    background, ink_count, ratio = gray_ink_stats(crop)
    assert background >= 220
    assert ink_count >= 100
    assert ratio > 0.8
    flat_background, flat_ink, flat_ratio = gray_ink_stats(
        np.full((20, 20), 50, dtype=np.uint8)
    )
    assert flat_background == 50
    assert flat_ink == 0
    assert flat_ratio == 0.0


def test_patch_difference_rejects_shape_mismatch():
    first = np.zeros((4, 4), dtype=np.uint8)
    second = np.full((4, 4), 10, dtype=np.uint8)
    assert mean_abs_patch_difference(first, second) == 10.0
    try:
        mean_abs_patch_difference(first, np.zeros((4, 5), dtype=np.uint8))
    except ValueError:
        pass
    else:
        raise AssertionError("expected shape mismatch error")
