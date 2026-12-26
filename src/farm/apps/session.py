"""Generic phone-app interaction layer: screens, HID actions, safety guards.

AppSession knows nothing about flights or specific apps. Adapters pass their
own labels/targets; the session keeps a long-lived recognition/performer pair,
reads OCR snapshots, waits for anchors, maps detections to normalized HID
taps, logs compact receipts, and refuses actions on forbidden screens.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from farm.contracts.actions import Action, Key, KeyCode, Swipe, Tap, Text
from farm.vision.frames import FrameView
from farm.vision.recognition import (
    Detection,
    FrameImage,
    Recognition,
    Target,
    TextTarget,
)
from farm.vision.settle import frame_difference, frame_signature


class AppSessionError(RuntimeError):
    """Base error for generic app-session operations."""


class ScreenTimeoutError(AppSessionError):
    """Expected anchor did not appear within the bounded poll window."""


class ForbiddenScreenError(AppSessionError):
    """A guard screen was visible; action refused before any input."""


@dataclass(frozen=True)
class ScreenSnapshot:
    view: FrameView
    frame: FrameImage
    detections: tuple[Detection, ...]
    full_frame: bool = True

    @property
    def texts(self) -> tuple[str, ...]:
        return tuple(det.text for det in self.detections if det.text)

    def matching_text(
        self, query: str, *, mode: str = "exact"
    ) -> Detection | None:
        for det in self.detections:
            if det.text and _text_matches(det.text, query, mode):
                return det
        return None


def _text_matches(text: str, query: str, mode: str) -> bool:
    if mode == "contains":
        return query.casefold() in text.casefold()
    if mode == "exact":
        return text.strip().casefold() == query.strip().casefold()
    if mode == "regex":
        return re.search(query, text, re.IGNORECASE) is not None
    raise ValueError(f"unknown text mode: {mode!r}")


def _target_matches_detection(
    detection: Detection, target: TextTarget, view: FrameView
) -> bool:
    if (
        not detection.text
        or detection.score < target.threshold
        or not _text_matches(detection.text, target.query, target.mode)
    ):
        return False
    if target.region is not None:
        x0, y0, x1, y1 = target.region
        cx, cy = detection.center
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise ValueError(f"region must be normalized with x0<x1,y0<y1: {target.region!r}")
        rx = cx / view.width
        ry = cy / view.height
        return x0 <= rx <= x1 and y0 <= ry <= y1
    return True


def _anchor_label(anchor: Target | str) -> str:
    if isinstance(anchor, str):
        return anchor
    if isinstance(anchor, TextTarget):
        return anchor.query
    return type(anchor).__name__


def _validate_region(
    region: tuple[float, float, float, float], name: str = "region"
) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = region
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError(f"{name} must be normalized with x0<x1,y0<y1: {region!r}")
    return region


def _display_region_to_full(
    region: tuple[float, float, float, float], view: FrameView
) -> tuple[float, float, float, float]:
    """Map a display-normalized ROI to full-frame-normalized coordinates.

    The UVC crop (`view.area`) can drift between frames, so display-relative
    regions must be converted with this frame's own geometry. Maa OCR returns
    boxes in full-frame pixels even when given an ROI, so detections stay in
    the same coordinate space as before.
    """
    x0, y0, x1, y1 = _validate_region(region, "display_region")
    if view.area is None:
        raise AppSessionError("frame carries no area for a display-relative region")
    if view.width <= 0 or view.height <= 0:
        raise AppSessionError("frame has invalid dimensions")
    ax0, ay0, ax1, ay1 = view.area
    crop_w = ax1 - ax0 + 1
    crop_h = ay1 - ay0 + 1
    if crop_w <= 0 or crop_h <= 0:
        raise AppSessionError("frame has invalid area")
    fx0 = (ax0 + x0 * crop_w) / view.width
    fy0 = (ay0 + y0 * crop_h) / view.height
    fx1 = (ax0 + x1 * crop_w) / view.width
    fy1 = (ay0 + y1 * crop_h) / view.height
    return (
        min(1.0, max(0.0, fx0)),
        min(1.0, max(0.0, fy0)),
        min(1.0, max(0.0, fx1)),
        min(1.0, max(0.0, fy1)),
    )


class AppSession:
    """Generic safe UI session over injected frame fetch/recognition/input.

    The caller owns hardware lifecycle through the injected callables (and
    optional closer); the session owns screen polling, target/action mapping,
    guard checks and receipts.
    """

    def __init__(
        self,
        *,
        fetch_frame: Callable[[], FrameView],
        recognition: Recognition,
        perform: Callable[[Action], None] | None = None,
        display_w: int = 1080,
        display_h: int = 2220,
        ocr_model: str = "",
        forbidden_screens: Sequence[Target | str] = (),
        receipt_path: str | Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] | None = None,
        closer: Callable[[], None] | None = None,
    ) -> None:
        if display_w <= 0 or display_h <= 0:
            raise ValueError("display dimensions must be positive")
        self._fetch_frame = fetch_frame
        self._recognition = recognition
        self._perform = perform
        self._display_w = display_w
        self._display_h = display_h
        self._ocr_model = ocr_model
        self._forbidden = tuple(forbidden_screens)
        self._receipt_path = Path(receipt_path) if receipt_path is not None else None
        if self._receipt_path is not None:
            self._receipt_path.parent.mkdir(parents=True, exist_ok=True)
        self._sleep = sleep
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._closer = closer
        self._closed = False
        self._last_snapshot: ScreenSnapshot | None = None

    @property
    def display_w(self) -> int:
        return self._display_w

    @property
    def display_h(self) -> int:
        return self._display_h

    def __enter__(self) -> "AppSession":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._closer is not None:
            self._closer()

    def _record(self, kind: str, **fields: object) -> None:
        if self._receipt_path is None:
            return
        payload: dict[str, object] = {
            "ts": self._clock().isoformat(),
            "event": kind,
            **fields,
        }
        with self._receipt_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def capture_view(self) -> FrameView:
        """Fetch the current frame without OCR or mutating snapshot state.

        Used for cheap movement/settle measurements; guarded input still
        requires a full-frame snapshot for forbidden-screen checks.
        """
        return self._fetch_frame()

    def snapshot(
        self,
        *,
        ocr_model: str | None = None,
        region: tuple[float, float, float, float] | None = None,
        display_region: tuple[float, float, float, float] | None = None,
    ) -> ScreenSnapshot:
        """Fetch one frame and OCR it once (optionally only inside an ROI).

        `region` is full-frame normalized; `display_region` is normalized to
        the phone display and mapped through this frame's crop geometry.
        ROI OCR preserves full-frame detection boxes, but returned detections
        cover only that ROI — do not treat an ROI snapshot as a full-screen
        forbidden-screen check unless the ROI covers the whole screen.
        """
        if region is not None and display_region is not None:
            raise ValueError("pass either region or display_region, not both")
        view = self._fetch_frame()
        frame = FrameImage.from_view(view)
        model = self._ocr_model if ocr_model is None else ocr_model
        ocr_region: tuple[float, float, float, float] | None = None
        if display_region is not None:
            ocr_region = _display_region_to_full(display_region, view)
        elif region is not None:
            ocr_region = _validate_region(region)
        hits = self._recognition.resolve(
            TextTarget(".", mode="regex", model=model, region=ocr_region), frame
        )
        snapshot = ScreenSnapshot(
            view=view,
            frame=frame,
            detections=tuple(hits),
            full_frame=ocr_region is None,
        )
        self._last_snapshot = snapshot
        return snapshot

    def read_display_region(
        self,
        display_region: tuple[float, float, float, float],
        *,
        ocr_model: str | None = None,
    ) -> tuple[Detection, ...]:
        """Read one phone-display ROI without replacing the guard snapshot."""
        previous = self._last_snapshot
        try:
            return self.snapshot(
                display_region=display_region, ocr_model=ocr_model
            ).detections
        finally:
            self._last_snapshot = previous

    def _find(
        self, snapshot: ScreenSnapshot, anchor: Target | str
    ) -> Detection | None:
        target: Target = (
            TextTarget(anchor, model=self._ocr_model)
            if isinstance(anchor, str)
            else anchor
        )
        if isinstance(target, TextTarget):
            if target.model and target.model != self._ocr_model:
                hits = self._recognition.resolve(target, snapshot.frame)
                return hits[0] if hits else None
            for det in snapshot.detections:
                if _target_matches_detection(det, target, snapshot.view):
                    return det
            return None
        hits = self._recognition.resolve(target, snapshot.frame)
        return hits[0] if hits else None

    def _check_forbidden(self, snapshot: ScreenSnapshot) -> None:
        for anchor in self._forbidden:
            hit = self._find(snapshot, anchor)
            if hit is not None:
                label = _anchor_label(anchor)
                self._record(
                    "forbidden",
                    anchor=label,
                    text=hit.text,
                    score=hit.score,
                )
                raise ForbiddenScreenError(
                    f"forbidden screen matched {label!r} ({hit.text!r})"
                )

    def _require_performer(self) -> Callable[[Action], None]:
        if self._perform is None:
            raise AppSessionError("no input performer configured")
        return self._perform

    @staticmethod
    def _validate_timeout(timeout_s: float, poll_s: float) -> None:
        if timeout_s < 0:
            raise ValueError("timeout_s must be non-negative")
        if poll_s <= 0:
            raise ValueError("poll_s must be positive")

    def wait_for(
        self,
        anchor: Target | str,
        *,
        timeout_s: float = 10.0,
        poll_s: float = 0.5,
        region: tuple[float, float, float, float] | None = None,
        display_region: tuple[float, float, float, float] | None = None,
        settle_first: bool = False,
    ) -> ScreenSnapshot:
        """Poll fresh frames until anchor appears; stops on forbidden screens.

        Passing region/display_region OCRs only that ROI. The returned
        snapshot's detections are ROI-limited, and the forbidden check only
        sees that ROI; use full-screen snapshots for guarded actions.
        """
        self._validate_timeout(timeout_s, poll_s)
        target = (
            TextTarget(anchor, model=self._ocr_model)
            if isinstance(anchor, str)
            else anchor
        )
        max_attempts = max(1, int(math.ceil(timeout_s / poll_s)) + 1)
        deadline = time.monotonic() + timeout_s
        attempts = 0
        while True:
            if settle_first:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    try:
                        self.wait_settled(
                            timeout_s=min(2.0, remaining),
                            poll_s=0.1,
                            stable_reads=3,
                        )
                    except ScreenTimeoutError:
                        # Continuous animation (e.g. spinner): still OCR and
                        # let the caller's anchor/deadline decide.
                        pass
            snapshot = self.snapshot(region=region, display_region=display_region)
            attempts += 1
            self._check_forbidden(snapshot)
            if self._find(snapshot, target) is not None:
                return snapshot
            # OCR snapshots are slow; cap both the poll count and wall time so
            # a missing anchor times out near timeout_s instead of N*OCR_time.
            if attempts >= max_attempts or time.monotonic() >= deadline:
                break
            self._sleep(poll_s)
        self._record(
            "timeout",
            anchor=_anchor_label(anchor),
            attempts=attempts,
        )
        raise ScreenTimeoutError(
            f"screen anchor {_anchor_label(anchor)!r} not visible after "
            f"{attempts} attempts"
        )

    def _tap_pixels(self, dx: float, dy: float) -> Tap:
        if not (0.0 <= dx <= self._display_w and 0.0 <= dy <= self._display_h):
            raise AppSessionError(
                f"tap outside display: ({dx}, {dy}) on "
                f"{self._display_w}x{self._display_h}"
            )
        return Tap(x=dx / self._display_w, y=dy / self._display_h)

    def _perform_action(self, action: Action) -> None:
        self._require_performer()(action)

    def _tap_snapshot_detection(
        self,
        snapshot: ScreenSnapshot,
        detection: Detection,
        *,
        settle_s: float,
        event: str,
        target_label: str | None,
    ) -> None:
        self._require_action_snapshot(snapshot)
        self._check_forbidden(snapshot)
        cx, cy = detection.center
        dx, dy = snapshot.view.full_to_display(
            cx, cy, self._display_w, self._display_h
        )
        action = self._tap_pixels(float(dx), float(dy))
        self._perform_action(action)
        self._record(
            event,
            target=target_label,
            text=detection.text,
            score=round(detection.score, 4),
            dx=dx,
            dy=dy,
        )
        if settle_s > 0:
            self._sleep(settle_s)

    def _latest_snapshot(self, snapshot: ScreenSnapshot) -> None:
        if snapshot is not self._last_snapshot:
            raise AppSessionError(
                "supplied snapshot is not the session's latest snapshot; "
                "refusing to act on stale screen state"
            )

    @staticmethod
    def _require_action_snapshot(snapshot: ScreenSnapshot) -> None:
        if not snapshot.full_frame:
            raise AppSessionError(
                "ROI snapshots are read-only; a full-frame snapshot is required "
                "before input"
            )

    def tap_target(
        self,
        anchor: Target | str,
        *,
        snapshot: ScreenSnapshot | None = None,
        timeout_s: float = 10.0,
        poll_s: float = 0.5,
        settle_s: float = 0.3,
    ) -> Detection:
        target = (
            TextTarget(anchor, model=self._ocr_model)
            if isinstance(anchor, str)
            else anchor
        )
        if snapshot is None:
            snapshot = self.wait_for(target, timeout_s=timeout_s, poll_s=poll_s)
        else:
            self._latest_snapshot(snapshot)
        detection = self._find(snapshot, target)
        if detection is None:
            raise ScreenTimeoutError(f"anchor not found in snapshot: {_anchor_label(anchor)!r}")
        self._tap_snapshot_detection(
            snapshot,
            detection,
            settle_s=settle_s,
            event="tap_target",
            target_label=_anchor_label(anchor),
        )
        return detection

    def tap_text(
        self,
        query: str,
        *,
        snapshot: ScreenSnapshot | None = None,
        exact: bool = False,
        region: tuple[float, float, float, float] | None = None,
        model: str | None = None,
        timeout_s: float = 10.0,
        poll_s: float = 0.5,
        settle_s: float = 0.3,
    ) -> Detection:
        target = TextTarget(
            query,
            mode="exact" if exact else "contains",
            region=region,
            model=self._ocr_model if model is None else model,
        )
        if snapshot is None:
            snapshot = self.wait_for(target, timeout_s=timeout_s, poll_s=poll_s)
        else:
            self._latest_snapshot(snapshot)
        detection = self._find(snapshot, target)
        if detection is None:
            raise ScreenTimeoutError(f"text not found in snapshot: {query!r}")
        self._tap_snapshot_detection(
            snapshot,
            detection,
            settle_s=settle_s,
            event="tap_text",
            target_label=query,
        )
        return detection

    def tap_detection(
        self,
        detection: Detection,
        snapshot: ScreenSnapshot | None = None,
        *,
        settle_s: float = 0.3,
    ) -> None:
        snap = snapshot if snapshot is not None else self._last_snapshot
        if snap is None:
            raise AppSessionError("tap_detection needs a ScreenSnapshot")
        self._tap_snapshot_detection(
            snap,
            detection,
            settle_s=settle_s,
            event="tap_detection",
            target_label=None,
        )

    def _guard_snapshot(
        self, guard_snapshot: ScreenSnapshot | None
    ) -> ScreenSnapshot:
        snapshot = guard_snapshot if guard_snapshot is not None else self.snapshot()
        self._latest_snapshot(snapshot)
        self._require_action_snapshot(snapshot)
        self._check_forbidden(snapshot)
        return snapshot

    def tap_display(
        self,
        dx: float,
        dy: float,
        *,
        settle_s: float = 0.3,
        guard: bool = True,
        guard_snapshot: ScreenSnapshot | None = None,
    ) -> None:
        if guard:
            self._guard_snapshot(guard_snapshot)
        action = self._tap_pixels(dx, dy)
        self._perform_action(action)
        self._record("tap_display", dx=dx, dy=dy)
        if settle_s > 0:
            self._sleep(settle_s)

    def swipe_display(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration_ms: int = 300,
        *,
        settle_s: float = 0.3,
        guard: bool = True,
        guard_snapshot: ScreenSnapshot | None = None,
    ) -> None:
        if guard:
            self._guard_snapshot(guard_snapshot)
        action = Swipe(
            x1=x1 / self._display_w,
            y1=y1 / self._display_h,
            x2=x2 / self._display_w,
            y2=y2 / self._display_h,
            duration_ms=duration_ms,
        )
        self._perform_action(action)
        self._record("swipe_display", x1=x1, y1=y1, x2=x2, y2=y2, ms=duration_ms)
        if settle_s > 0:
            self._sleep(settle_s)

    def press_key(
        self,
        code: str | KeyCode,
        *,
        count: int = 1,
        settle_s: float = 0.3,
        guard: bool = True,
        guard_snapshot: ScreenSnapshot | None = None,
    ) -> None:
        if guard:
            self._guard_snapshot(guard_snapshot)
        key_code = code if isinstance(code, KeyCode) else KeyCode(code.upper())
        action = Key(code=key_code, count=count)
        self._perform_action(action)
        self._record("press_key", code=key_code.value, count=count)
        if settle_s > 0:
            self._sleep(settle_s)

    def type_text(
        self,
        value: str,
        *,
        settle_s: float = 0.2,
        guard: bool = True,
        guard_snapshot: ScreenSnapshot | None = None,
    ) -> None:
        if not value:
            raise ValueError("type_text value must not be empty")
        if guard:
            self._guard_snapshot(guard_snapshot)
        action = Text(value=value)
        self._perform_action(action)
        # Never record raw text: it may be a credential or personal data.
        self._record("type_text", chars=len(value))
        if settle_s > 0:
            self._sleep(settle_s)

    def wait_settled(
        self,
        *,
        timeout_s: float = 4.0,
        poll_s: float = 0.2,
        stable_reads: int = 3,
        threshold: float = 2.0,
    ) -> None:
        """Wait until consecutive frames stop changing, without running OCR.

        This replaces blind long sleeps after swipes/transitions. It is a
        stability signal, not a correctness check; callers still assert the
        expected screen anchor afterwards.
        """
        self._validate_timeout(timeout_s, poll_s)
        if stable_reads < 2:
            raise ValueError("stable_reads must be at least 2")
        if threshold < 0:
            raise ValueError("threshold must be non-negative")
        started = time.monotonic()
        deadline = started + timeout_s
        previous = frame_signature(self._fetch_frame())
        stable = 1
        reads = 1
        last_diff = 0.0
        while time.monotonic() < deadline:
            self._sleep(poll_s)
            current = frame_signature(self._fetch_frame())
            reads += 1
            last_diff = frame_difference(previous, current)
            previous = current
            if last_diff <= threshold:
                stable += 1
            else:
                stable = 1
            if stable >= stable_reads:
                self._record(
                    "settled",
                    reads=reads,
                    elapsed_ms=round((time.monotonic() - started) * 1000.0, 1),
                    diff=round(last_diff, 3),
                )
                return
        self._record(
            "settle_timeout",
            reads=reads,
            elapsed_ms=round((time.monotonic() - started) * 1000.0, 1),
            diff=round(last_diff, 3),
        )
        raise ScreenTimeoutError(
            f"screen did not settle within {timeout_s:.2f}s ({reads} frames)"
        )

    def park_home(self, *, settle_s: float = 1.0) -> None:
        """Best-effort recovery action; bypasses forbidden-screen guard.

        Two separated HOME presses: the first leaves an app (possibly back to
        the launcher's last app-drawer page), the second lands on Home screen.
        """
        try:
            for _ in range(2):
                self.press_key(KeyCode.HOME, settle_s=settle_s, guard=False)
        except Exception as exc:  # noqa: BLE001 - cleanup must not mask flow error
            self._record("park_home_failed", error=str(exc))
