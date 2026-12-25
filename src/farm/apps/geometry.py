"""Small geometry helpers shared by phone-app adapters."""

from __future__ import annotations

from farm.vision.frames import FrameView
from farm.vision.recognition import Detection


def detection_center_y(det: Detection) -> float:
    box = det.box
    return float(box[1]) + float(box[3]) / 2.0


def relative_center(
    det: Detection, area: tuple[int, int, int, int] | None, view: FrameView
) -> tuple[float, float]:
    box = det.box
    x0, y0, x1, y1 = area or (0, 0, view.width - 1, view.height - 1)
    width = max(1, x1 - x0 + 1)
    height = max(1, y1 - y0 + 1)
    cx = float(box[0]) + float(box[2]) / 2.0
    cy = float(box[1]) + float(box[3]) / 2.0
    return (cx - x0) / width, (cy - y0) / height
