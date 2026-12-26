"""Generic viewport centering for calendar and date-picker screens.

Applications differ in how they mark month headers and rows, but the centering
problem is the same: put the full target month inside the safe area between
fixed top/bottom chrome, with every row visible and the content block vertically
centered. App adapters provide a measurement callback; this module owns the
geometry plan and proportional touch scrolling.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from farm.apps.motion import swipe_with_progress
from farm.apps.session import AppSession, ScreenSnapshot, ScreenTimeoutError


class CalendarViewportError(RuntimeError):
    """Calendar content could not be placed inside the safe viewport."""


@dataclass(frozen=True)
class CalendarViewport:
    """Safe vertical area between fixed top chrome and fixed bottom chrome."""

    safe_top: float
    safe_bottom: float

    def __post_init__(self) -> None:
        if self.safe_bottom <= self.safe_top:
            raise ValueError("safe_bottom must be greater than safe_top")


@dataclass(frozen=True)
class CalendarContent:
    """Measured full content block for a target month/calendar."""

    viewport: CalendarViewport
    content_top: float
    content_bottom: float

    def __post_init__(self) -> None:
        if self.content_bottom <= self.content_top:
            raise ValueError("content_bottom must be greater than content_top")

    @property
    def center(self) -> float:
        return (self.content_top + self.content_bottom) / 2.0

    @property
    def height(self) -> float:
        return self.content_bottom - self.content_top


@dataclass(frozen=True)
class CenteringPlan:
    target_center: float
    content_center: float
    delta_px: float
    fits: bool
    margins_ok: bool
    within_tolerance: bool
    complete: bool


@dataclass(frozen=True)
class CalendarCenteringResult:
    snapshot: ScreenSnapshot
    content: CalendarContent
    plan: CenteringPlan
    attempts: int


def plan_calendar_centering(
    content: CalendarContent,
    *,
    tolerance_px: float = 20.0,
    margin_px: float = 10.0,
) -> CenteringPlan:
    if tolerance_px < 0 or margin_px < 0:
        raise ValueError("tolerance_px and margin_px must be non-negative")
    target_center = (
        content.viewport.safe_top + content.viewport.safe_bottom
    ) / 2.0
    content_center = content.center
    delta_px = content_center - target_center
    safe_height = content.viewport.safe_bottom - content.viewport.safe_top
    fits = content.height <= safe_height - 2.0 * margin_px
    margins_ok = (
        content.content_top >= content.viewport.safe_top + margin_px
        and content.content_bottom <= content.viewport.safe_bottom - margin_px
    )
    within_tolerance = abs(delta_px) <= tolerance_px
    return CenteringPlan(
        target_center=target_center,
        content_center=content_center,
        delta_px=delta_px,
        fits=fits,
        margins_ok=margins_ok,
        within_tolerance=within_tolerance,
        complete=fits and margins_ok and within_tolerance,
    )


def scroll_calendar_content(
    session: AppSession,
    snapshot: ScreenSnapshot,
    content: CalendarContent,
    plan: CenteringPlan,
    *,
    duration_ms: int = 800,
) -> None:
    """Drag vertically by a proportional amount to move content toward center.

    Positive delta means the content center is below the target center, so the
    content must move up: the finger swipes upward. Negative delta swipes down.
    """
    if abs(plan.delta_px) < 0.5:
        return
    view = snapshot.view
    area = view.area
    if area is None:
        raise CalendarViewportError("calendar frame has no crop geometry")
    area_y0, area_y1 = float(area[1]), float(area[3])
    crop_h = max(1.0, area_y1 - area_y0 + 1.0)
    display_w = float(session.display_w)
    display_h = float(session.display_h)
    _, safe_top_display = view.full_to_display(
        content.content_top, content.viewport.safe_top, session.display_w, session.display_h
    )
    _, safe_bottom_display = view.full_to_display(
        content.content_top, content.viewport.safe_bottom, session.display_w, session.display_h
    )
    if safe_bottom_display <= safe_top_display:
        raise CalendarViewportError("safe viewport maps to empty display range")
    available = safe_bottom_display - safe_top_display
    center_display = (safe_top_display + safe_bottom_display) / 2.0
    display_delta = abs(plan.delta_px) / crop_h * display_h
    max_swipe = min(available * 0.28, display_h * 0.22)
    swipe_px = min(max(display_delta, 56.0), max_swipe)
    half = swipe_px / 2.0
    if plan.delta_px > 0:
        start_y = center_display + half
        end_y = center_display - half
    else:
        start_y = center_display - half
        end_y = center_display + half
    x = display_w / 2.0
    primary = (x, float(start_y), x, float(end_y))
    alternate = (
        display_w * 0.35,
        float(start_y),
        display_w * 0.35,
        float(end_y),
    )
    progress = swipe_with_progress(
        session,
        (primary, alternate),
        duration_ms=duration_ms,
        settle_s=0.3,
        movement_threshold=0.3,
        guard_snapshot=snapshot,
    )
    if not progress.moved:
        raise CalendarViewportError("calendar swipe did not move the screen")


def _settle(session: AppSession) -> None:
    settle = getattr(session, "wait_settled", None)
    if callable(settle):
        try:
            settle(timeout_s=1.5, poll_s=0.15, stable_reads=2)
        except ScreenTimeoutError:
            pass


def center_calendar_viewport(
    session: AppSession,
    observe: Callable[[ScreenSnapshot], CalendarContent | None],
    *,
    nudge_missing: Callable[[ScreenSnapshot], None] | None = None,
    tolerance_px: float = 20.0,
    margin_px: float = 10.0,
    max_attempts: int = 8,
    scroll: Callable[
        [AppSession, ScreenSnapshot, CalendarContent, CenteringPlan], None
    ]
    | None = None,
) -> CalendarCenteringResult:
    """Center a calendar block, nudging toward the target when not visible."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    scroll_fn = scroll or scroll_calendar_content
    last_snapshot: ScreenSnapshot | None = None
    last_content: CalendarContent | None = None
    last_plan: CenteringPlan | None = None
    for attempt in range(1, max_attempts + 1):
        snapshot = session.snapshot()
        content = observe(snapshot)
        if content is None:
            if nudge_missing is None:
                raise CalendarViewportError(
                    "target calendar content is not visible"
                )
            nudge_missing(snapshot)
            _settle(session)
            continue
        plan = plan_calendar_centering(
            content, tolerance_px=tolerance_px, margin_px=margin_px
        )
        last_snapshot = snapshot
        last_content = content
        last_plan = plan
        if plan.complete:
            return CalendarCenteringResult(
                snapshot=snapshot,
                content=content,
                plan=plan,
                attempts=attempt,
            )
        if not plan.fits and plan.within_tolerance:
            raise CalendarViewportError(
                "calendar content is taller than the safe viewport"
            )
        scroll_fn(session, snapshot, content, plan)
        _settle(session)
    if last_snapshot is not None and last_content is not None and last_plan is not None:
        raise CalendarViewportError(
            f"calendar did not center after {max_attempts} attempts; "
            f"delta={last_plan.delta_px:.1f}px fits={last_plan.fits}"
        )
    raise CalendarViewportError(
        f"target calendar content not visible after {max_attempts} attempts"
    )
