"""Visual seat identity from the HDMI frame — no ADB, no device serial.

Each seat's handset is identified by the dominant hue of its screen when the
Home wallpaper is showing (e.g. seat-1 orange, seat-2 dark red). The check is
fail-open: an unsaturated or unreadable frame (app open, dark, JPEG broken)
is "unknown", never a mismatch — ADB is only a fallback confirmation when
the screen cannot answer.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from numpy.typing import NDArray

SAT_THRESHOLD = 50  # 0..255 saturation floor for "coloured wallpaper" pixels


@dataclass(frozen=True)
class ObservedVisualId:
    hue: float  # OpenCV hue units 0..179, circular mean
    sat_fraction: float


def measure_visual_id(
    jpeg: bytes, area: tuple[int, int, int, int] | None = None
) -> ObservedVisualId | None:
    """Dominant hue of the phone pixels; None when the frame cannot be decoded."""
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    if area is not None:
        x0, y0, x1, y1 = area
        img = img[y0 : y1 + 1, x0 : x1 + 1]
        if img.size == 0:
            return None
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1].astype(np.float32)
    hue = hsv[:, :, 0].astype(np.float32)
    mask = sat > SAT_THRESHOLD
    fraction = float(mask.mean())
    if fraction == 0.0:
        return None
    selected = hue[mask].astype(np.float64) * 2.0
    angles: NDArray[np.float64] = np.deg2rad(selected)
    mean_angle = (
        float(
            np.rad2deg(np.arctan2(np.sin(angles).mean(), np.cos(angles).mean())) / 2.0
        )
        % 180.0
    )
    return ObservedVisualId(hue=mean_angle, sat_fraction=fraction)


def check_visual_id(
    expected_hue: float,
    hue_tolerance: float,
    sat_min: float,
    observed: ObservedVisualId | None,
) -> str:
    """Return 'ok', 'mismatch', or 'unknown' (fail-open when unmeasurable)."""
    if observed is None or observed.sat_fraction < sat_min:
        return "unknown"
    diff = abs(observed.hue - expected_hue)
    diff = min(diff, 180.0 - diff)
    return "ok" if diff <= hue_tolerance else "mismatch"
