"""Live-frame fetching with the geometry that came with it (C152).

Every screenshot-driven tap tonight re-derived the phone crop from a stale
assumption (hardcoded 713, full height) while the snapshot endpoint serves
a per-frame `X-Frame-Area` that drifts on dark screens — each drift silently
mis-aimed every later tap. `fetch_frame` returns pixels AND their geometry
together, and the mappings refuse to run without an area, so a target is
always converted with its own frame's header. Stdlib only (urllib).
"""

from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass

Area = tuple[int, int, int, int]

DISPLAY_W = 1080
DISPLAY_H = 2220


class FrameFetchError(RuntimeError):
    """The snapshot endpoint answered without a usable frame."""


class NoAreaError(ValueError):
    """A mapping was asked for, but this frame carries no area — fail closed."""


def parse_area(value: str) -> Area:
    """Strict parse of an `X-Frame-Area` header value.

    Inclusive bounds (geometry.py conventions): size = x1 - x0 + 1.
    Anything malformed raises — a guessed crop mis-aims every tap.
    """
    parts = value.split(",")
    if len(parts) != 4:
        raise FrameFetchError(f"area needs four ints, got {value!r}")
    try:
        nums = tuple(int(p.strip()) for p in parts)
    except ValueError:
        raise FrameFetchError(f"area needs four ints, got {value!r}") from None
    x0, y0, x1, y1 = nums
    if min(nums) < 0 or x0 > x1 or y0 > y1:
        raise FrameFetchError(f"area out of range: {value!r}")
    return (x0, y0, x1, y1)


@dataclass(frozen=True)
class FrameView:
    """One snapshot: JPEG bytes plus the geometry headers it arrived with."""

    jpeg: bytes
    width: int
    height: int
    area: Area | None
    source: str
    captured_ns: int

    def crop_size(self) -> tuple[int, int]:
        """Phone pixels in this frame (inclusive bounds)."""
        x0, y0, x1, y1 = self._area()
        return (x1 - x0 + 1, y1 - y0 + 1)

    def crop_box(self) -> Area:
        """The area itself, for PIL/cv2 slicing upstream."""
        return self._area()

    def full_to_display(
        self, fx: float, fy: float, display_w: int = DISPLAY_W, display_h: int = DISPLAY_H
    ) -> tuple[int, int]:
        """Full-frame pixels -> display pixels (linear across this area)."""
        x0, y0, x1, y1 = self._area()
        cw, _ch = self.crop_size()
        dx = (fx - x0) / cw * display_w
        dy = (fy - y0) / (y1 - y0 + 1) * display_h
        return (int(dx + 0.5), int(dy + 0.5))

    def display_to_full(
        self, dx: float, dy: float, display_w: int = DISPLAY_W, display_h: int = DISPLAY_H
    ) -> tuple[int, int]:
        """Display pixels -> full-frame pixels (inverse of above)."""
        x0, y0, x1, y1 = self._area()
        cw, _ch = self.crop_size()
        fx = x0 + dx / display_w * cw
        fy = y0 + dy / display_h * (y1 - y0 + 1)
        return (int(fx + 0.5), int(fy + 0.5))

    def _area(self) -> Area:
        if self.area is None:
            raise NoAreaError("frame carries no area; refusing to guess the crop")
        return self.area


def _header(headers: object, name: str) -> str | None:
    get = getattr(headers, "get", None)
    if get is None:
        return None
    value = get(name)
    return str(value) if value is not None else None


def fetch_frame(base_url: str, seat: str, timeout_s: float = 5.0) -> FrameView:
    """GET /frame/{seat}: newest JPEG with its geometry headers.

    404 (unknown seat) and 503 (no frame yet) become FrameFetchError;
    a malformed area does too — fail closed, never a guessed crop.
    """
    url = f"{base_url.rstrip('/')}/frame/{seat}"
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status = response.status
            if status == 404:
                raise FrameFetchError(f"unknown seat: {seat}")
            if status == 503:
                raise FrameFetchError(f"no frame yet for seat: {seat}")
            if status != 200:
                raise FrameFetchError(f"snapshot failed: HTTP {status}")
            headers = response.headers
            body = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FrameFetchError(f"unknown seat: {seat}") from None
        raise FrameFetchError(f"snapshot failed: HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise FrameFetchError(f"snapshot unreachable: {exc.reason}") from None

    def need(name: str) -> str:
        value = _header(headers, name)
        if value is None:
            raise FrameFetchError(f"snapshot missing header: {name}")
        return value

    area_raw = _header(headers, "X-Frame-Area")
    try:
        width = int(need("X-Frame-Width"))
        height = int(need("X-Frame-Height"))
        captured_ns = int(need("X-Frame-Captured-Ns"))
    except ValueError as exc:
        raise FrameFetchError(f"snapshot has bad geometry headers: {exc}") from None
    source = need("X-Frame-Source")
    area = parse_area(area_raw) if area_raw is not None else None
    return FrameView(
        jpeg=body, width=width, height=height, area=area,
        source=source, captured_ns=captured_ns,
    )
