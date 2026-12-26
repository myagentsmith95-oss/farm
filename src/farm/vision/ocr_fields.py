"""Generic OCR field helpers shared by app adapters.

OCR engines return text boxes, not typed fields. This module keeps the
app-independent parts of OCR reliability here: confidence inspection and
Russian day/month token extraction. App-specific grammars stay in adapters.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from farm.vision.recognition import Detection

RUSSIAN_MONTH_ABBREVIATIONS: dict[str, int] = {
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "май": 5,
    "мая": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}

_MONTH_ALTERNATION = "|".join(
    re.escape(key) for key in RUSSIAN_MONTH_ABBREVIATIONS
)
_DAY_MONTH_RE = re.compile(
    rf"(?<!\d)(\d{{1,2}})\s*({_MONTH_ALTERNATION})"
)
_CYRILLIC_HOMOGLYPHS = str.maketrans(
    {
        "a": "а",
        "b": "в",
        "c": "с",
        "e": "е",
        "h": "н",
        "k": "к",
        "m": "м",
        "o": "о",
        "p": "р",
        "t": "т",
        "x": "х",
        "y": "у",
    }
)


def extract_day_month(texts: Iterable[str]) -> set[tuple[int, int]]:
    """Extract OCR day/month tokens such as ``10 янв`` from text."""
    tokens: set[tuple[int, int]] = set()
    for text in texts:
        normalized = text.casefold().translate(_CYRILLIC_HOMOGLYPHS)
        for match in _DAY_MONTH_RE.finditer(normalized):
            month = RUSSIAN_MONTH_ABBREVIATIONS.get(match.group(2))
            if month is not None:
                tokens.add((int(match.group(1)), month))
    return tokens


def low_confidence(
    detections: Iterable[Detection], threshold: float = 0.75
) -> tuple[Detection, ...]:
    """Return OCR detections below a confidence threshold."""
    return tuple(
        detection
        for detection in detections
        if detection.score < threshold
    )
