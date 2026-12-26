"""Pegasus adapter: English screen flow, calendar scrolling and card parser."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timezone
from pathlib import Path

import cv2
import numpy as np
import pytest

from farm.apps.calendar_viewport import plan_calendar_centering
from farm.apps.pegasus import (
    PEGASUS_PLACES,
    PegasusAutomationError,
    PegasusQuoteSource,
    PegasusUnsupportedQuery,
    parse_pegasus_offers,
)
from farm.apps.pegasus_calendar import (
    CalendarDayKind,
    DayVisualSignals,
    PegasusCalendarSnapshot,
)
from farm.apps.pegasus_errors import PegasusNoFlightDate
from farm.apps.pegasus_flow import PegasusFlow
from farm.apps.session import ScreenSnapshot
from farm.travel.model import Cabin, DateRange, LegQuery, TimeWindow
from farm.travel.sources import QuoteSource
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection, FrameImage, TextTarget

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()
_NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


_CALENDAR_JPG = (
    Path(__file__).parents[1]
    / "vision"
    / "fixtures"
    / "live"
    / "pegasus_calendar_jan2027.jpg"
)


def _view(area=(713, 0, 1206, 1079), captured_ns=321, jpeg=None):
    return FrameView(
        jpeg=_JPEG if jpeg is None else jpeg,
        width=1920,
        height=1080,
        area=area,
        source="TEST",
        captured_ns=captured_ns,
    )


def _det(text, *, x=740, y=300, w=60, h=26, score=0.99):
    return Detection(
        box=(x, y, w, h), score=score, text=text, label=text, engine="fake"
    )


def _snap(dets, area=(713, 0, 1206, 1079), jpeg=None):
    view = _view(area, jpeg=jpeg)
    return ScreenSnapshot(
        view=view, frame=FrameImage.from_view(view), detections=tuple(dets)
    )


def _results_dets():
    return [
        _det("Departure Flights", x=860, y=53, w=196, h=34),
        _det("15 Feb, Mon", x=906, y=115, w=110, h=27),
        _det("6,948.00 TL", x=746, y=144, w=98, h=22),
        _det("Direct Flights", x=730, y=424, w=110, h=22),
        _det("VKO", x=746, y=615, w=40, h=24),
        _det("AYT", x=1134, y=615, w=38, h=24),
        _det("Direct Flight", x=916, y=621, w=88, h=22),
        _det("08:45", x=1092, y=641, w=80, h=37),
        _det("04:10", x=746, y=643, w=80, h=35),
        _det("4h 35m", x=910, y=649, w=102, h=22),
        _det("6,948.00 TL", x=1006, y=724, w=164, h=28),
        _det("AYT", x=1134, y=802, w=38, h=25),
        _det("Direct Flight", x=916, y=810, w=90, h=21),
        _det("15:20", x=746, y=829, w=80, h=36),
        _det("19:55", x=1094, y=829, w=78, h=38),
        _det("4h 35m", x=928, y=837, w=84, h=20),
        _det("6,948.00 TL", x=1004, y=909, w=168, h=34),
        _det("Connecting Flights", x=730, y=988, w=150, h=22),
    ]


def test_parse_pegasus_offers_extracts_visible_cards():
    query = LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 2, 15), date(2027, 2, 15)),
        direct_only=True,
    )
    offers = parse_pegasus_offers(
        _snap(_results_dets()),
        query=query,
        origin_airport=PEGASUS_PLACES["MOW"].fallback_airport,
        destination_airport=PEGASUS_PLACES["AYT"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 2
    first, second = offers
    assert first.source == "pegasus"
    assert first.carrier == "Pegasus Airlines"
    assert first.origin.code == "VKO"
    assert first.destination.code == "AYT"
    assert first.depart_local.isoformat() == "2027-02-15T04:10:00+03:00"
    assert first.arrive_local.isoformat() == "2027-02-15T08:45:00+03:00"
    assert first.price.amount_minor == 694800
    assert first.price.currency == "TRY"
    assert first.stops == 0
    assert first.baggage.checked_included is False
    assert first.passengers == 1
    assert first.cabin == Cabin.ECONOMY
    assert first.retrieved_at == _NOW
    assert first.evidence_ref == "pegasus-frame:321"
    assert first.confidence == pytest.approx(0.99)
    assert second.depart_local.isoformat() == "2027-02-15T15:20:00+03:00"
    assert second.arrive_local.isoformat() == "2027-02-15T19:55:00+03:00"
    assert second.price.amount_minor == 694800


def test_parse_pegasus_offers_handles_connecting_stop_flag_and_dot_price():
    dets = [
        _det("BAY", x=746, y=500, w=40, h=24),
        _det("ESB", x=1134, y=500, w=38, h=24),
        _det("1 Stop", x=920, y=505, w=70, h=22),
        _det("09:00", x=746, y=525, w=80, h=35),
        _det("12:30", x=1092, y=525, w=80, h=35),
        _det("3h 30m", x=910, y=531, w=100, h=22),
        _det("€4.500,00", x=1006, y=590, w=160, h=30),
    ]
    query = LegQuery("MOW", "AYT", DateRange(date(2027, 2, 15), date(2027, 2, 15)))
    offers = parse_pegasus_offers(
        _snap(dets),
        query=query,
        origin_airport=PEGASUS_PLACES["MOW"].fallback_airport,
        destination_airport=PEGASUS_PLACES["AYT"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 1
    assert offers[0].stops == 1
    assert offers[0].origin.code == "VKO"
    assert offers[0].arrive_local.hour == 12
    assert offers[0].price.amount_minor == 450000
    assert offers[0].price.currency == "EUR"


def test_parse_pegasus_offers_detects_via_airport_and_layover_as_connecting():
    dets = [
        _det("EVN", x=746, y=530, w=40, h=24),
        _det("HEL", x=1134, y=530, w=38, h=24),
        _det("03:15", x=746, y=558, w=80, h=35),
        _det("13:45", x=1092, y=558, w=80, h=35),
        _det("12h 30m", x=910, y=565, w=102, h=22),
        _det("Via SAW", x=748, y=650, w=74, h=22),
        _det("6 hours 25 minutes layover", x=930, y=650, w=200, h=22),
        _det("563.00 EUR", x=1000, y=710, w=150, h=30),
    ]
    query = LegQuery(
        "EVN",
        "HEL",
        DateRange(date(2027, 1, 15), date(2027, 1, 15)),
        direct_only=True,
    )
    offers = parse_pegasus_offers(
        _snap(dets),
        query=query,
        origin_airport=PEGASUS_PLACES["MOW"].fallback_airport,
        destination_airport=PEGASUS_PLACES["AYT"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert len(offers) == 1
    assert offers[0].stops == 1
    assert offers[0].price.amount_minor == 56300
    assert offers[0].price.currency == "EUR"


def test_live_pegasus_via_saw_fixture_is_connecting_not_direct():
    fixture = (
        Path(__file__).parents[1]
        / "vision"
        / "fixtures"
        / "live"
        / "pegasus_evn_hel_via_saw.json"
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
    snapshot = ScreenSnapshot(
        view=view,
        frame=FrameImage.from_view(view),
        detections=detections,
    )
    offers = parse_pegasus_offers(
        snapshot,
        query=LegQuery(
            "EVN",
            "HEL",
            DateRange(date(2027, 1, 15), date(2027, 1, 15)),
            direct_only=True,
        ),
        origin_airport=PEGASUS_PLACES["EVN"].fallback_airport,
        destination_airport=PEGASUS_PLACES["HEL"].fallback_airport,
        retrieved_at=_NOW,
    )
    assert offers
    assert all(offer.stops == 1 for offer in offers)
    assert {offer.price.amount_minor for offer in offers} == {56300}


class FakePegasusSession:
    def __init__(
        self,
        *,
        start_state="form",
        initial_month="February 2027",
        route_from=None,
        route_to=None,
    ):
        self.state = start_state
        self.route_from: str | None = route_from
        self.route_to: str | None = route_to
        self.focus_field: str | None = None
        self.typed = ""
        self.selected_day: int | None = None
        self.form_date: str | None = None
        self.calendar_header = initial_month
        self.search_day = 15
        self.actions: list[tuple[str, object]] = []
        self.waits: list[object] = []
        self.clear_order: list[str] = []
        self.display_w = 1080
        self.display_h = 2220

    def _form_dets(self):
        dets = [
            _det("SEARCH CHEAP FLIGHTS", x=840, y=744, w=238, h=26),
            _det("One-way", x=1000, y=408, w=64, h=22),
            _det("Departure date", x=746, y=583, w=144, h=22),
        ]
        if self.route_from is None:
            dets.append(_det("From", x=748, y=482, w=56, h=26))
        else:
            dets.append(_det(self.route_from, x=748, y=480, w=134, h=20))
            if self.route_to is not None:
                dets.append(_det(self.route_to, x=946, y=480, w=80, h=20))
        if self.form_date is not None:
            dets.append(_det(self.form_date, x=750, y=605, w=110, h=22))
        return dets

    def _route_dets(self):
        dets = [
            _det("Select Route", x=886, y=55, w=146, h=28),
            _det("From", x=726, y=131, w=52, h=23),
            _det("To", x=726, y=214, w=28, h=24),
        ]
        if self.route_from is None:
            dets.append(_det("Make a Selection", x=734, y=166, w=148, h=22))
        else:
            dets.append(_det(self.route_from, x=734, y=166, w=154, h=24))
        if self.route_to is None:
            dets.append(_det("Make a Selection", x=734, y=252, w=150, h=27))
        else:
            dets.append(_det(self.route_to, x=734, y=252, w=80, h=24))
        if self.typed:
            dets.append(_det(self.typed, x=730, y=248, w=90, h=28))
            dets.append(_det("Search Results", x=730, y=464, w=148, h=22))
            if self.typed == "Moscow":
                dets.append(_det("Moscow-Vnukovo", x=730, y=510, w=148, h=22))
            elif self.typed == "Tallinn":
                dets.append(_det("Tallinn", x=728, y=510, w=80, h=28))
            elif self.typed == "Antalya":
                dets.append(_det("Antalya", x=728, y=510, w=70, h=28))
                dets.append(_det("Türkiye", x=728, y=538, w=66, h=27))
        return dets

    def _calendar_dets(self):
        dets = [
            _det("Date Selection", x=876, y=55, w=166, h=28),
            _det("Departure Date", x=894, y=222, w=132, h=22),
            _det("Confirm Date", x=898, y=976, w=122, h=22),
        ]
        if self.calendar_header == "February 2027":
            dets.append(_det("February 2027", x=728, y=410, w=126, h=27))
            dets.append(_det(str(self.search_day), x=814, y=618, w=32, h=28))
            dets.append(_det("46", x=812, y=646, w=32, h=24))
        elif self.calendar_header == "January 2027":
            dets.append(_det("January 2027", x=726, y=730, w=118, h=28))
            dets.append(_det("9", x=820, y=811, w=16, h=22))
        if self.selected_day is not None and self.form_date:
            dets.append(_det(f"Dep - {self.form_date}", x=882, y=218, w=154, h=28))
        return dets

    def _snapshot(self):
        if self.state == "form":
            dets = self._form_dets()
        elif self.state == "route":
            dets = self._route_dets()
        elif self.state == "calendar":
            dets = self._calendar_dets()
        elif self.state == "results":
            dets = _results_dets()
        else:
            dets = [_det("Unknown screen", x=760, y=400, w=120, h=22)]
        view = _view()
        return ScreenSnapshot(
            view=view,
            frame=FrameImage.from_view(view),
            detections=tuple(dets),
        )

    def snapshot(self, **kwargs):
        return self._snapshot()

    def wait_for(self, anchor, *, timeout_s=10.0, poll_s=0.5):
        self.waits.append(anchor)
        snap = self._snapshot()
        if isinstance(anchor, TextTarget):
            text = anchor.query
            if anchor.mode == "regex":
                found = any(
                    det.text
                    and re.search(text, det.text, re.IGNORECASE) is not None
                    for det in snap.detections
                )
            else:
                found = snap.matching_text(text, mode=anchor.mode) is not None
        else:
            text = str(anchor)
            found = snap.matching_text(text, mode="contains") is not None
        if not found:
            raise AssertionError(
                f"fake wait_for missing {text!r} in state {self.state}"
            )
        return snap

    def tap_target(self, target, **kwargs):
        query = target.query if hasattr(target, "query") else str(target)
        self.actions.append(("tap_target", query))
        if self.state == "form" and (
            "Moscow-Vnukovo" in query or "From" in query or "To" in query
        ):
            self.state = "route"
        elif self.state == "route" and query in (
            "Moscow-Vnukovo",
            "Antalya",
            "Tallinn",
        ):
            if self.focus_field == "from" or (
                self.route_from is None and query == "Moscow-Vnukovo"
            ):
                self.route_from = str(query)
                self.typed = ""
                self.focus_field = None
            else:
                self.route_to = str(query)
                self.typed = ""
                self.focus_field = None
                self.state = "form"

    def tap_text(self, query, **kwargs):
        self.actions.append(("tap_text", query))
        if self.state == "route" and query == "Make a Selection":
            self.focus_field = "from" if self.route_from is None else "to"
            self.typed = ""
        elif self.state == "form" and query == "Departure date":
            self.state = "calendar"
        elif self.state == "calendar" and query == "Confirm Date":
            day = self.selected_day or self.search_day
            self.form_date = f"{day:02d}.02.2027"
            self.state = "form"
        elif self.state == "calendar" and query in ("X", "×"):
            self.state = "form"
        elif self.state == "results" and query in ("←", "<"):
            self.state = "form"
        elif self.state == "form" and query.startswith("SEARCH CHEAP"):
            self.state = "results"

    def type_text(self, value, **kwargs):
        self.actions.append(("type_text", value))
        self.typed = value

    def tap_display(self, dx, dy, **kwargs):
        self.actions.append(("tap_display", (round(dx), round(dy))))
        if self.state == "route":
            self.focus_field = "to" if dy >= 480 else "from"

    def press_key(self, code, count=1, **kwargs):
        name = getattr(code, "value", str(code))
        self.actions.append(("press_key", name, count))
        if self.state == "route" and name == "DEL":
            if self.focus_field == "to":
                self.clear_order.append("to")
                self.route_to = None
            elif self.focus_field == "from":
                self.clear_order.append("from")
                self.route_from = None
            self.typed = ""

    def tap_detection(self, detection, snapshot=None, **kwargs):
        self.actions.append(("tap_detection", detection.text))
        if self.state == "form" and detection.text in (
            "Moscow-Vnukovo",
            "From",
            "Yerevan",
            "Helsinki",
            "Antalya",
        ):
            self.state = "route"
        elif self.state == "calendar" and detection.text in ("X", "×"):
            self.state = "form"
        elif self.state == "calendar" and detection.text and detection.text.isdigit():
            self.selected_day = int(detection.text)
            day = self.selected_day
            self.form_date = f"{day:02d}.02.2027"

    def swipe_display(self, x1, y1, x2, y2, duration_ms=300, **kwargs):
        self.actions.append(("swipe", (round(x1), round(y1), round(x2), round(y2))))
        if self.state == "calendar" and y2 < y1:
            self.calendar_header = "February 2027"

    def park_home(self, **kwargs):
        self.actions.append(("park_home", None))

    def close(self):
        pass


def _january_calendar_dets():
    """Live-like Pegasus January 2027 grid: prices only on flight days."""
    return [
        _det("Date Selection", x=876, y=55, w=166, h=28),
        _det("X", x=1158, y=55, w=30, h=30),
        _det("Dep - 16.01.2027", x=880, y=216, w=156, h=34),
        _det("January 2027", x=730, y=305, w=114, h=22),
        _det("Sun", x=746, y=343, w=42, h=24),
        _det("Mon", x=804, y=345, w=50, h=22),
        _det("Tue", x=876, y=343, w=40, h=24),
        _det("Wed", x=938, y=343, w=46, h=24),
        _det("Thu", x=1006, y=343, w=42, h=28),
        _det("Fri", x=1076, y=343, w=30, h=26),
        _det("Sat", x=1134, y=343, w=38, h=24),
        _det("2", x=1146, y=383, w=18, h=22),
        _det("1", x=1082, y=395, w=16, h=21),
        _det("98", x=1140, y=406, w=30, h=26),
        _det("6", x=950, y=448, w=20, h=22),
        _det("9", x=1146, y=448, w=18, h=22),
        _det("3", x=756, y=460, w=18, h=22),
        _det("5", x=886, y=460, w=18, h=22),
        _det("7", x=1016, y=460, w=18, h=22),
        _det("8", x=1080, y=460, w=18, h=22),
        _det("4", x=822, y=462, w=18, h=20),
        _det("86", x=946, y=474, w=28, h=24),
        _det("66", x=1140, y=474, w=28, h=24),
        _det("13", x=946, y=514, w=28, h=26),
        _det("16", x=1140, y=514, w=30, h=24),
        _det("10", x=750, y=526, w=30, h=23),
        _det("11", x=816, y=526, w=28, h=25),
        _det("12", x=882, y=526, w=28, h=25),
        _det("14", x=1010, y=526, w=30, h=23),
        _det("15", x=1076, y=526, w=30, h=25),
        _det("46", x=946, y=540, w=28, h=23),
        _det("46", x=1140, y=540, w=30, h=25),
        _det("20", x=944, y=579, w=32, h=26),
        _det("23", x=1138, y=579, w=32, h=26),
        _det("17", x=750, y=591, w=30, h=26),
        _det("18", x=816, y=591, w=28, h=26),
        _det("19", x=880, y=591, w=28, h=26),
        _det("21", x=1010, y=591, w=28, h=28),
        _det("22", x=1074, y=591, w=32, h=26),
        _det("66", x=946, y=607, w=28, h=24),
        _det("86", x=1140, y=607, w=30, h=24),
        _det("27", x=944, y=645, w=32, h=26),
        _det("30", x=1140, y=645, w=30, h=26),
        _det("24", x=748, y=657, w=32, h=25),
        _det("25", x=814, y=657, w=32, h=25),
        _det("29", x=1074, y=657, w=30, h=25),
        _det("26", x=878, y=659, w=32, h=23),
        _det("28", x=1010, y=659, w=30, h=23),
        _det("67", x=948, y=675, w=22, h=19),
        _det("66", x=1140, y=673, w=30, h=25),
        _det("31", x=748, y=724, w=30, h=26),
    ]


class JanCalendarSession(FakePegasusSession):
    def _calendar_dets(self):
        return _january_calendar_dets()

    def _snapshot(self):
        if self.state == "calendar":
            return _snap(
                _january_calendar_dets(),
                jpeg=_CALENDAR_JPG.read_bytes(),
            )
        return super()._snapshot()


def test_pegasus_calendar_visual_signals_classify_live_january_calendar():
    snapshot = _snap(
        _january_calendar_dets(), jpeg=_CALENDAR_JPG.read_bytes()
    )
    calendar = PegasusCalendarSnapshot(snapshot)

    flight = calendar.assess_day(date(2027, 1, 13))
    assert flight is not None
    assert flight.kind is CalendarDayKind.FLIGHT
    assert flight.price_detection is not None
    assert flight.signals.bold is True
    assert flight.signals.price_ink is True

    selected = calendar.assess_day(date(2027, 1, 16))
    assert selected is not None
    assert selected.kind is CalendarDayKind.FLIGHT
    assert selected.signals.selected is True
    assert selected.signals.price_ink is True

    no_flight = calendar.assess_day(date(2027, 1, 17))
    assert no_flight is not None
    assert no_flight.kind is CalendarDayKind.NO_FLIGHT
    assert no_flight.price_detection is None
    assert no_flight.signals.bold is False
    assert no_flight.signals.price_ink is False

    no_flight_31 = calendar.assess_day(date(2027, 1, 31))
    assert no_flight_31 is not None
    assert no_flight_31.kind is CalendarDayKind.NO_FLIGHT
    assert no_flight_31.signals.bold is False
    assert no_flight_31.signals.price_ink is False


def test_pegasus_calendar_month_viewport_content_from_live_fixture():
    snapshot = _snap(
        _january_calendar_dets(), jpeg=_CALENDAR_JPG.read_bytes()
    )
    calendar = PegasusCalendarSnapshot(snapshot)
    content = calendar.month_viewport_content(date(2027, 1, 1))
    assert content is not None
    assert content.content_top == pytest.approx(305.0)
    assert content.content_bottom > 740.0
    plan = plan_calendar_centering(content, tolerance_px=20.0)
    assert plan.fits is True
    assert plan.margins_ok is True


def test_pegasus_places_include_ankara_esb():
    place = PEGASUS_PLACES["ESB"]
    assert place.search_text == "Ankara"
    assert place.display_text == "Ankara"
    assert place.fallback_airport.code == "ESB"
    assert place.fallback_airport.city == "ESB"


def _esb_dec_jan_calendar_snapshot():
    fixture = (
        Path(__file__).parents[1]
        / "vision"
        / "fixtures"
        / "live"
        / "pegasus_esb_tll_calendar_dec_jan"
    )
    raw = json.loads(fixture.with_suffix(".json").read_text(encoding="utf-8"))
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
    view = _view(jpeg=fixture.with_suffix(".jpg").read_bytes())
    return ScreenSnapshot(
        view=view,
        frame=FrameImage.from_view(view),
        detections=detections,
    )


def test_pegasus_esb_calendar_dec_jan_fixture_geometry():
    snapshot = _esb_dec_jan_calendar_snapshot()
    calendar = PegasusCalendarSnapshot(snapshot)
    assert calendar.visible_month_keys == ((2026, 12), (2027, 1))
    assert calendar.currency_label == "EUR"
    content = calendar.month_viewport_content(date(2027, 1, 1))
    assert content is not None
    assert content.content_top == pytest.approx(734.0)
    assert content.content_bottom > 1180.0
    plan = plan_calendar_centering(content, tolerance_px=42.0, margin_px=10.0)
    assert plan.fits is True
    assert plan.margins_ok is False
    assert plan.complete is False
    assert plan.delta_px > 0


def test_pegasus_calendar_reports_currency_label():
    eur_dets = [
        *_january_calendar_dets(),
        _det("AYT — TLL listed with prices EUR .", x=770, y=897, w=270, h=26),
    ]
    eur_calendar = PegasusCalendarSnapshot(
        _snap(eur_dets, jpeg=_CALENDAR_JPG.read_bytes())
    )
    assert eur_calendar.currency_label == "EUR"
    tl_dets = [
        *_january_calendar_dets(),
        _det("AYT — TLL listed with prices TL .", x=770, y=897, w=270, h=26),
    ]
    tl_calendar = PegasusCalendarSnapshot(
        _snap(tl_dets, jpeg=_CALENDAR_JPG.read_bytes())
    )
    assert tl_calendar.currency_label == "TL"


def test_pegasus_calendar_accepts_eur_and_try_price_formats():
    for price_text in ("46", "5,600", "12,326", "2.636,00", "5,600 TL", "₺5.600"):
        dets = [
            _det(price_text, x=1140, y=540, w=60, h=25)
            if det.text == "46" and det.box[0] == 1140
            else det
            for det in _january_calendar_dets()
        ]
        calendar = PegasusCalendarSnapshot(
            _snap(dets, jpeg=_CALENDAR_JPG.read_bytes())
        )
        assessment = calendar.assess_day(date(2027, 1, 16))
        assert assessment is not None
        assert assessment.price_detection is not None
        assert assessment.price_detection.text == price_text
        assert assessment.kind is CalendarDayKind.FLIGHT


def test_pegasus_calendar_safe_viewport_accepts_try_price_card():
    dets = [
        *_january_calendar_dets(),
        _det("5,600 TL", x=880, y=244, w=120, h=22),
    ]
    calendar = PegasusCalendarSnapshot(
        _snap(dets, jpeg=_CALENDAR_JPG.read_bytes())
    )
    content = calendar.month_viewport_content(date(2027, 1, 1))
    assert content is not None
    assert content.viewport.safe_top >= 270.0


def test_pegasus_calendar_parses_selection_ring_day_token():
    dets = [
        _det("(13", x=942, y=514, w=34, h=25) if det.text == "13" else det
        for det in _january_calendar_dets()
    ]
    calendar = PegasusCalendarSnapshot(
        _snap(dets, jpeg=_CALENDAR_JPG.read_bytes())
    )
    day_det = calendar.locate_day(date(2027, 1, 13))
    assert day_det is not None and day_det.text == "(13"
    assessment = calendar.assess_day(date(2027, 1, 13))
    assert assessment is not None
    assert assessment.kind is CalendarDayKind.FLIGHT


def test_pegasus_calendar_price_ignores_next_week_day_number():
    dets = [
        _det("24", x=748, y=640, w=32, h=25) if det.text == "24" else det
        for det in _january_calendar_dets()
    ]
    calendar = PegasusCalendarSnapshot(
        _snap(dets, jpeg=_CALENDAR_JPG.read_bytes())
    )
    day_det = calendar.locate_day(date(2027, 1, 17))
    assert day_det is not None and day_det.text == "17"
    assert calendar.find_price(day_det) is None
    assessment = calendar.assess_day(date(2027, 1, 17))
    assert assessment is not None
    assert assessment.kind is CalendarDayKind.NO_FLIGHT


def test_pegasus_calendar_bold_date_survives_missed_ocr_price():
    dets = [
        det
        for det in _january_calendar_dets()
        if not (det.text == "46" and det.box[0] == 946 and det.box[1] == 540)
    ]
    calendar = PegasusCalendarSnapshot(
        _snap(dets, jpeg=_CALENDAR_JPG.read_bytes())
    )
    assessment = calendar.assess_day(date(2027, 1, 13))
    assert assessment is not None
    assert assessment.signals.bold is True
    # Image still shows the price ink, so visual confirmation keeps it flight.
    assert assessment.signals.price_ink is True
    assert assessment.kind is CalendarDayKind.FLIGHT


def test_pegasus_calendar_bold_without_price_marker_is_ambiguous():
    signals = DayVisualSignals(
        selected=False,
        bold=True,
        boldness_ratio=0.45,
        price_ink=False,
        price_ink_pixels=0,
    )
    assert (
        PegasusCalendarSnapshot._classify(None, signals)
        is CalendarDayKind.AMBIGUOUS
    )


def test_pegasus_calendar_price_marker_wins_over_regular_weight():
    signals = DayVisualSignals(
        selected=False,
        bold=False,
        boldness_ratio=0.0,
        price_ink=True,
        price_ink_pixels=120,
    )
    assert (
        PegasusCalendarSnapshot._classify(None, signals)
        is CalendarDayKind.FLIGHT
    )


def test_pegasus_select_date_skips_no_flight_day_and_closes_picker():
    session = JanCalendarSession()
    flow = PegasusFlow(session)
    with pytest.raises(PegasusNoFlightDate, match="2027-01-17"):
        flow.select_date(date(2027, 1, 17))
    assert session.state == "form"
    assert ("tap_detection", "X") in session.actions


def test_pegasus_month_scan_classifies_all_days_with_one_picker_open():
    session = JanCalendarSession(
        route_from="Antalya", route_to="Tallinn"
    )
    source = PegasusQuoteSource(
        session, clock=lambda: _NOW, manage_preferences=False
    )
    days = [date(2027, 1, day) for day in range(1, 32)]
    kinds = source.calendar_day_kinds("AYT", "TLL", days)
    assert [
        day.day for day in days if kinds[day] is CalendarDayKind.FLIGHT
    ] == [2, 6, 9, 13, 16, 20, 23, 27, 30]
    assert [
        day.day for day in days if kinds[day] is CalendarDayKind.NO_FLIGHT
    ] == [1, 3, 4, 5, 7, 8, 10, 11, 12, 14, 15, 17, 18, 19, 21, 22, 24, 25, 26, 28, 29, 31]
    assert session.state == "form"
    assert session.actions.count(("tap_text", "Departure date")) == 1
    assert session.actions.count(("tap_detection", "X")) == 1
    assert not any(action[0] == "tap_detection" and action[1] == "Confirm Date" for action in session.actions)


def test_pegasus_source_flows_guest_search_through_quote_source():
    session = FakePegasusSession()
    source = PegasusQuoteSource(
        session, clock=lambda: _NOW, manage_preferences=False
    )
    assert isinstance(source, QuoteSource)
    query = LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 2, 15), date(2027, 2, 15)),
        direct_only=True,
    )
    batch = source.quotes(query)
    assert batch.source == "pegasus"
    assert batch.query == query
    assert batch.retrieved_at == _NOW
    assert len(batch.offers) == 2
    assert batch.offers[0].depart_local.date() == date(2027, 2, 15)
    assert batch.offers[0].price.currency == "TRY"
    assert batch.coverage.requested_dates == (date(2027, 2, 15),)
    assert batch.coverage.searched_dates == (date(2027, 2, 15),)
    assert batch.coverage.filters_approximate is True
    assert "single day" in batch.coverage.notes[0]
    assert "TRY" in batch.coverage.notes[0]
    assert ("type_text", "Moscow") in session.actions
    assert ("type_text", "Antalya") in session.actions
    assert ("tap_detection", "15") in session.actions
    assert ("tap_detection", "One-way") in session.actions


def test_pegasus_route_change_clears_destination_before_origin():
    session = FakePegasusSession(
        route_from="Moscow-Vnukovo", route_to="Antalya"
    )
    source = PegasusQuoteSource(
        session, clock=lambda: _NOW, manage_preferences=False
    )
    query = LegQuery(
        "AYT",
        "TLL",
        DateRange(date(2027, 2, 15), date(2027, 2, 15)),
        direct_only=True,
    )
    batch = source.quotes(query)
    assert batch.source == "pegasus"
    assert session.state == "results"
    assert session.clear_order[:2] == ["to", "from"]
    assert ("type_text", "Antalya") in session.actions
    assert ("type_text", "Tallinn") in session.actions
    assert session.actions.index(("type_text", "Antalya")) < session.actions.index(
        ("type_text", "Tallinn")
    )


def test_pegasus_route_skips_picker_when_form_already_matches():
    session = FakePegasusSession(
        route_from="Antalya", route_to="Tallinn"
    )
    source = PegasusQuoteSource(
        session, clock=lambda: _NOW, manage_preferences=False
    )
    query = LegQuery(
        "AYT",
        "TLL",
        DateRange(date(2027, 2, 15), date(2027, 2, 15)),
        direct_only=True,
    )
    batch = source.quotes(query)
    assert batch.source == "pegasus"
    assert session.state == "results"
    assert session.clear_order == []
    assert not any(action[0] == "type_text" for action in session.actions)
    assert not any(
        action == ("tap_target", "Antalya") for action in session.actions
    )


def test_pegasus_return_to_search_form_from_results_and_date_picker():
    source = PegasusQuoteSource(
        FakePegasusSession(start_state="results"),
        clock=lambda: _NOW,
        manage_preferences=False,
    )
    snapshot = source.return_to_search_form()
    assert snapshot.matching_text("SEARCH CHEAP FLIGHTS", mode="contains")
    assert source._session.state == "form"
    source = PegasusQuoteSource(
        FakePegasusSession(start_state="calendar"),
        clock=lambda: _NOW,
        manage_preferences=False,
    )
    snapshot = source.return_to_search_form()
    assert snapshot.matching_text("SEARCH CHEAP FLIGHTS", mode="contains")
    assert source._session.state == "form"


def test_pegasus_source_scrolls_calendar_to_target_month():
    session = FakePegasusSession(initial_month="January 2027")
    source = PegasusQuoteSource(
        session, clock=lambda: _NOW, manage_preferences=False
    )
    query = LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 2, 15), date(2027, 2, 15)),
    )
    batch = source.quotes(query)
    assert len(batch.offers) == 2
    assert any(action[0] == "swipe" for action in session.actions)
    assert ("tap_detection", "15") in session.actions


def test_pegasus_source_applies_exact_local_constraints_after_parse():
    session = FakePegasusSession()
    source = PegasusQuoteSource(
        session, clock=lambda: _NOW, manage_preferences=False
    )
    query = LegQuery(
        "MOW",
        "AYT",
        DateRange(date(2027, 2, 15), date(2027, 2, 15)),
        departure_window=TimeWindow(time(9, 0), time(12, 0)),
    )
    batch = source.quotes(query)
    assert batch.offers == ()
    assert batch.coverage.requested_dates == (date(2027, 2, 15),)


def test_pegasus_source_rejects_invalid_mvp_queries_and_missing_form():
    session = FakePegasusSession()
    source = PegasusQuoteSource(
        session, clock=lambda: _NOW, manage_preferences=False
    )
    with pytest.raises(PegasusUnsupportedQuery, match="single-day"):
        source.quotes(
            LegQuery("MOW", "AYT", DateRange(date(2027, 2, 1), date(2027, 2, 28)))
        )
    with pytest.raises(PegasusUnsupportedQuery, match="passenger"):
        source.quotes(
            LegQuery(
                "MOW",
                "AYT",
                DateRange(date(2027, 2, 15), date(2027, 2, 15)),
                passengers=2,
            )
        )
    with pytest.raises(PegasusUnsupportedQuery, match="place"):
        source.quotes(
            LegQuery("MOW", "XXX", DateRange(date(2027, 2, 15), date(2027, 2, 15)))
        )
    missing_form = PegasusQuoteSource(
        FakePegasusSession(start_state="unknown"),
        clock=lambda: _NOW,
        manage_preferences=False,
    )
    with pytest.raises(PegasusAutomationError, match="search form"):
        missing_form.quotes(
            LegQuery("MOW", "AYT", DateRange(date(2027, 2, 15), date(2027, 2, 15)))
        )


class FakePrefsSession:
    def __init__(self, *, language="Turkish", currency="TL") -> None:
        self.state = "form"
        self.language = language
        self.currency = currency
        self.actions: list[str] = []
        self.display_w = 1080
        self.display_h = 2220

    def _dets(self):
        if self.state == "form":
            return [_det("SEARCH CHEAP FLIGHTS", x=840, y=800, w=240, h=26)]
        if self.state == "more":
            return [_det("More", x=900, y=50), _det("Settings", x=768, y=142)]
        if self.state == "settings":
            return [
                _det("Settings", x=900, y=50),
                _det("Language Selection", x=776, y=150),
                _det(self.language, x=776, y=182),
                _det("Currency", x=772, y=248),
                _det(self.currency, x=776, y=283),
                _det("Home", x=740, y=992),
            ]
        if self.state == "language_sheet":
            return [
                _det("Language Selection", x=728, y=700),
                _det("Turkish", x=788, y=850),
                _det("English", x=788, y=920),
            ]
        return [
            _det("Currency", x=726, y=726),
            _det("DKK", x=1048, y=786),
            _det("TL", x=818, y=790),
            _det("EUR", x=816, y=851),
            _det("USD", x=930, y=980),
        ]

    def snapshot(self):
        view = _view()
        return ScreenSnapshot(
            view=view,
            frame=FrameImage.from_view(view),
            detections=tuple(self._dets()),
        )

    def wait_for(self, anchor, *, timeout_s=10.0, poll_s=0.5):
        snap = self.snapshot()
        text = anchor.query if hasattr(anchor, "query") else str(anchor)
        if snap.matching_text(text, mode="contains") is None:
            raise AssertionError(
                f"fake wait_for missing {text!r} in state {self.state}"
            )
        return snap

    def tap_text(self, query, **kwargs):
        self.actions.append(query)
        if self.state == "form" and query == "More":
            self.state = "more"
        elif self.state == "more" and query == "Settings":
            self.state = "settings"
        elif self.state == "settings" and query == "Language Selection":
            self.state = "language_sheet"
        elif self.state == "language_sheet" and query == "English":
            self.language = "English"
            self.state = "settings"
        elif self.state == "settings" and query == "Currency":
            self.state = "currency_sheet"
        elif self.state == "currency_sheet" and query == "EUR":
            self.currency = "EUR"
            self.state = "settings"
        elif self.state == "settings" and query == "Home":
            self.state = "form"


def test_pegasus_ensure_preferences_selects_english_and_eur():
    session = FakePrefsSession(language="Turkish", currency="TL")
    source = PegasusQuoteSource(session, clock=lambda: _NOW)
    source.ensure_preferences()
    assert session.language == "English"
    assert session.currency == "EUR"
    assert session.state == "form"
    assert session.actions == [
        "More",
        "Settings",
        "Language Selection",
        "English",
        "Currency",
        "EUR",
        "Home",
    ]


def test_pegasus_ensure_preferences_is_idempotent_when_already_set():
    session = FakePrefsSession(language="English", currency="EUR")
    source = PegasusQuoteSource(session, clock=lambda: _NOW)
    source.ensure_preferences()
    assert session.actions == ["More", "Settings", "Home"]
    assert session.state == "form"
