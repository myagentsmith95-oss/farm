"""Tutu fare-calendar grid parser and directed-market scan flow."""

from __future__ import annotations

from datetime import date, datetime, timezone

import cv2
import numpy as np
import pytest

from farm.apps.calendar_viewport import plan_calendar_centering
from farm.apps.session import ScreenSnapshot
from farm.apps.tutu_calendar import (
    TutuCalendarSource,
    parse_tutu_calendar,
    parse_tutu_month,
    visible_tutu_months,
)
from farm.apps.tutu_calendar_view import TutuCalendarSnapshot
from farm.travel.calendar import ObservationStatus
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection, FrameImage

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()
_NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
_COLUMNS = (758.0, 824.0, 890.0, 956.0, 1022.0, 1088.0, 1155.0)
_DAY_ROW0 = 423.0
_DAY_ROW1 = 497.0
_PRICE_DELTA = 21.0


def _view(area=(713, 0, 1206, 1079), captured_ns=777):
    return FrameView(
        jpeg=_JPEG,
        width=1920,
        height=1080,
        area=area,
        source="TEST",
        captured_ns=captured_ns,
    )


def _det(
    text: str,
    *,
    cx: float = 900.0,
    cy: float = 300.0,
    w: float = 40.0,
    h: float = 22.0,
    score: float = 0.99,
) -> Detection:
    return Detection(
        box=(cx - w / 2, cy - h / 2, w, h),
        score=score,
        text=text,
        label=text,
        engine="fake",
    )


def _calendar_snapshot() -> ScreenSnapshot:
    dets = [
        _det("Даты поездки", cx=820, cy=126, w=186, h=27),
        _det("Январь 2027", cx=785, cy=376, w=122, h=22),
        # Row 0: Jan 2027 starts on Friday (col 4); deliberately omit day "1"
        # so its price must be assigned by grid geometry.
        _det("2", cx=_COLUMNS[5], cy=_DAY_ROW0, w=16, h=22),
        _det("3", cx=_COLUMNS[6], cy=_DAY_ROW0, w=16, h=22),
        _det("19 990", cx=_COLUMNS[4], cy=_DAY_ROW0 + _PRICE_DELTA, w=48),
        _det("30 620", cx=_COLUMNS[5], cy=_DAY_ROW0 + _PRICE_DELTA, w=48),
        _det("19 990", cx=_COLUMNS[6], cy=_DAY_ROW0 + _PRICE_DELTA, w=48),
        # Row 1: days 4..10, day 6 has a cell but no price (unavailable).
        _det("4", cx=_COLUMNS[0], cy=_DAY_ROW1, w=16, h=20),
        _det("5", cx=_COLUMNS[1], cy=_DAY_ROW1, w=16, h=20),
        _det("6", cx=_COLUMNS[2], cy=_DAY_ROW1, w=16, h=20),
        _det("7", cx=_COLUMNS[3], cy=_DAY_ROW1, w=16, h=20),
        _det("8", cx=_COLUMNS[4], cy=_DAY_ROW1, w=16, h=20),
        _det("9", cx=_COLUMNS[5], cy=_DAY_ROW1, w=16, h=20),
        _det("10", cx=_COLUMNS[6], cy=_DAY_ROW1, w=24, h=20),
        _det("19 010", cx=_COLUMNS[0], cy=_DAY_ROW1 + _PRICE_DELTA, w=48),
        _det("16 875", cx=_COLUMNS[1], cy=_DAY_ROW1 + _PRICE_DELTA, w=48),
        _det("9 181", cx=_COLUMNS[3], cy=_DAY_ROW1 + _PRICE_DELTA, w=48),
        _det("8 065", cx=_COLUMNS[4], cy=_DAY_ROW1 + _PRICE_DELTA, w=48),
        _det("8 065", cx=_COLUMNS[5], cy=_DAY_ROW1 + _PRICE_DELTA, w=48),
        _det("8 065", cx=_COLUMNS[6], cy=_DAY_ROW1 + _PRICE_DELTA, w=48),
        _det("OT 39134P", cx=800, cy=975, w=126, h=34),
    ]
    view = _view()
    return ScreenSnapshot(
        view=view,
        frame=FrameImage.from_view(view),
        detections=tuple(dets),
    )


def test_parse_tutu_calendar_assigns_prices_by_grid_geometry():
    snapshot = _calendar_snapshot()
    assert visible_tutu_months(snapshot) == ((2027, 1),)
    observations = parse_tutu_calendar(
        snapshot,
        origin_city="mow",
        destination_city="hel",
        source="tutu",
        observed_at=_NOW,
    )
    by_date = {item.travel_date: item for item in observations}
    assert set(by_date) == {date(2027, 1, day) for day in range(1, 11)}
    first = by_date[date(2027, 1, 1)]
    assert first.status is ObservationStatus.OBSERVED
    assert first.price is not None
    assert first.price.amount_minor == 1999000
    assert first.price.currency == "RUB"
    assert first.origin_city == "MOW"
    assert first.destination_city == "HEL"
    assert first.evidence_ref == "tutu-frame:777"
    assert "price assigned by calendar grid geometry" in first.notes
    assert by_date[date(2027, 1, 2)].price is not None
    assert by_date[date(2027, 1, 2)].price.amount_minor == 3062000
    unavailable = by_date[date(2027, 1, 6)]
    assert unavailable.status is ObservationStatus.UNAVAILABLE
    assert unavailable.price is None
    assert by_date[date(2027, 1, 10)].price is not None
    assert by_date[date(2027, 1, 10)].price.amount_minor == 806500


def _scaled_calendar_snapshot(factor: float) -> ScreenSnapshot:
    base = _calendar_snapshot()
    area = tuple(int(value * factor) for value in (713, 0, 1206, 1079))
    view = FrameView(
        jpeg=_JPEG,
        width=int(1920 * factor),
        height=int(1080 * factor),
        area=area,  # type: ignore[arg-type]
        source="TEST",
        captured_ns=778,
    )
    detections = tuple(
        Detection(
            box=tuple(value * factor for value in det.box),  # type: ignore[arg-type]
            score=det.score,
            text=det.text,
            label=det.label,
            engine=det.engine,
        )
        for det in base.detections
    )
    return ScreenSnapshot(
        view=view,
        frame=FrameImage.from_view(view),
        detections=detections,
    )


def test_tutu_calendar_snapshot_measures_month_for_viewport_centering():
    snapshot = _calendar_snapshot()
    calendar = TutuCalendarSnapshot(snapshot)
    content = calendar.month_viewport_content(date(2027, 1, 1))
    assert content is not None
    assert content.content_top == pytest.approx(365.0)
    assert content.viewport.safe_top < content.content_top
    assert content.content_bottom < content.viewport.safe_bottom
    plan = plan_calendar_centering(content, tolerance_px=28.0, margin_px=10.0)
    assert plan.complete is True
    assert calendar.locate_day(date(2027, 1, 10)) is not None


def test_tutu_calendar_locate_day_rejects_same_number_in_other_column():
    base = _calendar_snapshot()
    wrong_column = _det("10", cx=_COLUMNS[0], cy=_DAY_ROW1, w=24, h=20)
    view = base.view
    snapshot = ScreenSnapshot(
        view=view,
        frame=base.frame,
        detections=(*base.detections, wrong_column),
    )
    calendar = TutuCalendarSnapshot(snapshot)
    found = calendar.locate_day(date(2027, 1, 10))
    assert found is not None
    assert found.center[0] == pytest.approx(_COLUMNS[6], abs=2.0)


def test_tutu_calendar_parser_is_scale_invariant():
    base = _calendar_snapshot()
    scaled = _scaled_calendar_snapshot(2.0)
    results = []
    for snapshot in (base, scaled):
        observations = parse_tutu_calendar(
            snapshot,
            origin_city="MOW",
            destination_city="HEL",
            source="tutu",
            observed_at=_NOW,
        )
        results.append(
            {
                item.travel_date: (
                    item.status,
                    item.price.amount_minor if item.price else None,
                    item.price.currency if item.price else None,
                )
                for item in observations
            }
        )
    assert results[0] == results[1]
    assert all(
        value[2] in (None, "RUB") for value in results[0].values()
    )


def test_parse_tutu_month_extracts_only_requested_month():
    observations = parse_tutu_month(
        _calendar_snapshot(),
        year=2027,
        month=1,
        origin_city="MOW",
        destination_city="HEL",
        source="tutu",
        observed_at=_NOW,
    )
    assert len(observations) == 10
    assert all(item.travel_date.month == 1 for item in observations)


class FakeCalendarSession:
    display_w = 1080
    display_h = 2220

    def __init__(self) -> None:
        self.state = "form"
        self.typed = ""
        self.origin = None
        self.destination = None
        self.actions: list[tuple[str, object]] = []

    def _form_snapshot(self) -> ScreenSnapshot:
        view = _view(captured_ns=11)
        dets = (
            _det("Откуда", cx=778, cy=398),
            _det("Куда", cx=770, cy=482),
            _det("Когда", cx=773, cy=562),
            _det("Найти билеты", cx=960, cy=750),
        )
        return ScreenSnapshot(
            view=view, frame=FrameImage.from_view(view), detections=dets
        )

    def _picker_snapshot(self) -> ScreenSnapshot:
        view = _view(captured_ns=12)
        dets = [
            _det("Введите или выберите город", cx=880, cy=143),
            _det(self.typed or "Search", cx=830, cy=190),
        ]
        if self.typed == "Moscow":
            dets.append(_det("Москва", cx=820, cy=240))
        elif self.typed == "Antalya":
            dets.append(_det("Анталья", cx=820, cy=240))
        return ScreenSnapshot(
            view=view, frame=FrameImage.from_view(view), detections=tuple(dets)
        )

    def snapshot(self) -> ScreenSnapshot:
        if self.state in ("origin_picker", "destination_picker"):
            return self._picker_snapshot()
        if self.state == "calendar":
            return _calendar_snapshot()
        return self._form_snapshot()

    def wait_for(
        self,
        anchor,
        *,
        timeout_s=10.0,
        poll_s=0.5,
        region=None,
        display_region=None,
        settle_first=False,
    ):
        del timeout_s, poll_s, region, display_region, settle_first
        query = anchor.query if hasattr(anchor, "query") else str(anchor)
        snap = self.snapshot()
        found = any(
            det.text and query.casefold() in det.text.casefold()
            for det in snap.detections
        )
        if not found:
            raise AssertionError(f"fake wait_for missing {query!r} in {self.state}")
        return snap

    def tap_text(
        self,
        query,
        *,
        snapshot=None,
        exact=False,
        region=None,
        timeout_s=10.0,
        settle_s=0.3,
    ):
        del snapshot, exact, region, timeout_s, settle_s
        self.actions.append(("tap_text", query))
        if query == "Откуда":
            self.state = "origin_picker"
            self.typed = ""
        elif query == "Куда":
            self.state = "destination_picker"
            self.typed = ""
        elif query == "Москва":
            self.origin = "MOW"
            self.state = "form"
        elif query == "Анталья":
            self.destination = "AYT"
            self.state = "form"
        elif query == "Когда":
            self.state = "calendar"

    def type_text(self, value, *, settle_s=0.2, guard_snapshot=None):
        del settle_s, guard_snapshot
        self.actions.append(("type_text", value))
        self.typed = value

    def swipe_display(
        self,
        x1,
        y1,
        x2,
        y2,
        duration_ms=300,
        *,
        settle_s=0.3,
        guard=True,
        guard_snapshot=None,
    ):
        del x1, x2, duration_ms, settle_s, guard, guard_snapshot
        self.actions.append(("swipe", (round(y1), round(y2))))

    def wait_settled(
        self, *, timeout_s=4.0, poll_s=0.2, stable_reads=3, threshold=2.0
    ):
        del timeout_s, poll_s, stable_reads, threshold
        self.actions.append(("settled", None))

    def tap_detection(self, detection, snapshot=None, *, settle_s=0.3):
        del snapshot, settle_s
        self.actions.append(("tap_detection", detection.text))


def test_tutu_calendar_source_scans_directed_market_and_fills_failed_dates():
    session = FakeCalendarSession()
    source = TutuCalendarSource(
        session,
        seat="seat2",
        clock=lambda: _NOW,
        sleep=lambda _s: None,
    )
    run = source.scan("MOW", "AYT", date(2027, 1, 1), date(2027, 1, 11))
    assert run.source == "tutu"
    assert (run.origin_city, run.destination_city) == ("MOW", "AYT")
    assert run.seat == "seat2"
    assert run.retrieved_at == _NOW
    assert len(run.observations) == 11
    by_date = {item.travel_date: item for item in run.observations}
    assert by_date[date(2027, 1, 1)].status is ObservationStatus.OBSERVED
    assert by_date[date(2027, 1, 6)].status is ObservationStatus.UNAVAILABLE
    missing = by_date[date(2027, 1, 11)]
    assert missing.status is ObservationStatus.FAILED
    assert missing.price is None
    assert "date not seen in calendar scan" in missing.notes
    assert ("type_text", "Moscow") in session.actions
    assert ("type_text", "Antalya") in session.actions
    assert not any(action[0] == "swipe" for action in session.actions)
