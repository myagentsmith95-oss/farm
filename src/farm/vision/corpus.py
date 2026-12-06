"""Seed-corpus loader: real phone frames + human labels, stdlib only.

The corpus lives in `corpus/seed-v1/`: committed JPEGs copied byte-for-byte
from a gitignored evidence run, a `manifest.json` with per-frame hashes and
hardware provenance, and a `labels.json` with human-annotated screen states
and coarse tappable regions. Region boxes in v1 are eyeballed from the
frames themselves (`source: eyeballed-v1`) — good enough to score a matcher
against, due for calibration refinement in the geometry step.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

STATES = ("drawer", "home", "onboarding", "recents")
COORDS = ("crop", "full")


@dataclass(frozen=True)
class CorpusFrame:
    id: str
    file: str
    width: int
    height: int
    sha256: str
    board: str
    card_by_path: str
    shot: str


@dataclass(frozen=True)
class Region:
    name: str
    x0: float
    y0: float
    x1: float
    y1: float
    source: str
    coords: str = "crop"


@dataclass(frozen=True)
class FrameLabel:
    frame_id: str
    state: str
    regions: tuple[Region, ...]
    coords: str = "crop"


def _read_json(root: Path, name: str) -> dict[str, object]:
    path = root / name
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{name} must be a JSON object")
    return data


def load_manifest(root: str | Path) -> list[CorpusFrame]:
    """Frames with provenance; every entry must survive strict validation."""
    base = Path(root)
    doc = _read_json(base, "manifest.json")
    if doc.get("version") != 1:
        raise ValueError("manifest.json version must be 1")
    raw_frames = doc.get("frames")
    if not isinstance(raw_frames, list) or not raw_frames:
        raise ValueError("manifest.json frames must be a non-empty list")
    frames: list[CorpusFrame] = []
    seen: set[str] = set()
    for raw in raw_frames:
        if not isinstance(raw, dict):
            raise ValueError("manifest frame must be an object")
        frame_id = raw.get("id")
        file = raw.get("file")
        if not isinstance(frame_id, str) or not frame_id:
            raise ValueError("manifest frame needs a string id")
        if frame_id in seen:
            raise ValueError(f"duplicate frame id {frame_id!r}")
        seen.add(frame_id)
        if not isinstance(file, str) or not file:
            raise ValueError(f"frame {frame_id!r} needs a file path")
        width = raw.get("width")
        height = raw.get("height")
        if not isinstance(width, int) or not isinstance(height, int):
            raise ValueError(f"frame {frame_id!r} needs integer width/height")
        for key in ("sha256", "board", "card_by_path", "shot"):
            if not isinstance(raw.get(key), str):
                raise ValueError(f"frame {frame_id!r} needs string {key}")
        frames.append(
            CorpusFrame(
                id=frame_id,
                file=file,
                width=width,
                height=height,
                sha256=str(raw["sha256"]),
                board=str(raw["board"]),
                card_by_path=str(raw["card_by_path"]),
                shot=str(raw["shot"]),
            )
        )
    return frames


def load_labels(root: str | Path) -> list[FrameLabel]:
    """Human labels; states come from a closed vocabulary, regions are 0..1."""
    base = Path(root)
    doc = _read_json(base, "labels.json")
    if doc.get("version") != 1:
        raise ValueError("labels.json version must be 1")
    raw_labels = doc.get("labels")
    if not isinstance(raw_labels, list) or not raw_labels:
        raise ValueError("labels.json labels must be a non-empty list")
    labels: list[FrameLabel] = []
    for raw in raw_labels:
        if not isinstance(raw, dict):
            raise ValueError("label must be an object")
        frame_id = raw.get("frame_id")
        state = raw.get("state")
        if not isinstance(frame_id, str) or not frame_id:
            raise ValueError("label needs a frame_id")
        if state not in STATES:
            raise ValueError(f"unknown state {state!r} (expected one of {STATES})")
        coords = raw.get("coords", "crop")
        if coords not in COORDS:
            raise ValueError(f"unknown coords {coords!r} (expected one of {COORDS})")
        raw_regions = raw.get("regions")
        if not isinstance(raw_regions, list):
            raise ValueError(f"label for {frame_id!r} needs a regions list")
        regions: list[Region] = []
        for item in raw_regions:
            if not isinstance(item, dict):
                raise ValueError("region must be an object")
            bounds: list[float] = []
            for key in ("x0", "y0", "x1", "y1"):
                value = item.get(key)
                if not isinstance(value, (int, float)):
                    raise ValueError(f"region in {frame_id!r} needs numeric bounds")
                bounds.append(float(value))
            x0, y0, x1, y1 = bounds
            if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
                raise ValueError(f"region in {frame_id!r} out of 0..1 range")
            name = item.get("name")
            source = item.get("source")
            if not isinstance(name, str) or not isinstance(source, str):
                raise ValueError(f"region in {frame_id!r} needs name and source")
            region_coords = item.get("coords", coords)
            if region_coords not in COORDS:
                raise ValueError(f"region in {frame_id!r} has unknown coords")
            regions.append(
                Region(
                    name=name,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    source=source,
                    coords=str(region_coords),
                )
            )
        labels.append(
            FrameLabel(
                frame_id=frame_id,
                state=str(state),
                regions=tuple(regions),
                coords=str(coords),
            )
        )
    return labels


def load_seed_corpus(root: str | Path) -> list[tuple[CorpusFrame, FrameLabel]]:
    """Frames joined to their labels; every frame must have exactly one label."""
    frames = load_manifest(root)
    labels = {label.frame_id: label for label in load_labels(root)}
    joined: list[tuple[CorpusFrame, FrameLabel]] = []
    for frame in frames:
        label = labels.get(frame.id)
        if label is None:
            raise ValueError(f"frame {frame.id!r} has no label")
        joined.append((frame, label))
    return joined
