"""Tutu adapter: Russian screen flow, date picker and visible-card parser."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from pathlib import Path

import cv2
import numpy as np
import pytest

from farm.apps.session import ScreenSnapshot, ScreenTimeoutError
from farm.apps.tutu import (
    TUTU_PLACES,
    TutuAutomationError,
    TutuQuoteSource,
    TutuUnsupportedQuery,
    _results_snapshot_matches,
    parse_tutu_offers,
    validate_tutu_scope_codes,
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


def test_parse_tutu_offers_handles_separate_ticket_cards_with_date_prefix():
    dets = [
        _det("Раздельные билеты", x=744, y=353, w=186, h=26),
        _det("00:30", x=734, y=401, w=70, h=29),
        _det("16 янв 14:45", x=1068, y=401, w=116, h=31),
        _det("~1 д 15 ч в пути", x=902, y=406, w=118, h=22),
        _det("Шереметьево", x=736, y=462, w=114, h=20),
        _det("2 пересадок", x=908, y=462, w=108, h=20),
        _det("Вантаа", x=1124, y=462, w=62, h=22),
        _det("21562P", x=734, y=557, w=114, h=34),
        _det("без багажа, за одного", x=736, y=603, w=172, h=20),
        _det("Раздельные билеты", x=744, y=720, w=186, h=26),
        _det("16 янв 08:20", x=1060, y=764, w=124, h=38),
        _det("00:30", x=734, y=770, w=70, h=28),
        _det("~1д 9 ч в пути", x=906, y=776, w=112, h=22),
        _det("Шереметьево", x=736, y=829, w=114, h=20),
        _det("2 пересадок", x=908, y=829, w=106, h=22),
        _det("Вантаа", x=1124, y=829, w=62, h=22),
        _det("25430P", x=732, y=927, w=124, h=33),
        _det("без багажа, за одного", x=734, y=968, w=172, h=24),
    ]
    query = LegQuery(
        "MOW", "HEL", DateRange(date(2027, 1, 15), date(2027, 1, 15))
    )
    offers = parse_tutu_offers(
        _snap(dets),
        query=query,
        origin_airport=TUTU_PLACES["MOW"].fallback_airport,
        destination_airport=TUTU_PLACES["HEL"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 2
    first, second = offers
    assert first.price.amount_minor == 2156200
    assert first.depart_local.isoformat() == "2027-01-15T00:30:00+03:00"
    assert first.arrive_local.isoformat() == "2027-01-16T14:45:00+02:00"
    assert first.origin.code == "SVO"
    assert first.destination.code == "HEL"
    assert first.stops == 2
    assert first.carrier == "Unknown"
    assert first.fare_key == "tutu_separate_tickets"
    assert first.baggage.checked_included is False
    assert second.price.amount_minor == 2543000
    assert second.arrive_local.isoformat() == "2027-01-16T08:20:00+02:00"
    assert second.stops == 2
    assert second.fare_key == "tutu_separate_tickets"


def _results_header_snapshot(header_text: str) -> ScreenSnapshot:
    return _snap(
        [
            _det("Ереван  Москва", x=854, y=61, w=182, h=24),
            _det(header_text, x=852, y=81, w=192, h=26),
        ]
    )


def test_results_guard_accepts_date_strip_when_header_ocr_drops_zero():
    snapshot = _results_header_snapshot("1 янв, вс ·1· Эконом")
    assert not _results_snapshot_matches(
        snapshot,
        day=date(2027, 1, 10),
        origin_place=TUTU_PLACES["EVN"],
        destination_place=TUTU_PLACES["MOW"],
    )
    assert _results_snapshot_matches(
        snapshot,
        day=date(2027, 1, 10),
        origin_place=TUTU_PLACES["EVN"],
        destination_place=TUTU_PLACES["MOW"],
        extra_date_texts=("10 янв, вс", "23228P"),
    )
    stale = _results_header_snapshot("9 янв, сб ·1· Эконом")
    assert not _results_snapshot_matches(
        stale,
        day=date(2027, 1, 10),
        origin_place=TUTU_PLACES["EVN"],
        destination_place=TUTU_PLACES["MOW"],
        extra_date_texts=("10 янв, вс",),
    )


def _live_fixture_snapshot() -> ScreenSnapshot:
    fixture = (
        Path(__file__).parents[1]
        / "vision"
        / "fixtures"
        / "live"
        / "tutu_jan10_evn_mow_results.json"
    )
    raw = json.loads(fixture.read_text(encoding="utf-8"))
    detections = tuple(
        Detection(
            box=tuple(float(value) for value in item["box"]),
            score=float(item["score"]),
            text=item["text"],
            label=item["text"],
            engine=item["engine"],
        )
        for item in raw
    )
    view = _view()
    return ScreenSnapshot(
        view=view,
        frame=FrameImage.from_view(view),
        detections=detections,
    )


def test_live_jan10_fixture_parses_direct_offers_and_date_strip():
    snapshot = _live_fixture_snapshot()
    day = date(2027, 1, 10)
    assert not _results_snapshot_matches(
        snapshot,
        day=day,
        origin_place=TUTU_PLACES["EVN"],
        destination_place=TUTU_PLACES["MOW"],
    )
    date_strip = tuple(
        det.text
        for det in snapshot.detections
        if det.text and "янв" in det.text.casefold()
    )
    assert _results_snapshot_matches(
        snapshot,
        day=day,
        origin_place=TUTU_PLACES["EVN"],
        destination_place=TUTU_PLACES["MOW"],
        extra_date_texts=date_strip,
    )
    offers = parse_tutu_offers(
        snapshot,
        query=LegQuery("EVN", "MOW", DateRange(day, day), direct_only=True),
        origin_airport=TUTU_PLACES["EVN"].fallback_airport,
        destination_airport=TUTU_PLACES["MOW"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert offers
    assert {offer.price.amount_minor for offer in offers} >= {2322800}
    assert all(offer.stops == 0 for offer in offers)


def test_tutu_scope_allows_only_russia_armenia_turkey_markets():
    for origin, destination in (
        ("MOW", "EVN"),
        ("EVN", "MOW"),
        ("MOW", "IST"),
        ("MOW", "AYT"),
        ("LED", "AYT"),
        ("AYT", "LED"),
    ):
        validate_tutu_scope_codes(origin, destination)
    for origin, destination in (
        ("MOW", "HEL"),
        ("HEL", "MOW"),
        ("EVN", "IST"),
        ("IST", "EVN"),
    ):
        with pytest.raises(TutuUnsupportedQuery, match="scope"):
            validate_tutu_scope_codes(origin, destination)
    assert TUTU_PLACES["EVN"].display_text == "Ереван"
    assert TUTU_PLACES["LED"].display_text == "Санкт-Петербург"


class _PreviewThenFormSession:
    def __init__(self, preview, form):
        self.preview = preview
        self.form = form
        self.waits = []
        self.settles = 0

    def wait_for(self, anchor, **kwargs):
        del kwargs
        self.waits.append(anchor)
        return self.preview if len(self.waits) == 1 else self.form

    def wait_settled(self, **kwargs):
        del kwargs
        self.settles += 1


def test_ensure_search_form_rejects_launch_preview_coordinates():
    preview = _snap(
        [
            _det("Откуда", x=740, y=120, w=60, h=24),
            _det("Найти билеты", x=858, y=700, w=202, h=30),
        ]
    )
    form = _snap(
        [
            _det("Откуда", x=740, y=385, w=68, h=27),
            _det("Куда", x=746, y=470, w=48, h=24),
            _det("Найти билеты", x=858, y=730, w=202, h=30),
        ]
    )
    session = _PreviewThenFormSession(preview, form)
    source = TutuQuoteSource(session, clock=lambda: _NOW)  # type: ignore[arg-type]
    assert source._ensure_search_form() is form
    assert len(session.waits) == 2
    assert session.settles == 1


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

    def wait_for(self, anchor, *, timeout_s=10.0, poll_s=0.5, **kwargs):
        del kwargs
        self.waits.append(anchor)
        snap = self._snapshot()
        text = anchor.query if hasattr(anchor, "query") else str(anchor)
        if snap.matching_text(text, mode="contains") is None:
            raise ScreenTimeoutError(f"fake wait_for missing {text!r} in state {self.state}")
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
