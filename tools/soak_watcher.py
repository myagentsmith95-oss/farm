"""Soak watcher: HTTP-only soak gate, no device opens.

Seat-1 keeps the unbroken soak while seat-2 goes dev (C114). The watcher
polls the console's /api/seats and classifies the raw last_error text —
it never opens V4L2 cards or serial ports, so it is soak-safe by
construction. Serial BOOT banners are NOT visible over HTTP yet; until a
backend boot counter is exposed, BOOT enforcement stays on the diagnose
baseline (see C115). Capture-side rule enforced here:

- sustained NO_SIGNAL (HDMI reason) or other capture ERROR past
  --for seconds trips FAIL and restarts that seat's window;
- BLACK (screen asleep, no active area) never fails;
- stalled frames_sent with a healthy signal trips FAIL:STALL;
- OK clears the dark timer.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path


def classify_reason(last_error: object) -> str:
    """Map the pump's raw error text to a soak verdict class."""
    if last_error is None:
        return "OK"
    lowered = str(last_error).lower()
    if "no hdmi signal" in lowered:
        return "NO_SIGNAL"
    if "no active area" in lowered:
        return "BLACK"
    return "ERROR"


def fetch_seats(base_url: str, timeout_s: float = 5.0) -> list[dict[str, object]]:
    """Fetch /api/seats over HTTP. Raises RuntimeError when unreachable."""
    url = f"{base_url.rstrip('/')}/api/seats"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            body = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"console unreachable at {base_url!r}: {exc}") from exc
    seats = body.get("seats") if isinstance(body, dict) else None
    if not isinstance(seats, list):
        raise RuntimeError(f"bad /api/seats payload from {base_url!r}")
    return seats


@dataclass
class _SeatState:
    window_start: float | None = None
    dark_since: float | None = None
    dark_kind: str | None = None
    last_frames: int | None = None
    last_progress: float | None = None
    failed: bool = False
    fail_reason: str | None = None


class SoakWatcher:
    """Per-seat soak windows driven by console snapshots only."""

    def __init__(
        self,
        seat_ids: Sequence[str],
        fail_after_s: float = 120.0,
        window_days: float = 7.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if fail_after_s <= 0:
            raise ValueError(f"fail_after_s must be positive, got {fail_after_s}")
        if window_days <= 0:
            raise ValueError(f"window_days must be positive, got {window_days}")
        self._fail_after_s = fail_after_s
        self._window_days = window_days
        self._clock = clock
        self._seats: dict[str, _SeatState] = {}
        for seat_id in seat_ids:
            self._seats[seat_id] = _SeatState()

    def poll(
        self, payloads: Sequence[Mapping[str, object]], now: float | None = None
    ) -> dict[str, str]:
        """One check pass over fresh /api/seats payloads. Pure step function."""
        current = self._clock() if now is None else now
        by_id: dict[str, Mapping[str, object]] = {}
        for item in payloads:
            seat_id = item.get("id")
            if isinstance(seat_id, str):
                by_id[seat_id] = item
        verdicts: dict[str, str] = {}
        for seat_id, state in self._seats.items():
            payload: Mapping[str, object] | None = by_id.get(seat_id)
            if payload is None:
                verdicts[seat_id] = "UNKNOWN"
                continue
            if state.window_start is None:
                state.window_start = current
                state.last_progress = current
            reason = classify_reason(payload.get("last_error"))
            frames = payload.get("frames_sent")
            frames_int = frames if isinstance(frames, int) else None
            if reason == "OK":
                state.dark_since = None
                state.dark_kind = None
                if (
                    state.last_frames is None
                    or frames_int is None
                    or frames_int != state.last_frames
                ):
                    state.last_frames = frames_int
                    state.last_progress = current
                    verdicts[seat_id] = "OK"
                elif (
                    state.last_progress is not None
                    and current - state.last_progress >= self._fail_after_s
                ):
                    state.failed = True
                    state.fail_reason = "STALL"
                    state.window_start = current
                    state.last_progress = current
                    verdicts[seat_id] = "FAIL:STALL"
                else:
                    verdicts[seat_id] = "OK"
            elif reason == "BLACK":
                state.last_frames = frames_int
                verdicts[seat_id] = "BLACK"
            else:
                kind = reason
                if state.dark_since is None or state.dark_kind != kind:
                    state.dark_since = current
                    state.dark_kind = kind
                state.last_frames = frames_int
                dark_since = state.dark_since
                if dark_since is not None and current - dark_since >= self._fail_after_s:
                    state.failed = True
                    state.fail_reason = kind
                    state.window_start = current
                    state.dark_since = None
                    state.dark_kind = None
                    state.last_progress = current
                    verdicts[seat_id] = f"FAIL:{kind}"
                else:
                    verdicts[seat_id] = f"{kind}_PENDING"
        return verdicts

    def dark_since(self, seat_id: str) -> float | None:
        return self._seats[seat_id].dark_since

    def window_start(self, seat_id: str) -> float | None:
        return self._seats[seat_id].window_start

    def failed(self, seat_id: str) -> bool:
        return self._seats[seat_id].failed

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "fail_after_s": self._fail_after_s,
            "window_days": self._window_days,
            "seats": {sid: asdict(state) for sid, state in self._seats.items()},
        }
        target.write_text(json.dumps(data, indent=2) + "\n")

    def load(self, path: str | Path) -> None:
        data = json.loads(Path(path).read_text())
        seats = data.get("seats", {})
        if not isinstance(seats, dict):
            raise ValueError("bad soak state: seats is not a mapping")
        for seat_id, raw in seats.items():
            if seat_id in self._seats and isinstance(raw, dict):
                self._seats[seat_id] = _SeatState(
                    window_start=raw.get("window_start"),
                    dark_since=raw.get("dark_since"),
                    dark_kind=raw.get("dark_kind"),
                    last_frames=raw.get("last_frames"),
                    last_progress=raw.get("last_progress"),
                    failed=bool(raw.get("failed", False)),
                    fail_reason=raw.get("fail_reason"),
                )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--console", default="http://127.0.0.1:8000")
    parser.add_argument("--seat", action="append", default=[],
                        help="seat id to watch (repeatable; default: all seats)")
    parser.add_argument("--for", dest="fail_after_s", type=float, default=120.0,
                        help="seconds of sustained NO_SIGNAL/ERROR before FAIL")
    parser.add_argument("--window-days", type=float, default=7.0)
    parser.add_argument("--state", default="var/soak.json")
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args(argv)
    try:
        seats = fetch_seats(args.console, timeout_s=args.timeout)
    except RuntimeError as exc:
        print(f"soak: {exc}")
        return 2
    wanted: list[str] = args.seat or [
        str(s.get("id")) for s in seats if isinstance(s.get("id"), str)
    ]
    watcher = SoakWatcher(wanted, fail_after_s=args.fail_after_s,
                          window_days=args.window_days)
    state_path = Path(args.state)
    if state_path.exists():
        try:
            watcher.load(state_path)
        except (ValueError, OSError) as exc:
            print(f"soak: bad state file {state_path}: {exc}")
            return 2
    verdicts = watcher.poll(seats)
    watcher.save(state_path)
    failed = [s for s, v in verdicts.items() if v.startswith("FAIL")]
    for seat_id, verdict in verdicts.items():
        print(f"  {seat_id}: {verdict}")
    window_s = args.window_days * 86400.0
    now = time.time()
    complete = all(
        not watcher.failed(s)
        and watcher.window_start(s) is not None
        and now - watcher.window_start(s) >= window_s  # type: ignore[operator]
        for s in wanted
    )
    if failed:
        print(f"RESULT: FAIL ({', '.join(failed)}) — window restarted")
        return 1
    if complete:
        print(f"RESULT: COMPLETE ({args.window_days:g}-day window clean)")
        return 0
    print("RESULT: SOAKING")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
