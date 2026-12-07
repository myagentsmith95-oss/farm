"""Digit-line reader: guards, garbage refusal, self-rendered dotted quad."""

import cv2
import numpy as np
import pytest

from farm.vision.ocr import GlyphTemplates, read_dotted_quad

SCALE, THICK = 2.0, 3


def _render(text):
    (w, h), baseline = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, SCALE, THICK)
    img = np.zeros((h + baseline + 20, w + 20), dtype=np.uint8)
    cv2.putText(
        img,
        text,
        (10, h + 10),
        cv2.FONT_HERSHEY_SIMPLEX,
        SCALE,
        255,
        THICK,
        cv2.LINE_AA,
    )
    return img


def _glyph(char):
    img = _render(char)
    cols = np.where(img.max(axis=0) > 0)[0]
    rows = np.where(img.max(axis=1) > 0)[0]
    return img[rows.min() : rows.max() + 1, cols.min() : cols.max() + 1]


def test_charset_and_empty_guards():
    with pytest.raises(ValueError, match="outside"):
        GlyphTemplates({"a": np.zeros((4, 4), dtype=np.uint8)})
    with pytest.raises(ValueError, match="at least one"):
        GlyphTemplates({})


def test_reads_self_rendered_quad():
    line = "84.52.6.7"
    templates = GlyphTemplates({c: _glyph(c) for c in sorted(set(line))})
    result = read_dotted_quad(_render(line), templates, threshold=0.7)
    assert result.text == line
    assert result.score >= 0.7


def test_rejects_garbage_region():
    templates = GlyphTemplates({c: _glyph(c) for c in "01845276."})
    garbage = np.random.default_rng(7).integers(0, 255, (60, 200), dtype=np.uint8)
    with pytest.raises(ValueError, match="no clean dotted quad"):
        read_dotted_quad(garbage, templates, threshold=0.99)


def test_roboto_ip_page_reads_own_address():
    from pathlib import Path

    import cv2

    from farm.vision.ocr import GlyphTemplates, read_dotted_quad

    root = Path(__file__).resolve().parent / "fixtures" / "roboto_ip"
    line = cv2.imread(str(root / "line.png"), cv2.IMREAD_GRAYSCALE)
    assert line is not None
    names = {
        "8": "g_8",
        "4": "g_4",
        "5": "g_5",
        "2": "g_2",
        "6": "g_6",
        "7": "g_7",
        ".": "g_dot",
    }
    glyphs = {}
    for char, stem in names.items():
        g = cv2.imread(str(root / f"{stem}.png"), cv2.IMREAD_GRAYSCALE)
        assert g is not None, stem
        glyphs[char] = g
    result = read_dotted_quad(line, GlyphTemplates(glyphs), threshold=0.7)
    assert result.text == "84.52.6.7"
    assert result.score >= 0.9


def test_roboto_big_glyphs_read_pinched_address():
    from pathlib import Path

    root = Path(__file__).resolve().parent / "fixtures" / "roboto_big"
    line = cv2.imread(str(root / "line.png"), cv2.IMREAD_GRAYSCALE)
    assert line is not None
    names = {"4": "g_4", "5": "g_5", "2": "g_2", "6": "g_6", "7": "g_7", ".": "g_dot"}
    glyphs = {}
    for char, stem in names.items():
        g = cv2.imread(str(root / f"{stem}.png"), cv2.IMREAD_GRAYSCALE)
        assert g is not None, stem
        glyphs[char] = g
    result = read_dotted_quad(line, GlyphTemplates(glyphs), threshold=0.7)
    assert result.text == "4.52.6.7"
    assert result.score >= 0.9
