"""Actions: a pure description of what to do, in normalized coordinates.

(0, 0) is the top-left of the screen and (1, 1) the bottom-right. Each
InputBackend converts to its own units. An action carries no device id: the
target is the per-device backend it is handed to.
"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Coord = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


class _Action(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Tap(_Action):
    kind: Literal["tap"] = "tap"
    x: Coord
    y: Coord


class Swipe(_Action):
    kind: Literal["swipe"] = "swipe"
    x1: Coord
    y1: Coord
    x2: Coord
    y2: Coord
    duration_ms: Annotated[int, Field(gt=0)]


class Pinch(_Action):
    """Two-finger spread for pinch-zoom (HID only: `input` has no multi-touch verb).

    Center in normalized coords, `spread` as a fraction of the RES width
    (each finger travels `spread` from the center), duration in ms.
    Needs firmware with the PINCH command (touch-fw-3.4+); older firmware
    answers ERR and the backend surfaces InputError — fail-closed, no silent no-op.
    """

    kind: Literal["pinch"] = "pinch"
    x: Coord
    y: Coord
    spread: Annotated[float, Field(gt=0, le=1)]
    duration_ms: Annotated[int, Field(gt=0)]


class KeyCode(StrEnum):
    """Canonical key names shared by scenarios and both seat classes (D-7).

    HOME/BACK map to consumer usages 0x223/0x224 in composite firmware;
    ENTER/DEL map to keyboard usages 0x28/0x2A. APP_SWITCH does have a HID
    path (usage 0x1a2 → KEY_APPSELECT 580 → Android keycode 187 on common
    keymaps), but that mapping is kernel/keymap-version dependent and is not
    relied on: the farm uses a touch macro or ADB keycode 187, and the HID
    backend reports supports() == False for it. Power and volume controls
    are out of scope by decision D-4.
    """

    HOME = "HOME"
    BACK = "BACK"
    ENTER = "ENTER"
    DEL = "DEL"
    APP_SWITCH = "APP_SWITCH"


class Key(_Action):
    """One key press, or `count` repeated presses (e.g. DEL x5).

    `count` is 1..32, default 1 so every existing scenario is unchanged.
    Backends execute the repeats atomically: one serial line on ESP32, a
    `press_key` loop in the future Maa adapter.
    """

    kind: Literal["key"] = "key"
    code: KeyCode
    count: Annotated[int, Field(ge=1, le=32)] = 1


# The HID keyboard in touch-fw-3.1 uses a US layout with this exact subset.
# Kept here as the single rulebook so host validation, vectors and docs agree.
TEXT_CHARSET = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -=,."
)
# Protocol line is "TEXT " (5 chars) + payload; serial_v1 MAX_LINE is 96.
TEXT_MAX_CHARS = 91


class Text(_Action):
    """ASCII text typed on the composite HID keyboard.

    Only ``TEXT_CHARSET`` is supported and the payload is at most
    ``TEXT_MAX_CHARS``; CR/LF are forbidden because one contract action must
    stay one protocol line. Backends must validate before sending.
    """

    kind: Literal["text"] = "text"
    value: Annotated[str, Field(min_length=1)]


Action = Annotated[Tap | Swipe | Pinch | Key | Text, Field(discriminator="kind")]
