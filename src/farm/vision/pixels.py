"""Pure pixel-region measurements shared by app snapshot classifiers.

These helpers stay free of app semantics (selected/bold/price/active states):
adapters decide what a measurement means for their screen. They operate on
decoded BGR/gray arrays and full-frame pixel boxes, matching the coordinate
space used by OCR detections.
"""

from __future__ import annotations

import math

import numpy as np

from farm.vision.recognition import Detection


def box_pixel_bounds(
    box: tuple[float, float, float, float],
    *,
    image_width: int,
    image_height: int,
    pad_x: float = 0.0,
    pad_y: float = 0.0,
) -> tuple[int, int, int, int] | None:
    """Return clipped (x0, y0, x1, y1) bounds for an x/y/w/h box."""
    if image_width <= 0 or image_height <= 0:
        return None
    x, y, width, height = box
    x0 = max(0, min(image_width, math.floor(x - pad_x)))
    x1 = max(0, min(image_width, math.ceil(x + width + pad_x)))
    y0 = max(0, min(image_height, math.floor(y - pad_y)))
    y1 = max(0, min(image_height, math.ceil(y + height + pad_y)))
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def detection_pixel_bounds(
    detection: Detection,
    *,
    image_width: int,
    image_height: int,
    pad_x: float = 0.0,
    pad_y: float = 0.0,
) -> tuple[int, int, int, int] | None:
    return box_pixel_bounds(
        detection.box,
        image_width=image_width,
        image_height=image_height,
        pad_x=pad_x,
        pad_y=pad_y,
    )


def crop_bounds(image: np.ndarray, bounds: tuple[int, int, int, int]) -> np.ndarray:
    x0, y0, x1, y1 = bounds
    return image[y0:y1, x0:x1]


def median_bgr(crop_bgr: np.ndarray) -> np.ndarray:
    if crop_bgr.size == 0 or crop_bgr.ndim != 3 or crop_bgr.shape[2] < 3:
        raise ValueError("median_bgr needs a non-empty BGR crop")
    median = np.median(crop_bgr.reshape(-1, 3), axis=0)
    return np.asarray(median, dtype=np.float64)


def bgr_chroma(bgr: np.ndarray) -> float:
    if bgr.size < 3:
        raise ValueError("bgr_chroma needs a BGR triple")
    values = [float(bgr[index]) for index in range(3)]
    return max(values) - min(values)


def color_ink_stats(
    crop_bgr: np.ndarray, *, threshold: float = 45.0
) -> tuple[int, float]:
    """Count pixels differing from the crop median background color."""
    if crop_bgr.size == 0 or crop_bgr.ndim != 3 or crop_bgr.shape[2] < 3:
        return 0, 0.0
    background = median_bgr(crop_bgr)
    diff = np.linalg.norm(
        crop_bgr.astype(np.float32) - background.astype(np.float32),
        axis=2,
    )
    ink_pixels = int(np.count_nonzero(diff > threshold))
    area = float(crop_bgr.shape[0] * crop_bgr.shape[1])
    return ink_pixels, (ink_pixels / area if area else 0.0)


def gray_ink_stats(
    crop_gray: np.ndarray,
    *,
    background_percentile: float = 90.0,
    ink_delta: float = 35.0,
    very_dark_factor: float = 0.38,
) -> tuple[float, int, float]:
    """Return (background, ink_pixels, very_dark_ratio) for a gray crop."""
    if crop_gray.size == 0 or crop_gray.ndim != 2:
        return 0.0, 0, 0.0
    background = float(np.percentile(crop_gray, background_percentile))
    if background < 100.0:
        return background, 0, 0.0
    ink = crop_gray < background - ink_delta
    ink_count = int(np.count_nonzero(ink))
    if ink_count < 8:
        return background, ink_count, 0.0
    very_dark_count = int(
        np.count_nonzero(crop_gray < background * very_dark_factor)
    )
    return background, ink_count, very_dark_count / ink_count


def mean_abs_patch_difference(first: np.ndarray, second: np.ndarray) -> float:
    """Mean absolute difference between two equally-shaped image crops."""
    if first.shape != second.shape:
        raise ValueError(
            f"patch shape mismatch: {first.shape!r} vs {second.shape!r}"
        )
    if first.size == 0:
        return 0.0
    delta = first.astype(np.int16) - second.astype(np.int16)
    return float(np.mean(np.abs(delta)))
