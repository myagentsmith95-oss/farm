"""Geometry map: one tested home for crop/RES/full-frame conversions.

Two real bugs came from hand-derived math: the 6% tap shift from syncing RES
to the wrong size (C111) and partial crops nobody labeled as partial (C117).
Conventions match the producers exactly: inclusive area bounds with
size = x1 - x0 + 1 (overlay remap, RES sync), half-up normalized-to-pixel
mapping clamped into range (serial backend). Pure stdlib, no devices.
"""
from __future__ import annotations


def area_size(area: tuple[int, int, int, int]) -> tuple[int, int]:
    """Crop pixels from inclusive bounds."""
    x0, y0, x1, y1 = area
    return x1 - x0 + 1, y1 - y0 + 1


def crop_norm_to_full(
    nx: float,
    ny: float,
    area: tuple[int, int, int, int],
    full_w: int,
    full_h: int,
) -> tuple[float, float]:
    """Crop-normalized 0..1 point to full-frame pixels (pillarboxes included)."""
    del full_w, full_h
    x0, y0, x1, y1 = area
    phone_w, phone_h = x1 - x0 + 1, y1 - y0 + 1
    return x0 + nx * phone_w, y0 + ny * phone_h


def full_to_crop_norm(
    fx: float,
    fy: float,
    area: tuple[int, int, int, int],
    full_w: int,
    full_h: int,
) -> tuple[float, float]:
    """Full-frame pixels back to crop-normalized 0..1 (inverse of above)."""
    del full_w, full_h
    x0, y0, x1, y1 = area
    phone_w, phone_h = x1 - x0 + 1, y1 - y0 + 1
    return (fx - x0) / phone_w, (fy - y0) / phone_h


def crop_norm_to_full_norm(
    nx: float,
    ny: float,
    area: tuple[int, int, int, int],
    full_w: int,
    full_h: int,
) -> tuple[float, float]:
    """Crop-normalized point to full-frame normalized coords (overlay parity)."""
    x0, y0, x1, y1 = area
    phone_w, phone_h = x1 - x0 + 1, y1 - y0 + 1
    return (x0 + nx * phone_w) / full_w, (y0 + ny * phone_h) / full_h


def norm_to_pixels(n: float, size: int) -> int:
    """Normalized 0..1 to pixels 0..size, half-up, clamped (backend parity)."""
    return max(0, min(size, int(n * size + 0.5)))


def res_to_crop_scale(
    res_w: int, res_h: int, crop_w: int, crop_h: int
) -> tuple[float, float]:
    """Multiplicative scale from RES/board pixels to crop pixels per axis."""
    return crop_w / res_w, crop_h / res_h


def describe_mismatch(
    res: tuple[int, int], crop: tuple[int, int], tol: float = 0.02
) -> str | None:
    """Human note when RES disagrees with the measured crop, else None.

    Catches the C111 class: calibrated RES silently drifting from the crop
    the detector serves, which misplaces every tap by the scale factor.
    """
    res_w, res_h = res
    crop_w, crop_h = crop
    dx = abs(crop_w - res_w) / crop_w
    dy = abs(crop_h - res_h) / crop_h
    if dx <= tol and dy <= tol:
        return None
    return (
        f"RES {res_w}x{res_h} vs crop {crop_w}x{crop_h}: "
        f"dx {dx * 100:.1f}%, dy {dy * 100:.1f}% exceeds {tol * 100:.1f}%"
    )


# C124: USB HID is external, so Android maps raw 0..32767 through the HDMI
# viewport (XTranslate/XScale from `dumpsys input`). Only a subrange lands on
# the phone display; the rest is off-screen and dropped with no crosshair.
# Host-side fix: invert the map so a board pixel lands where aimed.
# Identity when translate=0 and scale maps RES exactly (Y on our rig).
def compensate_board_x(
    board_x: int,
    res_w: int,
    display_w: int,
    x_translate: float,
    x_scale: float,
) -> int:
    """Board pixel -> compensated board pixel for the external-viewport offset."""
    dx = board_x / res_w * display_w
    raw = (dx - x_translate) / x_scale
    comp = int(raw * res_w / 32767 + 0.5)
    return max(0, min(res_w, comp))


def compensate_board_y(
    board_y: int,
    res_h: int,
    display_h: int,
    y_translate: float,
    y_scale: float,
) -> int:
    """Board pixel -> compensated board pixel (Y; identity on our rig)."""
    dy = board_y / res_h * display_h
    raw = (dy - y_translate) / y_scale
    comp = int(raw * res_h / 32767 + 0.5)
    return max(0, min(res_h, comp))
