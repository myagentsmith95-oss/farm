"""Tap targets resolved at runtime from enrolled templates (C163).

Flows name what they want ("reddit", icons library); the resolver measures
where it is on the current frame. Coordinates never appear in flows — every
miss in the field traced back to a hardcoded literal, so literals are banned
here by design: unknown libraries raise, misses return None, and anything
below threshold never becomes a tap.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from farm.vision.find import ICONS_DIR, LIBRARY_DIR, find_button, find_icon
from farm.vision.frames import FrameView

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
        self._name = name
        self._library = library
        self._threshold = threshold
        self._region = region
        self._library_dir = library_dir

    def resolve(
        self, frame_gray: np.ndarray, view: FrameView
    ) -> dict[str, float | str] | None:
        """Display-pixel center + score, or None for a clean miss."""
        if self._library == "icons":
            hit = find_icon(
                frame_gray, self._name, threshold=self._threshold,
                region=self._region, library_dir=self._library_dir or ICONS_DIR,
            )
        else:
            hit = find_button(
                frame_gray, self._name, threshold=self._threshold,
                region=self._region, library_dir=self._library_dir or LIBRARY_DIR,
            )
        if hit is None:
            return None
        dx, dy = view.full_to_display(float(hit["cx"]), float(hit["cy"]))
        return {
            "name": self._name, "dx": float(dx), "dy": float(dy),
            "score": float(hit["score"]),
        }
