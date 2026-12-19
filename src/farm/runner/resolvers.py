"""Tap targets resolved at runtime from enrolled templates (C163).

Flows name what they want ("reddit", icons library); the resolver measures
where it is on the current frame. Coordinates never appear in flows — every
miss in the field traced back to a hardcoded literal, so literals are banned
here by design: unknown libraries raise, misses return None, and anything
below threshold never becomes a tap.

Compatibility adapter: this socket sits over the Recognition module so
flows keep their `resolve(gray, view)` contract while engines move behind
`farm.vision.recognition.Recognition`.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from farm.vision.frames import FrameView
from farm.vision.recognition import FrameImage, Recognition, TemplateTarget

_LIBRARIES = ("buttons", "icons")


class TemplateResolver:
    """An enrolled template as a tap target, mapped to display pixels."""

    def __init__(
        self,
        name: str,
        library: str = "buttons",
        threshold: float | None = None,
        region: tuple[float, float, float, float] | None = None,
        library_dir: Path | None = None,
    ) -> None:
        if library not in _LIBRARIES:
            raise ValueError(f"unknown template library: {library!r}")
        self._target = TemplateTarget(
            name=name,
            library=library,
            threshold=threshold,
            region=region,
            library_dir=library_dir,
        )
        self._recognition = Recognition()

    def resolve(
        self, frame_gray: np.ndarray, view: FrameView
    ) -> dict[str, float | str] | None:
        """Display-pixel center + score, or None for a clean miss."""
        hits = self._recognition.resolve(
            self._target, FrameImage.from_gray(frame_gray, view)
        )
        if not hits:
            return None
        hit = hits[0]
        dx, dy = hit.center_display(view)
        return {
            "name": self._target.name,
            "dx": float(dx),
            "dy": float(dy),
            "score": float(hit.score),
        }
