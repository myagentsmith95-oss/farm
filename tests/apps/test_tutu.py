"""Tutu adapter: Russian screen flow, date picker and visible-card parser."""

from __future__ import annotations

from datetime import date, datetime, time, timezone

import cv2
import numpy as np
import pytest

from farm.apps.session import ScreenSnapshot
from farm.apps.tutu import (
    TUTU_PLACES,
    TutuAutomationError,
    TutuQuoteSource,
    TutuUnsupportedQuery,
    parse_tutu_offers,
)
from farm.travel.model import Cabin, DateRange, LegQuery, TimeWindow
from farm.travel.sources import QuoteSource
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection, FrameImage

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()
_NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def _view(area=(713, 0, 1206, 1079), captured_ns=123):
    return FrameView(
        jpeg=_JPEG,
        width=1920,
        height=1080,
        area=area,
        source="TEST",
        captured_ns=captured_ns,
    )


def _det(text, *, x=740, y=300, w=60, h=26, score=0.99):
    return Detection(box=(x, y, w, h), score=score, text=text, label=text, engine="fake")


def _snap(dets, area=(713, 0, 1206, 1079)):
    view = _view(area)
    return ScreenSnapshot(view=view, frame=FrameImage.from_view(view), detections=tuple(dets))


def _results_dets():
    return [
        _det("Победа", x=760, y=325, w=100, h=34),
        _det("11:20", x=734, y=375, w=68, h=30),
        _det("5 ч 10 м в пути", x=900, y=381, w=118, h=22),
        _det("Внуково", x=734, y=430, w=72, h=22),
        _det("Прямой", x=926, y=430, w=68, h=22),
        _det("Анталья", x=1116, y=430, w=68, h=22),
        _det("16:30", x=1122, y=375, w=64, h=30),
        _det("6535P", x=736, y=549, w=102, h=32),
        _det("без багажа, за одного", x=736, y=593, w=172, h=20),
        _det("Фильтры", x=790, y=160, w=118, h=28),
    ]


def test_parse_tutu_offers_extracts_real_card_fields():
    query = LegQuery(
        "MOW", "AYT", DateRange(date(2027, 1, 9), date(2027, 1, 9)),
        direct_only=True,
    )
    snap = _snap(_results_dets())
    offers = parse_tutu_offers(
        snap,
        query=query,
        origin_airport=TUTU_PLACES["MOW"].fallback_airport,
        destination_airport=TUTU_PLACES["AYT"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 1
    item = offers[0]
    assert item.source == "tutu"
    assert item.carrier == "Pobeda"
    assert item.origin.code == "VKO"
    assert item.destination.code == "AYT"
    assert item.depart_local.isoformat() == "2027-01-09T11:20:00+03:00"
    assert item.arrive_local.isoformat() == "2027-01-09T16:30:00+03:00"
    assert item.price.amount_minor == 653500
    assert item.price.currency == "RUB"
    assert item.stops == 0
    assert item.baggage.checked_included is False
    assert item.passengers == 1
    assert item.cabin == Cabin.ECONOMY
    assert item.retrieved_at == _NOW
    assert item.evidence_ref == "tutu-frame:123"
    assert item.confidence == pytest.approx(0.99)


def test_parse_tutu_offers_multiple_cards_and_transfer_flag():
    dets = _results_dets() + [
        _det("Аэрофлот", x=744, y=690, w=120, h=28),
        _det("12:20", x=734, y=740, w=62, h=30),
        _det("1 пересадка", x=900, y=796, w=110, h=22),
        _det("Шереметьево", x=734, y=794, w=114, h=22),
        _det("Анталья", x=1116, y=794, w=68, h=22),
        _det("17:55", x=1122, y=740, w=64, h=30),
        _det("9211P", x=734, y=915, w=100, h=34),
    ]
    query = LegQuery("MOW", "AYT", DateRange(date(2027, 1, 9), date(2027, 1, 9)))
    offers = parse_tutu_offers(
        _snap(dets),
        query=query,
        origin_airport=TUTU_PLACES["MOW"].fallback_airport,
        destination_airport=TUTU_PLACES["AYT"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 2
    second = offers[1]
    assert second.carrier == "Aeroflot"
    assert second.origin.code == "SVO"
    assert second.stops == 1
    assert second.price.amount_minor == 921100


class FakeTutuSession:
    def __init__(self, *, start_state="form", place_typing="Moscow", search_day="11"):
        self.state = start_state
        self.place_typing = place_typing
        self.search_day = search_day
        self.actions = []
        self.waits = []

    def _view_for_state(self):
        if self.state == "results":
            return _view()
        return _view(area=(0, 0, 1919, 1079))

    def _snapshot(self):
        if self.state == "form":
            dets = [
                _det("Откуда", x=744, y=385, w=68, h=27),
                _det("Куда", x=746, y=470, w=48, h=24),
                _det("Когда", x=744, y=545, w=58, h=34),
                _det("Найти авиабилеты", x=858, y=730, w=202, h=30),
            ]
        elif self.state in ("origin_picker", "destination_picker"):
            search = "Москва" if "Moscow" in self.place_typing else "Анталья"
            dets = [
                _det("Введите или выберите город", x=774, y=130, w=214, h=26),
                _det(self.place_typing, x=774, y=165, w=120, h=26),
                _det(search, x=774, y=220, w=110, h=26),
            ]
        elif self.state == "calendar":
            dets = [
                _det("Даты поездки", x=736, y=115, w=180, h=30),
                _det("Февраль 2027", x=728, y=488, w=134, h=32),
                _det("Март 2027", x=728, y=784, w=104, h=27),
                _det(self.search_day, x=946, y=603, w=26, h=26),
                _det("Выбрать", x=1035, y=940, w=80, h=30),
            ]
        else:
            dets = _results_dets()
        view = self._view_for_state()
        return ScreenSnapshot(view=view, frame=FrameImage.from_view(view), detections=tuple(dets))

    def snapshot(self):
        return self._snapshot()

    def wait_for(self, anchor, *, timeout_s=10.0, poll_s=0.5):
        self.waits.append(anchor)
        snap = self._snapshot()
        text = anchor.query if hasattr(anchor, "query") else str(anchor)
        if snap.matching_text(text, mode="contains") is None:
            raise AssertionError(f"fake wait_for missing {text!r} in state {self.state}")
        return snap

    def tap_text(self, query, **kwargs):
        self.actions.append(("tap_text", query))
        if query == "Откуда":
            self.state = "origin_picker"
        elif query == "Куда":
            self.state = "destination_picker"
        elif query == "Москва":
            self.state = "form"
        elif query == "Анталья":
            self.state = "form"
        elif query == "Когда":
            self.state = "calendar"
        elif query == "Выбрать":
            self.state = "form"
        elif query == "Найти авиабилеты":
            self.state = "results"

    def type_text(self, value, **kwargs):
        self.actions.append(("type_text", value))
        self.place_typing = value

    def tap_detection(self, detection, snapshot=None, **kwargs):
        self.actions.append(("tap_detection", detection.text))

    def park_home(self, **kwargs):
        self.actions.append(("park_home", None))

    def close(self):
        pass


def test_tutu_source_flows_form_date_and_results_through_quote_source():
    session = FakeTutuSession()
    source = TutuQuoteSource(session, clock=lambda: _NOW)
    assert isinstance(source, QuoteSource)
    query = LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 2, 11), date(2027, 2, 11)),
        departure_window=None,
        direct_only=True,
    )
    batch = source.quotes(query)
    assert batch.source == "tutu"
    assert batch.query == query
    assert batch.retrieved_at == _NOW
    assert len(batch.offers) == 1
    assert batch.offers[0].depart_local.date() == date(2027, 2, 11)
    assert batch.coverage.requested_dates == (date(2027, 2, 11),)
    assert batch.coverage.searched_dates == (date(2027, 2, 11),)
    assert batch.coverage.filters_approximate is True
    assert "single day" in batch.coverage.notes[0]
    assert "locally" in batch.coverage.notes[0]
    assert ("tap_detection", "11") in session.actions
    assert ("type_text", "Moscow") in session.actions
    assert ("type_text", "Antalya") in session.actions


def test_tutu_source_applies_exact_local_constraints_after_parse():
    session = FakeTutuSession()
    source = TutuQuoteSource(session, clock=lambda: _NOW)
    query = LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 2, 11), date(2027, 2, 11)),
        departure_window=TimeWindow(time(15, 0), time(18, 0)),
    )
    batch = source.quotes(query)
    assert batch.offers == ()
    assert batch.coverage.requested_dates == (date(2027, 2, 11),)
    assert batch.coverage.searched_dates == (date(2027, 2, 11),)


def test_tutu_source_rejects_invalid_mvp_queries_and_missing_form():
    session = FakeTutuSession()
    source = TutuQuoteSource(session, clock=lambda: _NOW)
    multi_day = LegQuery(
        "MOW", "AYT", DateRange(date(2027, 2, 1), date(2027, 2, 28))
    )
    with pytest.raises(TutuUnsupportedQuery, match="single-day"):
        source.quotes(multi_day)
    with pytest.raises(TutuUnsupportedQuery, match="passenger"):
        source.quotes(
            LegQuery(
                "MOW",
                "AYT",
                DateRange(date(2027, 2, 11), date(2027, 2, 11)),
                passengers=2,
            )
        )
    with pytest.raises(TutuUnsupportedQuery, match="place"):
        source.quotes(
            LegQuery(
                "MOW",
                "XXX",
                DateRange(date(2027, 2, 11), date(2027, 2, 11)),
            )
        )
    missing_form = TutuQuoteSource(
        FakeTutuSession(start_state="unknown"), clock=lambda: _NOW
    )
    with pytest.raises(TutuAutomationError, match="search form"):
        missing_form.quotes(
            LegQuery(
                "MOW",
                "AYT",
                DateRange(date(2027, 2, 11), date(2027, 2, 11)),
            )
        )
