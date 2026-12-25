"""Cheap frame-to-frame stability measurement without OCR.

Waiting for a fixed sleep after a swipe/tap is both slow and unreliable: a slow
animation can still be moving after the sleep, while a fast transition wastes
the rest of it. This module turns consecutive captured frames into a tiny
grayscale signature and reports their mean absolute pixel difference so an
AppSession can wait until the screen has actually stopped changing.
"""

from __future__ import annotations

import cv2
import numpy as np

from farm.vision.frames import FrameView

SIGNATURE_SIZE = (160, 90)


def frame_signature(view: FrameView) -> np.ndarray:
    """Decode one frame into a small grayscale comparison signature."""
    bgr = cv2.imdecode(np.frombuffer(view.jpeg, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError("frame decode failed")
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, SIGNATURE_SIZE, interpolation=cv2.INTER_AREA)


def frame_difference(first: np.ndarray, second: np.ndarray) -> float:
    """Mean absolute 8-bit gray difference between two frame signatures."""
    if first.shape != second.shape:
        raise ValueError(
            f"frame signature shape mismatch: {first.shape!r} vs {second.shape!r}"
        )
    delta = first.astype(np.int16) - second.astype(np.int16)
    return float(np.mean(np.abs(delta)))
