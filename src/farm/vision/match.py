"""Template matcher MVP: see -> find, scored against the seed corpus.

Pure OpenCV (permissive license, outside the Maa W5 gate): grayscale
`matchTemplate` with normalized correlation. No devices, no thresholds
hidden in code — callers decide what score enrolls a tap.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Match:
    score: float
    x: int  # top-left corner in frame pixels
    y: int
    w: int
    h: int

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.w / 2.0, self.y + self.h / 2.0)


def match_template(frame_gray: np.ndarray, templ_gray: np.ndarray) -> Match:
    """Best normalized-correlation match of template inside the frame."""
    if frame_gray.ndim != 2 or templ_gray.ndim != 2:
        raise ValueError("matcher works on grayscale images")
    fh, fw = frame_gray.shape
    th, tw = templ_gray.shape
    if th > fh or tw > fw:
        raise ValueError("template larger than the frame")
    res = cv2.matchTemplate(frame_gray, templ_gray, cv2.TM_CCOEFF_NORMED)
    _, best, _, loc = cv2.minMaxLoc(res)
    return Match(score=float(best), x=int(loc[0]), y=int(loc[1]), w=int(tw), h=int(th))


def crop_region_pixels(
    img: np.ndarray, region: tuple[float, float, float, float]
) -> np.ndarray:
    """Crop a 0..1 region box to pixels (corpus label convention)."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = region
    return img[int(y0 * h) : int(y1 * h), int(x0 * w) : int(x1 * w)]


def center_in_region(
    cx: float, cy: float, region: tuple[float, float, float, float], w: int, h: int
) -> bool:
    """Pixel center inside a 0..1 region box."""
    return region[0] <= cx / w <= region[2] and region[1] <= cy / h <= region[3]
