"""Console snapshot client: pull frames over HTTP instead of opening cards.

The console's pump is the only opener of each V4L2 device. Diagnostics,
evidence capture and vision read pixels through `GET /frame/{seat}`
so a second opener never contends for the card (and the browser never
freezes for a snapshot). Plain stdlib HTTP — no new dependencies.
"""
from __future__ import annotations

import urllib.error
import urllib.request

from pydantic import ValidationError

from farm.contracts.errors import CaptureError, StaleFrame
from farm.contracts.frame import Frame, FrameSource


def fetch_frame(base_url: str, seat_id: str, timeout_s: float = 5.0) -> Frame:
    """Newest frame for a seat, as served by a running console.

    Raises StaleFrame when the seat has no frame yet (mirrors `latest()`
    semantics, with the server's reason), CaptureError for an unknown seat
    or an unreachable console.
    """
    url = f"{base_url.rstrip('/')}/frame/{seat_id}"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            content_type = response.headers.get("Content-Type", "")
            if "image/" not in content_type:
                raise CaptureError(
                    f"snapshot at {url!r} is not an image: {content_type!r}"
                )
            data = response.read()
            headers = response.headers
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise CaptureError(f"unknown seat {seat_id!r}") from exc
        if exc.code == 503:
            try:
                import json

                detail = json.loads(exc.read().decode("utf-8") or "{}").get(
                    "detail", "no frame yet"
                )
            except (ValueError, UnicodeDecodeError):
                detail = "no frame yet"
            raise StaleFrame(str(detail)) from exc
        raise CaptureError(f"snapshot failed with HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CaptureError(f"console unreachable at {base_url!r}: {exc}") from exc
    try:
        width = int(headers["X-Frame-Width"])
        height = int(headers["X-Frame-Height"])
        captured_ns = int(headers["X-Frame-Captured-Ns"])
        source = FrameSource(headers["X-Frame-Source"])
    except (KeyError, ValueError) as exc:
        raise CaptureError(f"snapshot headers incomplete: {exc}") from exc
    raw_area = headers.get("X-Frame-Area")
    area: tuple[int, int, int, int] | None = None
    if raw_area:
        try:
            parts = tuple(int(v) for v in raw_area.split(","))
            if len(parts) != 4:
                raise ValueError(f"expected 4 numbers, got {len(parts)}")
            area = (parts[0], parts[1], parts[2], parts[3])
        except ValueError as exc:
            raise CaptureError(f"bad X-Frame-Area {raw_area!r}: {exc}") from exc
    try:
        return Frame(
            width=width,
            height=height,
            captured_ns=captured_ns,
            source=source,
            data=data,
            area=area,
        )
    except ValidationError as exc:
        raise CaptureError(f"invalid snapshot frame: {exc}") from exc
