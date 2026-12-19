"""Recognition deep module: one interface over recognizers and engines.

Callers name a Target and a FrameImage; they get back Detections in
full-frame pixels, or clean miss = [] (engine failure raises). Geometry
mapping to display coordinates stays on the FrameView passed by the caller.
What sits behind the interface — frame decoding, engine routing/fallback,
ROI translation, per-engine parameters, latency/engine stamps — is hidden
here so recognizers can be swapped or extended without touching flows,
resolvers or expectations.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import cv2
import numpy as np

from farm.vision.find import ICONS_DIR, LIBRARY_DIR, find_button, find_icon
from farm.vision.frames import FrameView


class RecognitionError(RuntimeError):
    """Base error for the Recognition module."""


class RecognitionUnavailable(RecognitionError):
    """The selected engine cannot answer (startup failure, crash, timeout)."""


class UnsupportedTarget(RecognitionError):
    """The target kind has no adapter in this build."""


@dataclass(frozen=True)
class TemplateTarget:
    """An enrolled template image as a tap/expectation target."""

    name: str
    library: str = "buttons"
    threshold: float | None = None
    region: tuple[float, float, float, float] | None = None
    library_dir: Path | None = None


Target = TemplateTarget


@dataclass(frozen=True)
class Detection:
    """One matched target in full-frame pixels (x, y, width, height)."""

    box: tuple[float, float, float, float]
    score: float
    text: str | None = None
    label: str | None = None
    engine: str = ""
    latency_ms: float = 0.0

    @property
    def center(self) -> tuple[float, float]:
        x, y, w, h = self.box
        return (x + w / 2.0, y + h / 2.0)

    def center_display(self, view: FrameView) -> tuple[int, int]:
        cx, cy = self.center
        return view.full_to_display(cx, cy)


@dataclass(frozen=True)
class RecognitionHealth:
    available: bool
    engine: str
    detail: str = ""


@dataclass(frozen=True)
class FrameImage:
    """Decoded frame: geometry plus color/gray pixels, decoded once."""

    view: FrameView | None
    bgr: np.ndarray
    gray: np.ndarray

    @classmethod
    def from_gray(cls, gray: np.ndarray, view: FrameView | None = None) -> "FrameImage":
        if gray.ndim != 2:
            raise ValueError("from_gray needs a 2-D grayscale image")
        bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        return cls(view=view, bgr=bgr, gray=gray)

    @classmethod
    def from_bgr(cls, bgr: np.ndarray, view: FrameView | None = None) -> "FrameImage":
        if bgr.ndim != 3 or bgr.shape[2] != 3:
            raise ValueError("from_bgr needs a 3-channel BGR image")
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        return cls(view=view, bgr=bgr, gray=gray)

    @classmethod
    def from_view(cls, view: FrameView) -> "FrameImage":
        bgr = cv2.imdecode(np.frombuffer(view.jpeg, np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError("frame decode failed")
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        return cls(view=view, bgr=bgr, gray=gray)


@runtime_checkable
class Engine(Protocol):
    """Internal seam: one concrete recognizer backend."""

    name: str

    def resolve(self, target: Target, frame: FrameImage) -> list[Detection]: ...

    def health(self) -> RecognitionHealth: ...


class OpenCVTemplateEngine:
    """In-process OpenCV template matcher (existing find.py implementation)."""

    name = "opencv-template"

    def resolve(self, target: Target, frame: FrameImage) -> list[Detection]:
        if not isinstance(target, TemplateTarget):
            raise UnsupportedTarget(f"unsupported target: {type(target).__name__}")
        start = time.perf_counter()
        if target.library == "icons":
            hit = find_icon(
                frame.gray,
                target.name,
                threshold=target.threshold,
                region=target.region,
                library_dir=target.library_dir or ICONS_DIR,
            )
        elif target.library == "buttons":
            hit = find_button(
                frame.gray,
                target.name,
                threshold=target.threshold,
                region=target.region,
                library_dir=target.library_dir or LIBRARY_DIR,
            )
        else:
            raise ValueError(f"unknown template library: {target.library!r}")
        latency_ms = (time.perf_counter() - start) * 1000.0
        if hit is None:
            return []
        return [
            Detection(
                box=(
                    float(hit["x"]),
                    float(hit["y"]),
                    float(hit["w"]),
                    float(hit["h"]),
                ),
                score=float(hit["score"]),
                label=target.name,
                engine=self.name,
                latency_ms=latency_ms,
            )
        ]

    def health(self) -> RecognitionHealth:
        return RecognitionHealth(
            available=True, engine=self.name, detail="local OpenCV template matcher"
        )


class Recognition:
    """One interface over recognition targets and engine adapters."""

    def __init__(self, engine: Engine | None = None) -> None:
        self._engine: Engine = engine or OpenCVTemplateEngine()

    def resolve(self, target: Target, frame: FrameImage) -> list[Detection]:
        if not isinstance(target, TemplateTarget):
            raise UnsupportedTarget(f"unsupported target: {type(target).__name__}")
        return self._engine.resolve(target, frame)

    def health(self) -> RecognitionHealth:
        return self._engine.health()
