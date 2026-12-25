"""Cheap frame stability measurement for AppSession settle waits."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from farm.vision.frames import FrameView
from farm.vision.settle import frame_difference, frame_signature


def _view(value: int) -> FrameView:
    img = np.full((120, 80, 3), value, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return FrameView(
        jpeg=buf.tobytes(),
        width=80,
        height=120,
        area=(0, 0, 79, 119),
        source="TEST",
        captured_ns=1,
    )


def test_identical_frames_have_zero_difference():
    first = frame_signature(_view(90))
    second = frame_signature(_view(90))
    assert frame_signature(_view(90)).shape == (90, 160)
    assert frame_difference(first, second) == pytest.approx(0.0, abs=1e-6)


def test_changed_frame_has_measurable_difference():
    first = frame_signature(_view(20))
    second = frame_signature(_view(220))
    assert frame_difference(first, second) > 100.0


def test_difference_rejects_shape_mismatch():
    with pytest.raises(ValueError, match="shape mismatch"):
        frame_difference(np.zeros((2, 2), dtype=np.uint8), np.zeros((3, 3), dtype=np.uint8))
