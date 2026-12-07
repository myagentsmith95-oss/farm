"""Digit-line reader for constrained texts (IPv4, counts): template-first OCR.

No new dependencies and no Maa: each glyph in `0-9.` gets one enrolled
template (device font, one size); a dotted quad is the best non-overlapping
left-to-right tiling. Anything outside the charset or below threshold is a
refusal, never a guess — same fail-closed rule as the matcher.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

CHARSET = "0123456789."


@dataclass(frozen=True)
class GlyphTemplates:
    glyphs: dict[str, np.ndarray]

    def __post_init__(self) -> None:
        unknown = set(self.glyphs) - set(CHARSET)
        if unknown:
            raise ValueError(f"glyphs outside {CHARSET!r}: {sorted(unknown)}")
        if not self.glyphs:
            raise ValueError("need at least one glyph template")


@dataclass(frozen=True)
class OcrResult:
    text: str
    score: float


def _find_all(
    region_gray: np.ndarray, templ: np.ndarray, threshold: float
) -> list[tuple[float, int]]:
    """Every non-overlapping occurrence of one glyph above threshold."""
    import cv2

    res = cv2.matchTemplate(region_gray, templ, cv2.TM_CCOEFF_NORMED)
    found: list[tuple[float, int]] = []
    th, tw = templ.shape[:2]
    work = res.copy()
    while True:
        _, best, _, loc = cv2.minMaxLoc(work)
        if best < threshold:
            return found
        found.append((float(best), int(loc[0])))
        x0 = max(0, loc[0] - tw // 2)
        x1 = min(work.shape[1], loc[0] + tw // 2 + 1)
        work[:, x0:x1] = -1.0
        if len(found) > 64:
            return found


def read_dotted_quad(
    region_gray: np.ndarray,
    templates: GlyphTemplates,
    *,
    threshold: float = 0.85,
    expected_dots: int = 3,
) -> OcrResult:
    """Read one IPv4 address from a cropped line image. Refuses on ambiguity."""
    if region_gray.ndim != 2:
        raise ValueError("OCR works on grayscale regions")
    hits: list[tuple[float, int, int, str]] = []
    for char, templ in templates.glyphs.items():
        if (
            templ.shape[0] > region_gray.shape[0]
            or templ.shape[1] > region_gray.shape[1]
        ):
            continue
        for score, x in _find_all(region_gray, templ, threshold):
            hits.append((score, x, int(templ.shape[1]), char))
    # Score-first non-max suppression: the best match claims its span, so a
    # weak impostor can never block the true glyph at the same spot.
    kept: list[tuple[float, int, int, str]] = []
    for hit in sorted(hits, key=lambda h: -h[0]):
        _, x, w, _ = hit
        if all(x >= kx + kw or x + w <= kx for _, kx, kw, _ in kept):
            kept.append(hit)
    kept.sort(key=lambda h: h[1])
    text = "".join(char for _, _, _, char in kept)
    if (
        text.count(".") != expected_dots
        or not text
        or text.startswith(".")
        or text.endswith(".")
    ):
        raise ValueError(f"no clean dotted quad at {threshold}: {text!r}")
    score = sum(s for s, _, _, _ in kept) / len(kept)
    return OcrResult(text=text, score=score)
