"""Per-seat rig config: one file replaces scattered CLI flags.

A third phone (third geometry, third offset) breaks global `--resolution`
and per-seat `--touch-comp` flag soup. This file is the single home for:
video/board identity, RES space, viewport compensation, display size and
the ordered input modes. YAML (human-edited), pydantic-validated.
Registry enrollment (SeatTable) builds from the same file later; today the
app wires streams/backends from it directly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from farm.contracts.models import InputMode

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TouchComp(_Model):
    """External-viewport affine from `dumpsys input` (C124)."""

    display_w: Annotated[float, Field(gt=0)]
    display_h: Annotated[float, Field(gt=0)]
    x_translate: float
    x_scale: float
    y_translate: float
    y_scale: float

    @model_validator(mode="after")
    def _scales_nonzero(self) -> "TouchComp":
        if self.x_scale == 0 or self.y_scale == 0:
            raise ValueError("touch-comp scales must be non-zero")
        return self


class VisualId(_Model):
    """Expected screen identity from the HDMI frame (no ADB/serial)."""

    hue: Annotated[float, Field(ge=0, lt=180)]
    hue_tolerance: Annotated[float, Field(gt=0, le=90)] = 20.0
    sat_min: Annotated[float, Field(gt=0, le=1)] = 0.5


class SeatConfig(_Model):
    """One seat. Hardware refs are by-id/serial strings (never videoN)."""

    device_id: NonBlank
    input_modes: Annotated[tuple[InputMode, ...], Field(min_length=1)]
    video_dev: NonBlank | None = None
    board_serial: NonBlank | None = None
    adb_serial: NonBlank | None = None
    device_serial: NonBlank | None = None
    res_w: Annotated[int, Field(gt=0)] = 494
    res_h: Annotated[int, Field(gt=0)] = 1019
    touch_comp: TouchComp | None = None
    display_w: Annotated[int, Field(gt=0)] | None = None
    display_h: Annotated[int, Field(gt=0)] | None = None
    visual_id: VisualId | None = None

    @model_validator(mode="after")
    def _hardware_covers_modes(self) -> "SeatConfig":
        if InputMode.HID in self.input_modes and (
            self.video_dev is None or self.board_serial is None
        ):
            raise ValueError("HID mode needs video_dev + board_serial")
        if InputMode.ADB in self.input_modes and self.adb_serial is None:
            raise ValueError("ADB mode needs adb_serial")
        if InputMode.ADB in self.input_modes and (
            self.display_w is None or self.display_h is None
        ):
            raise ValueError("ADB mode needs display_w + display_h")
        if self.touch_comp is not None and (
            self.display_w is None or self.display_h is None
        ):
            raise ValueError("touch_comp needs display_w + display_h")
        return self


def _require_str_list(doc: Any) -> list[dict[str, Any]]:
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("seats"), list)
        or not doc["seats"]
    ):
        raise ValueError("seats file needs a non-empty `seats:` list")
    seats: list[dict[str, Any]] = doc["seats"]
    return seats


def load_seats_file(path: str | Path) -> list[SeatConfig]:
    """Load and validate a rig file. Duplicate device ids are rejected."""
    text = Path(path).read_text()
    raw = _require_str_list(yaml.safe_load(text))
    seats = [SeatConfig.model_validate(item) for item in raw]
    ids = [s.device_id for s in seats]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate device_id in seats file")
    return seats
