"""Tap targets resolved at runtime from Recognition targets (C163/C174).

Flows name what they want; the resolver measures where it is on the current
frame. `TemplateResolver` stays as the compatibility name for enrolled
templates; `RecognitionResolver` accepts any Recognition Target (text,
feature, color, composite) and wraps a Recognition instance supplied by the
caller (so a Maa process can be shared across steps).

No coordinates appear in flows: unknown libraries raise, misses return None,
and anything below threshold never becomes a tap.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from farm.vision.frames import FrameView
from farm.vision.recognition import (
    AllOfTarget,
    AnyOfTarget,
    ColorTarget,
    FeatureTarget,
    FrameImage,
    Recognition,
    Target,
    TemplateTarget,
    TextTarget,
)

_LIBRARIES = ("buttons", "icons")


def _target_name(target: Target) -> str:
    if isinstance(target, TemplateTarget):
        return target.name
    if isinstance(target, TextTarget):
        return target.query
    if isinstance(target, FeatureTarget):
        return target.template
    if isinstance(target, ColorTarget):
        return "color"
    if isinstance(target, AllOfTarget):
        return "and"
    if isinstance(target, AnyOfTarget):
        return "or"
    return type(target).__name__


class RecognitionResolver:
    """Any Recognition target as a run_flow resolver (display px + metadata)."""

    def __init__(
        self,
        target: Target,
        recognition: Recognition | None = None,
        *,
        name: str | None = None,
    ) -> None:
        self._target = target
        self._recognition = recognition or Recognition()
        self._name = name or _target_name(target)

    def resolve(
        self, frame_gray: np.ndarray, view: FrameView
    ) -> dict[str, float | str] | None:
        """Display-pixel center + score + engine metadata, or None on miss."""
        hits = self._recognition.resolve(
            self._target, FrameImage.from_gray_or_view(frame_gray, view)
        )
        if not hits:
            return None
        hit = hits[0]
        dx, dy = hit.center_display(view)
        result: dict[str, Any] = {
            "name": self._name,
            "dx": float(dx),
            "dy": float(dy),
            "score": float(hit.score),
            "engine": hit.engine,
            "latency_ms": hit.latency_ms,
        }
        if hit.text is not None:
            result["text"] = hit.text
        if hit.label is not None:
            result["label"] = hit.label
        return result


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
        self._resolver = RecognitionResolver(self._target, Recognition())

    def resolve(
        self, frame_gray: np.ndarray, view: FrameView
    ) -> dict[str, float | str] | None:
        """Display-pixel center + score, or None for a clean miss."""
        return self._resolver.resolve(frame_gray, view)
