"""Generic OCR field helpers: day/month tokens and confidence inspection."""

from __future__ import annotations

from farm.vision.ocr_fields import extract_day_month, low_confidence
from farm.vision.recognition import Detection


def _det(text: str, score: float = 0.99) -> Detection:
    return Detection(
        box=(0.0, 0.0, 10.0, 10.0),
        score=score,
        text=text,
        label=text,
        engine="fake",
    )


def test_extract_day_month_handles_ocr_date_variants():
    assert extract_day_month(["10 янв, вс", "1 янв, пт"]) == {
        (10, 1),
        (1, 1),
    }
    assert extract_day_month(["31 дек. 2027"]) == {(31, 12)}
    assert extract_day_month(["31 яHв, BC"]) == {(31, 1)}


def test_low_confidence_filters_by_threshold():
    low = _det("1 янв", score=0.4)
    high = _det("10 янв", score=0.95)
    assert low_confidence([low, high], threshold=0.75) == (low,)
    assert low_confidence([high], threshold=0.75) == ()
