"""Generic calendar viewport centering geometry and loop tests."""

from __future__ import annotations

from farm.apps.calendar_viewport import (
    CalendarContent,
    CalendarViewport,
    center_calendar_viewport,
    plan_calendar_centering,
)


def _content(
    *,
    safe_top=200.0,
    safe_bottom=800.0,
    content_top=300.0,
    content_bottom=600.0,
) -> CalendarContent:
    return CalendarContent(
        viewport=CalendarViewport(safe_top=safe_top, safe_bottom=safe_bottom),
        content_top=content_top,
        content_bottom=content_bottom,
    )


def test_plan_calendar_centering_complete_when_centered_and_fits():
    plan = plan_calendar_centering(
        _content(content_top=350.0, content_bottom=650.0)
    )
    assert plan.fits is True
    assert plan.margins_ok is True
    assert plan.within_tolerance is True
    assert plan.complete is True
    assert plan.delta_px == 0.0


def test_plan_calendar_centering_delta_sign_and_margin_checks():
    below = plan_calendar_centering(
        _content(
            safe_top=200.0,
            safe_bottom=800.0,
            content_top=500.0,
            content_bottom=795.0,
        )
    )
    assert below.delta_px > 0
    assert below.margins_ok is False
    assert below.complete is False

    above = plan_calendar_centering(
        _content(
            safe_top=200.0,
            safe_bottom=800.0,
            content_top=205.0,
            content_bottom=405.0,
        )
    )
    assert above.delta_px < 0
    assert above.margins_ok is False
    assert above.complete is False


def test_plan_calendar_centering_rejects_content_taller_than_safe_area():
    plan = plan_calendar_centering(
        _content(
            safe_top=200.0,
            safe_bottom=800.0,
            content_top=220.0,
            content_bottom=790.0,
        ),
        margin_px=20.0,
    )
    assert plan.fits is False
    assert plan.complete is False


class _FakeSession:
    def snapshot(self):
        return object()


def test_center_calendar_viewport_scrolls_until_complete():
    session = _FakeSession()
    states = [
        _content(content_top=500.0, content_bottom=750.0),
        _content(content_top=300.0, content_bottom=600.0),
        _content(content_top=350.0, content_bottom=650.0),
    ]
    index = {"i": 0}
    deltas: list[float] = []

    def observe(_snapshot):
        return states[min(index["i"], len(states) - 1)]

    def scroll(_session, _snapshot, _content, plan):
        deltas.append(plan.delta_px)
        index["i"] += 1

    result = center_calendar_viewport(
        session, observe, scroll=scroll, max_attempts=4
    )
    assert result.attempts == 3
    assert result.plan.complete is True
    assert len(deltas) == 2
    assert deltas[0] > 0
    assert deltas[1] < 0


def test_center_calendar_viewport_nudges_when_target_not_visible():
    session = _FakeSession()
    states: list[CalendarContent | None] = [
        None,
        _content(content_top=350.0, content_bottom=650.0),
    ]
    index = {"i": 0}
    nudges: list[int] = []

    def observe(_snapshot):
        return states[index["i"]]

    def nudge(_snapshot):
        nudges.append(index["i"])
        index["i"] += 1

    result = center_calendar_viewport(
        session, observe, nudge_missing=nudge, max_attempts=3
    )
    assert result.attempts == 2
    assert nudges == [0]
