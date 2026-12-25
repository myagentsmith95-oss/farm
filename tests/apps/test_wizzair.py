"""Wizz Air adapter: route search picker, date grid and result-card parser."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

import cv2
import numpy as np
import pytest

from farm.apps.session import ScreenSnapshot, ScreenTimeoutError
from farm.apps.wizzair import (
    WIZZ_PLACES,
    WizzAirAutomationError,
    WizzAirQuoteSource,
    WizzAirUnsupportedQuery,
    parse_wizzair_offers,
)
from farm.travel.model import Cabin, DateRange, LegQuery, TimeWindow
from farm.travel.sources import QuoteSource
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection, FrameImage, TextTarget

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()
_NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def _view(area=(713, 0, 1206, 1079), captured_ns=321):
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
    return ScreenSnapshot(
        view=view, frame=FrameImage.from_view(view), detections=tuple(dets)
    )


def _results_dets():
    return [
        _det("TLL - WAW(one-way)", x=796, y=51, w=216, h=28),
        _det("Select flight outbound", x=730, y=123, w=268, h=27),
        _det("Friday, 15 Jan 2027", x=854, y=295, w=208, h=28),
        _det("09:45-10:25", x=744, y=528, w=164, h=33),
        _det("from 24.99 EUR", x=990, y=540, w=134, h=21),
        _det("1:40 travel time", x=748, y=587, w=130, h=20),
        _det("from 23.39 EUR", x=978, y=587, w=148, h=28),
        _det("Lowest price in the 30 days before promotion: 22.99 EUR", x=756, y=663, w=408, h=19),
        _det("All prices are per passenger and include taxes.", x=766, y=734, w=380, h=20),
    ]


def test_parse_wizzair_offers_extracts_active_price_and_duration():
    query = LegQuery(
        "TLL",
        "WAW",
        DateRange(date(2027, 1, 15), date(2027, 1, 15)),
        direct_only=True,
    )
    offers = parse_wizzair_offers(
        _snap(_results_dets()),
        query=query,
        origin_airport=WIZZ_PLACES["TLL"].fallback_airport,
        destination_airport=WIZZ_PLACES["WAW"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 1
    item = offers[0]
    assert item.source == "wizzair"
    assert item.carrier == "Wizz Air"
    assert item.origin.code == "TLL"
    assert item.destination.code == "WAW"
    assert item.depart_local.isoformat() == "2027-01-15T09:45:00+02:00"
    assert item.arrive_local.isoformat() == "2027-01-15T10:25:00+01:00"
    assert item.price.amount_minor == 2339
    assert item.price.currency == "EUR"
    assert item.stops == 0
    assert item.baggage.checked_included is False
    assert item.passengers == 1
    assert item.cabin == Cabin.ECONOMY
    assert item.retrieved_at == _NOW
    assert item.evidence_ref == "wizzair-frame:321"
    assert item.confidence == pytest.approx(0.99)


def test_parse_wizzair_offers_handles_multiple_cards_and_stop_label():
    dets = _results_dets() + [
        _det("21:10-22:35", x=744, y=820, w=164, h=33),
        _det("from 39.99 EUR", x=978, y=879, w=148, h=28),
        _det("2:25 travel time", x=748, y=879, w=130, h=20),
        _det("1 stop", x=744, y=910, w=54, h=20),
    ]
    query = LegQuery("TLL", "WAW", DateRange(date(2027, 1, 15), date(2027, 1, 15)))
    offers = parse_wizzair_offers(
        _snap(dets),
        query=query,
        origin_airport=WIZZ_PLACES["TLL"].fallback_airport,
        destination_airport=WIZZ_PLACES["WAW"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 2
    assert offers[1].depart_local.hour == 21
    assert offers[1].price.amount_minor == 3999
    assert offers[1].stops == 1


class FakeWizzSession:
    def __init__(self, *, start_state="form", calendar_month="January 2027"):
        self.state = start_state
        self.calendar_month = calendar_month
        self.route_from: str | None = None
        self.route_to: str | None = None
        self.typed = ""
        self.focused = False
        self.selected_day: int | None = None
        self.actions: list[tuple[str, object]] = []
        self.waits: list[object] = []
        self.display_w = 1080
        self.display_h = 2220

    def _form_dets(self):
        dets = [
            _det("QSearch flights", x=848, y=476, w=208, h=38),
            _det("Leaving from", x=746, y=236, w=116, h=22),
            _det("Going to", x=748, y=327, w=92, h=30),
        ]
        if self.route_from is not None:
            dets.append(_det("Tallinn TLL", x=748, y=258, w=118, h=27))
        if self.route_to is not None:
            dets.append(_det("Warsaw Chopin WAW", x=748, y=341, w=224, h=28))
        if self.route_to is not None:
            dets += [
                _det("DEPARTURE & RETURN", x=748, y=476, w=138, h=20),
                _det("Select date", x=750, y=500, w=118, h=22),
                _det("Select date", x=968, y=498, w=120, h=28),
            ]
        return dets

    def _picker_dets(self, header: str, results: list[str]):
        dets = [
            _det(header, x=786, y=49, w=170, h=34),
            _det("Search" if not self.typed else self.typed, x=756, y=140, w=92, h=30),
            _det("BACK", x=928, y=952, w=66, h=30),
        ]
        if self.typed:
            for index, result in enumerate(results):
                dets.append(_det(result, x=732, y=268 + index * 60, w=120, h=35))
        return dets

    def _calendar_dets(self):
        dets = [
            _det("Select dates", x=788, y=51, w=158, h=28),
            _det("OUTBOUND", x=786, y=129, w=100, h=21),
            _det("RETURN", x=1046, y=129, w=74, h=21),
        ]
        if self.selected_day is None:
            dets.append(_det("Select date", x=772, y=156, w=128, h=28))
        else:
            dets.append(_det(f"{self.selected_day} Jan 2027", x=768, y=154, w=134, h=28))
        dets.append(_det(self.calendar_month, x=884, y=516, w=150, h=33))
        if self.calendar_month == "January 2027":
            dets += [
                _det("15", x=996, y=784, w=30, h=26),
                _det("16", x=1050, y=784, w=32, h=24),
            ]
        dets.append(_det("One-way", x=740, y=956, w=80, h=28))
        if self.selected_day is not None:
            dets.append(_det("OK", x=1098, y=956, w=34, h=26))
        return dets

    def _dets_for_state(self):
        if self.state == "form":
            return self._form_dets()
        if self.state == "origin_picker":
            return self._picker_dets("Leaving from", ["Tallinn"])
        if self.state == "dest_picker":
            return self._picker_dets("Going to", ["Warsaw Chopin"])
        if self.state == "calendar":
            return self._calendar_dets()
        if self.state == "results":
            return _results_dets()
        return [_det("Unknown screen", x=760, y=400, w=120, h=22)]

    def snapshot(self):
        view = _view(area=(713, 0, 1206, 1079))
        return ScreenSnapshot(
            view=view,
            frame=FrameImage.from_view(view),
            detections=tuple(self._dets_for_state()),
        )

    def wait_for(self, anchor, *, timeout_s=10.0, poll_s=0.5):
        self.waits.append(anchor)
        snap = self.snapshot()
        if isinstance(anchor, TextTarget):
            query = anchor.query
            mode = anchor.mode
        else:
            query = str(anchor)
            mode = "contains"
        found = False
        for det in snap.detections:
            if not det.text:
                continue
            if mode == "regex":
                if re.search(query, det.text, re.IGNORECASE):
                    found = True
                    break
            elif mode == "exact":
                if det.text.strip().casefold() == query.strip().casefold():
                    found = True
                    break
            elif query.casefold() in det.text.casefold():
                found = True
                break
        if not found:
            raise ScreenTimeoutError(
                f"fake wait_for missing {query!r} ({mode}) in state {self.state}"
            )
        return snap

    def tap_text(self, query, *, exact=False, region=None, timeout_s=10.0, settle_s=0.3):
        del region, timeout_s, settle_s
        self.actions.append(("tap_text", query))
        norm = query.strip().casefold()
        if self.state == "form" and exact and norm == "leaving from":
            self.state = "origin_picker"
            self.typed = ""
        elif self.state == "origin_picker" and exact and norm == "search":
            self.focused = True
        elif self.state == "origin_picker" and exact and norm == "tallinn":
            self.route_from = "Tallinn TLL"
            self.typed = ""
            self.state = "form"
        elif self.state == "form" and exact and norm == "going to":
            self.state = "dest_picker"
            self.typed = ""
        elif self.state == "dest_picker" and exact and norm == "search":
            self.focused = True
        elif self.state == "dest_picker" and exact and norm == "warsaw chopin":
            self.route_to = "Warsaw Chopin WAW"
            self.typed = ""
            self.state = "form"
        elif self.state == "form" and norm == "search flights":
            self.state = "results"

    def type_text(self, value, *, settle_s=0.2):
        del settle_s
        self.actions.append(("type_text", value))
        if self.focused:
            self.typed = value

    def tap_detection(self, detection, snapshot=None, *, settle_s=0.3):
        del snapshot, settle_s
        self.actions.append(("tap_detection", detection.text))
        if self.state == "form" and detection.text == "Select date":
            self.state = "calendar"
        elif self.state == "calendar" and detection.text and detection.text.isdigit():
            self.selected_day = int(detection.text)
        elif (
            self.state == "calendar"
            and detection.text
            and detection.text.strip().casefold() == "one-way"
        ):
            self.state = "form"

    def swipe_display(self, x1, y1, x2, y2, duration_ms=300, *, settle_s=0.3, guard=True):
        del settle_s, guard
        self.actions.append(("swipe", (round(x1), round(y1), round(x2), round(y2))))
        if self.state == "calendar" and y2 < y1:
            self.calendar_month = "January 2027"

    def park_home(self, **kwargs):
        del kwargs
        self.actions.append(("park_home", None))


def test_wizzair_source_flows_guest_search_through_quote_source():
    session = FakeWizzSession()
    source = WizzAirQuoteSource(session, clock=lambda: _NOW)
    assert isinstance(source, QuoteSource)
    query = LegQuery(
        "TLL",
        "WAW",
        DateRange(date(2027, 1, 15), date(2027, 1, 15)),
        direct_only=True,
    )
    batch = source.quotes(query)
    assert batch.source == "wizzair"
    assert batch.query == query
    assert batch.retrieved_at == _NOW
    assert len(batch.offers) == 1
    assert batch.offers[0].depart_local.date() == date(2027, 1, 15)
    assert batch.offers[0].price.amount_minor == 2339
    assert batch.offers[0].price.currency == "EUR"
    assert batch.coverage.requested_dates == (date(2027, 1, 15),)
    assert batch.coverage.searched_dates == (date(2027, 1, 15),)
    assert batch.coverage.filters_approximate is True
    assert "single day" in batch.coverage.notes[0]
    assert "EUR" in batch.coverage.notes[0]
    assert ("type_text", "Tallinn") in session.actions
    assert ("type_text", "Warsaw") in session.actions
    assert ("tap_detection", "15") in session.actions
    assert ("tap_detection", "One-way") in session.actions


def test_wizzair_source_applies_exact_local_constraints_after_parse():
    session = FakeWizzSession()
    source = WizzAirQuoteSource(session, clock=lambda: _NOW)
    query = LegQuery(
        "TLL",
        "WAW",
        DateRange(date(2027, 1, 15), date(2027, 1, 15)),
        departure_window=TimeWindow(
            datetime(2027, 1, 15, 12, 0).time(),
            datetime(2027, 1, 15, 18, 0).time(),
        ),
    )
    batch = source.quotes(query)
    assert batch.offers == ()
    assert batch.coverage.requested_dates == (date(2027, 1, 15),)


def test_wizzair_source_rejects_invalid_mvp_queries_and_missing_form():
    session = FakeWizzSession()
    source = WizzAirQuoteSource(session, clock=lambda: _NOW)
    with pytest.raises(WizzAirUnsupportedQuery, match="single-day"):
        source.quotes(
            LegQuery("TLL", "WAW", DateRange(date(2027, 1, 1), date(2027, 1, 31)))
        )
    with pytest.raises(WizzAirUnsupportedQuery, match="passenger"):
        source.quotes(
            LegQuery(
                "TLL",
                "WAW",
                DateRange(date(2027, 1, 15), date(2027, 1, 15)),
                passengers=2,
            )
        )
    with pytest.raises(WizzAirUnsupportedQuery, match="place"):
        source.quotes(
            LegQuery("TLL", "XXX", DateRange(date(2027, 1, 15), date(2027, 1, 15)))
        )
    missing_form = WizzAirQuoteSource(
        FakeWizzSession(start_state="unknown"),
        clock=lambda: _NOW,
    )
    with pytest.raises(WizzAirAutomationError, match="search form"):
        missing_form.quotes(
            LegQuery("TLL", "WAW", DateRange(date(2027, 1, 15), date(2027, 1, 15)))
        )
