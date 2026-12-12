"""Button + icon finder: blue-text locator + enrolled template libraries (C153/C155).

Buttons (Accept/Skip/...) and app icons (LinkedIn/Reddit/Gmail/Facebook)
share one matcher: grayscale normalized correlation with a caller-owned
threshold, an oversize-safe fail-closed miss, and a patch-variance floor
that kills flat-patch impostors. Pure functions; callers own frames.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

LIBRARY_DIR = Path("tests/vision/fixtures/buttons")
ICONS_DIR = Path("tests/vision/fixtures/icons")

BUTTONS: dict[str, float] = {
    "accept": 0.9,
    "skip": 0.9,
    "continue": 0.9,
    "install": 0.9,
    "open": 0.9,
    "gotit": 0.9,
}

ICONS: dict[str, float] = {
    "facebook": 0.9,
    "reddit": 0.9,
    "linkedin": 0.9,
    "gmail": 0.9,
}

_MIN_CLUSTER_PX = 400


def find_blue_text(
    bgr: np.ndarray, min_area_px: int = 400, dilate_px: int = 13
) -> list[dict[str, float]]:
    """Blue-dominant text words (links, buttons), biggest first.

    Letters arrive fragmented (antialiased cores only), so the mask is
    dilated to rejoin words before connected components; gaps between
    separate words survive. Each hit is {cx, cy, x, y, w, h, area} in
    frame pixels. Empty input (or no blue) returns [], never a guess.
    """
    if bgr.ndim != 3 or bgr.shape[2] != 3:
        raise ValueError("blue-text locator works on BGR images")
    blue = bgr[:, :, 0].astype(np.int32)
    green = bgr[:, :, 1].astype(np.int32)
    red = bgr[:, :, 2].astype(np.int32)
    mask = (
        (blue > 120) & (blue > red + 40) & (blue > green + 20) & (red < 150)
    ).astype(np.uint8) * 255
    kernel = np.ones((9, dilate_px), np.uint8)
    joined = cv2.dilate(mask, kernel, iterations=1)
    count, _, stats, centroids = cv2.connectedComponentsWithStats(
        joined, connectivity=8
    )
    hits: list[dict[str, float]] = []
    for i in range(1, count):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < min_area_px:
            continue
        x = int(stats[i, cv2.CC_STAT_LEFT])
        y = int(stats[i, cv2.CC_STAT_TOP])
        w = int(stats[i, cv2.CC_STAT_WIDTH])
        h = int(stats[i, cv2.CC_STAT_HEIGHT])
        hits.append(
            {
                "cx": float(centroids[i][0]),
                "cy": float(centroids[i][1]),
                "x": float(x),
                "y": float(y),
                "w": float(w),
                "h": float(h),
                "area": float(area),
            }
        )
    hits.sort(key=lambda hit: hit["area"], reverse=True)
    return hits


def _load_template(name: str, library_dir: Path, kind: str) -> np.ndarray:
    path = Path(library_dir) / f"{name}.png"
    template = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if template is None:
        raise ValueError(f"no enrolled {kind} for: {name}")
    return template


def _find_in_library(
    frame_gray: np.ndarray,
    name: str,
    defaults: dict[str, float],
    library_dir: Path,
    kind: str,
    threshold: float | None = None,
    region: tuple[float, float, float, float] | None = None,
) -> dict[str, float | str] | None:
    """Shared matcher behind find_button/find_icon (fail-closed throughout)."""
    from farm.vision.match import crop_region_pixels, match_template

    limit = defaults.get(name, 0.9) if threshold is None else threshold
    template = _load_template(name, library_dir, kind)
    search = frame_gray
    ox, oy = 0, 0
    if region is not None:
        search = crop_region_pixels(frame_gray, region)
        ox = int(region[0] * frame_gray.shape[1])
        oy = int(region[1] * frame_gray.shape[0])
    fh, fw = search.shape[:2]
    th, tw = template.shape[:2]
    if th > fh or tw > fw:
        return None  # cannot match: fail closed like below-threshold
    match = match_template(search, template)
    if match.score < limit:
        return None
    patch = search[match.y : match.y + match.h, match.x : match.x + match.w]
    if float(patch.std()) < 20.0:
        # Flat patch (pillarbox black, blank wall, status glare): normalized
        # correlation is undefined-ish there and reports impostor 0.9s.
        # Enrolled templates all meter 43+; the observed impostor metered 10.
        return None
    return {
        "name": name,
        "score": match.score,
        "cx": ox + match.x + match.w / 2.0,
        "cy": oy + match.y + match.h / 2.0,
        "x": float(ox + match.x),
        "y": float(oy + match.y),
        "w": float(match.w),
        "h": float(match.h),
    }


def find_button(
    frame_gray: np.ndarray,
    name: str,
    threshold: float | None = None,
    library_dir: Path = LIBRARY_DIR,
    region: tuple[float, float, float, float] | None = None,
) -> dict[str, float | str] | None:
    """Best match for an enrolled button, or None below threshold.

    Returns {name, score, cx, cy, x, y, w, h} in FULL-frame pixels. The
    default threshold comes from BUTTONS; callers may tighten it. `region`
    is an optional 0..1 (x0, y0, x1, y1) box to search inside — buttons
    live in stable screen zones, and narrowing it structurally removes
    far-away false positives that correlation alone cannot (a gray word
    template scores 0.92 on empty dark wallpaper).
    """
    return _find_in_library(
        frame_gray,
        name,
        BUTTONS,
        library_dir,
        "template for button",
        threshold=threshold,
        region=region,
    )


def find_icon(
    frame_gray: np.ndarray,
    name: str,
    threshold: float | None = None,
    library_dir: Path = ICONS_DIR,
    region: tuple[float, float, float, float] | None = None,
) -> dict[str, float | str] | None:
    """Best match for an enrolled app icon, or None below threshold.

    Same machinery as find_button over `tests/vision/fixtures/icons/`.
    Templates are tight inner-glyph crops (badges cut away) so a changing
    notification count cannot break the match. Unknown names raise.
    """
    if name not in ICONS and threshold is None and Path(library_dir) == ICONS_DIR:
        # Fail fast with the icon wording (not the button wording) while
        # still allowing library_dir overrides for tests/rigs.
        raise ValueError(f"no enrolled icon for: {name}")
    try:
        return _find_in_library(
            frame_gray,
            name,
            ICONS,
            library_dir,
            "icon",
            threshold=threshold,
            region=region,
        )
    except ValueError as exc:
        raise ValueError(f"no enrolled icon for: {name}") from exc
