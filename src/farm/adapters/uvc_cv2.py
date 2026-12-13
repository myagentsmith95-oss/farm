"""UVC capture adapter: MJPG 1080p, no-signal detection, active-area crop.

Hardware facts are from docs/ARCHITECTURE.md §7. The image helpers are pure so
they can be tested with synthetic frames; `refresh()` is the explicit grab step
and `latest()` only judges freshness of the stored frame (never waits).
"""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any, cast

import cv2
import numpy as np

from farm.contracts.errors import CaptureError, StaleFrame
from farm.contracts.frame import Frame, FrameSource

_WIDTH = 1920
_HEIGHT = 1080
_SETTLE_S = 2.0
_WARMUP = 15
_SIGNAL_TIMEOUT_S = 20.0
_RETRY_INTERVAL_S = 0.5
# Backlight floor: pillarboxes measure pure 0 (max 0.0 over 50 columns on
# both seats, drawer raws 2026-12-04) while even the darkest glass — drawer
# gradient, empty space — sits at 4+. Anything above the floor is panel.
_FLOOR = 3
# Crop margin around the detected glass for scaler jitter (seats agree ±2px).
_PAD = 8
# Latch: vote-then-freeze the crop so transient content (OLED true black,
# full-bright screens) cannot move it. A sustained shift still relatches,
# so a replugged chain re-converges on its own.
_LATCH_WINDOW = 20
_RELATCH_AFTER = 10
_AGREE_TOL = 8
_FLOOR_FRAC = 0.02
# Read failures in a row before the source re-resolves its card. Renumbered
# nodes (C66) fail every read; retrying the dead handle forever is how a seat
# goes dark until a human restarts the console.
_REOPEN_AFTER = 10


def _default_open(path: str) -> Any:
    """Open a V4L2 node for capture."""
    return cv2.VideoCapture(path, cv2.CAP_V4L2)


def is_color_bars(frame: Any) -> bool:
    """True for the capture card's no-signal test pattern."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    if float(np.mean(sat > 150)) < 0.35:
        return False
    small = cv2.resize(frame, (64, 36)).astype(np.float32)
    return float(small.var(axis=0).mean()) < 500


def find_active_area(frame: Any) -> tuple[int, int, int, int] | None:
    """Inclusive (x0, y0, x1, y1) of the portrait phone inside the pillarboxes.

    Detects the backlight floor, not brightness: panel pixels sit above
    _FLOOR even on the darkest wallpaper, while pillarboxes are pure black.
    A bright-UI test would pass too, but dark content no longer amputates.
    """
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape[:2]
    # Coverage, not mean luma: a dim screen with sparse bright content still
    # covers the panel, while a mean-based test loses the edges.
    mask = gray > _FLOOR
    column_coverage = mask.sum(axis=0) / height
    columns = np.where(column_coverage >= 0.25)[0]
    if len(columns) == 0 or len(columns) > 0.6 * width:
        return None
    x0, x1 = int(columns[0]), int(columns[-1])
    row_coverage = mask[:, x0 : x1 + 1].sum(axis=1) / (x1 - x0 + 1)
    rows = np.where(row_coverage >= 0.25)[0]
    if len(rows) == 0:
        return None
    return (x0, int(rows[0]), x1, int(rows[-1]))


def pad_area(
    area: tuple[int, int, int, int], pad: int = _PAD, w: int = _WIDTH, h: int = _HEIGHT
) -> tuple[int, int, int, int]:
    """Expand a detected rect by `pad` px per side, clamped to the capture."""
    x0, y0, x1, y1 = area
    return (max(0, x0 - pad), max(0, y0 - pad), min(w - 1, x1 + pad), min(h - 1, y1 + pad))


def _agrees(
    area: tuple[int, int, int, int],
    latch: tuple[int, int, int, int],
    tol: int = _AGREE_TOL,
) -> bool:
    """True when a fresh detection is the latched rect within jitter."""
    return all(abs(area[i] - latch[i]) <= tol for i in range(4))


def _floor_present(frame: Any, area: tuple[int, int, int, int]) -> bool:
    """True when the latched region holds panel light, not darkness.

    Tells OLED-black content (backlight floor visible somewhere) apart from
    a truly dark link (screen off). The detector is blind in the first case
    but must stay silent in the second so DARK keeps meaning DARK.
    """
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    x0, y0, x1, y1 = area
    return bool((gray[y0 : y1 + 1, x0 : x1 + 1] > _FLOOR).mean() >= _FLOOR_FRAC)


def stable_area(
    areas: Sequence[tuple[int, int, int, int] | None],
    tolerance: int = 8,
    min_samples: int = 3,
) -> tuple[int, int, int, int] | None:
    """Pick the dominant crop from jittery samples; None if inconclusive."""
    good = [area for area in areas if area is not None]
    if len(good) < min_samples:
        return None
    clusters: list[list[tuple[int, int, int, int]]] = []
    for area in good:
        for cluster in clusters:
            if all(abs(area[i] - cluster[0][i]) <= tolerance for i in range(4)):
                cluster.append(area)
                break
        else:
            clusters.append([area])
    best = max(clusters, key=len)
    if len(best) < 2:
        return None
    return cast(
        tuple[int, int, int, int],
        tuple(int(np.median([area[i] for area in best])) for i in range(4)),
    )


class UvcCaptureSource:
    """One capture card. The runner drives `refresh()`; `latest()` never blocks."""

    source = FrameSource.UVC

    def __init__(
        self,
        video_dev: str,
        settle_s: float = _SETTLE_S,
        warmup: int = _WARMUP,
        signal_timeout_s: float = _SIGNAL_TIMEOUT_S,
        retry_interval_s: float = _RETRY_INTERVAL_S,
        drain: int = 3,
        crop: bool = True,
        resolve: Callable[[], str | None] | None = None,
        reopen_after: int = _REOPEN_AFTER,
        opener: Callable[[str], Any] | None = None,
    ) -> None:
        if drain < 1:
            raise ValueError(f"drain must be at least 1, got {drain}")
        if reopen_after < 1:
            raise ValueError(f"reopen_after must be at least 1, got {reopen_after}")
        self.video_dev = video_dev
        self._settle_s = settle_s
        self._warmup = warmup
        self.signal_timeout_s = signal_timeout_s
        self.retry_interval_s = retry_interval_s
        self.drain = drain
        self._crop = crop
        self._resolve = resolve
        self._reopen_after = reopen_after
        self._open = opener or _default_open
        self._read_failures = 0
        self._cap: Any = None
        self._latest: Frame | None = None
        self._started = False
        self._closed = False
        self.area: tuple[int, int, int, int] | None = None
        self._latched: tuple[int, int, int, int] | None = None
        self._votes: list[tuple[int, int, int, int]] = []
        self._disagree = 0

    def _configure(self, cap: Any) -> None:
        """MJPG 1080p on a freshly opened handle (both start and reopen)."""
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*"MJPG"),  # type: ignore[attr-defined]
        )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, _WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, _HEIGHT)

    def start(self) -> None:
        if self._closed:
            raise CaptureError("source is closed")
        self._cap = self._open(self.video_dev)
        if not self._cap.isOpened():
            raise CaptureError(f"cannot open {self.video_dev}")
        self._configure(self._cap)
        time.sleep(self._settle_s)
        for _ in range(self._warmup):
            self._cap.read()
        self._started = True

    def _try_reopen(self) -> bool:
        """Release the dead handle and open the re-resolved node, if any.

        Never raises: a failed reopen just leaves the pump failing loudly
        until the card (or its new node) comes back. The crop latch resets
        so a different chain re-converges instead of serving a stale crop.
        """
        if self._resolve is None:
            return False
        try:
            node = self._resolve()
        except Exception:
            return False
        if not node:
            return False
        try:
            cap = self._open(node)
        except Exception:
            return False
        try:
            opened = cap.isOpened()
        except Exception:
            opened = False
        if not opened:
            try:
                cap.release()
            except Exception:
                pass
            return False
        old, self._cap = self._cap, cap
        if old is not None:
            try:
                old.release()
            except Exception:
                pass
        self._configure(cap)
        for _ in range(self._warmup):
            try:
                cap.read()
            except Exception:
                pass
        self.video_dev = node
        self._latched = None
        self._votes = []
        self._disagree = 0
        self._latest = None
        return True

    def refresh(self) -> Frame:
        """Newest frame; re-resolves the card after a streak of dead reads.

        Signal states (no HDMI, black screen) never trigger a reopen: a fresh
        handle cannot fix an unplugged cable, and churning handles there would
        only hide the real cause. Only the device-level read failure (a
        renumbered or replugged node) re-resolves, bounded by reopen_after.
        """
        try:
            frame = self._refresh_once()
        except CaptureError as exc:
            if "capture read failed" not in str(exc):
                raise
            self._read_failures += 1
            if self._resolve is not None and self._read_failures >= self._reopen_after:
                self._read_failures = 0
                self._try_reopen()
            raise
        self._read_failures = 0
        return frame

    def _refresh_once(self) -> Frame:
        """Wait for a live phone image, crop to the active area, store it.

        The card can show color bars for several seconds after HDMI is plugged
        in before it locks; retry rather than failing on the first bad frame.
        """
        if self._closed or not self._started:
            raise CaptureError("source is not running")
        deadline = time.monotonic() + self.signal_timeout_s
        reason = "no HDMI signal"
        while True:
            # OpenCV buffers several frames; read() can return a stale image
            # captured before the action. Discard the oldest drain-1 frames
            # so the stored frame is the newest one at this moment.
            for _ in range(self.drain - 1):
                discarded_ok, _ = self._cap.read()
                if not discarded_ok:
                    raise CaptureError("capture read failed")
            ok, frame = self._cap.read()
            if not ok or frame is None:
                raise CaptureError("capture read failed")
            if is_color_bars(frame):
                reason = "no HDMI signal"
            else:
                area = find_active_area(frame)
                if area is None:
                    if self._latched is not None and _floor_present(frame, self._latched):
                        return self._store(frame, self._latched)
                    reason = "no active area"
                else:
                    return self._store(frame, self._vote(area))
            if time.monotonic() >= deadline:
                raise StaleFrame(reason)
            time.sleep(self.retry_interval_s)

    def _vote(
        self, area: tuple[int, int, int, int]
    ) -> tuple[int, int, int, int]:
        """Fold a fresh detection into the latch; returns the rect to serve.

        Unlatched: accumulate votes until they stabilize, then freeze. Latched:
        serve the frozen rect; sustained disagreement relatches so a changed
        chain re-converges instead of serving a stale crop forever.
        """
        if self._latched is None:
            self._votes.append(area)
            self._votes = self._votes[-_LATCH_WINDOW:]
            voted = stable_area(self._votes)
            if voted is not None:
                self._latched = voted
                self._votes = []
            return self._latched if self._latched is not None else area
        if _agrees(area, self._latched):
            self._disagree = 0
            return self._latched
        self._votes.append(area)
        self._votes = self._votes[-_LATCH_WINDOW:]
        self._disagree += 1
        if self._disagree >= _RELATCH_AFTER:
            self._latched = stable_area(self._votes) or area
            self._votes = []
            self._disagree = 0
        return self._latched

    def _store(self, frame: Any, rect: tuple[int, int, int, int]) -> Frame:
        self.area = rect
        if self._crop:
            # Serve the latched glass plus a small margin, not the bright
            # blob: the rect is stable across content, so both seats render
            # the same.
            x0, y0, x1, y1 = pad_area(rect)
            pixels = frame[y0 : y1 + 1, x0 : x1 + 1]
            width, height = x1 - x0 + 1, y1 - y0 + 1
        else:
            # Raw mode: serve the whole capture uncropped (pillarboxes and
            # all) so nothing is hidden by the detector. Detection still runs
            # so `area` stays available for marker mapping and the health gate.
            pixels = frame
            height, width = frame.shape[:2]
        encoded, data = cv2.imencode(".jpg", pixels)
        if not encoded:
            raise CaptureError("frame encode failed")
        self._latest = Frame(
            width=width,
            height=height,
            captured_ns=time.monotonic_ns(),
            source=FrameSource.UVC,
            data=data.tobytes(),
            area=rect,
        )
        return self._latest

    def latest(self, max_age_ms: int) -> Frame:
        if max_age_ms < 0:
            raise ValueError(f"max_age_ms must not be negative, got {max_age_ms}")
        if self._closed or not self._started:
            raise CaptureError("source is not running")
        if self._latest is None:
            raise StaleFrame("no frame captured yet")
        age_ns = time.monotonic_ns() - self._latest.captured_ns
        if age_ns > max_age_ms * 1_000_000:
            raise StaleFrame(f"newest frame is {age_ns // 1_000_000} ms old")
        return self._latest

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._started = False
            if self._cap is not None:
                self._cap.release()
                self._cap = None
