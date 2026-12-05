"""One watched seat: frame pump with subscriber fan-out.

The pump runs continuously once started: full rate while watched, idle rate
with no viewers, so the HDMI link stays hot and the LIVE/DARK signal is
always fresh. A slow viewer never blocks the pump — each subscriber has a
bounded queue and the oldest frame is dropped when it fills. Refresh errors
(signal loss) are recorded in `last_error` and retried; they never kill
the pump thread.
"""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable

from farm.contracts.frame import Frame


class SeatStream:
    def __init__(
        self,
        seat_id: str,
        refresh: Callable[[], Frame],
        *,
        fps: float = 10.0,
        idle_fps: float = 1.0,
        queue_size: int = 8,
    ) -> None:
        if fps <= 0:
            raise ValueError(f"fps must be positive, got {fps}")
        if idle_fps <= 0:
            raise ValueError(f"idle_fps must be positive, got {idle_fps}")
        if queue_size < 1:
            raise ValueError(f"queue_size must be at least 1, got {queue_size}")
        self._seat_id = seat_id
        self._refresh = refresh
        self._interval = 1.0 / fps
        self._idle_interval = 1.0 / idle_fps
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[Frame]] = set()
        self._thread: threading.Thread | None = None
        self._running = False
        self._latest: Frame | None = None
        self._last_error: str | None = None
        self._frames_sent = 0
        self._dropped = 0

    @property
    def seat_id(self) -> str:
        return self._seat_id

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    @property
    def latest(self) -> Frame | None:
        with self._lock:
            return self._latest

    @property
    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error

    @property
    def frames_sent(self) -> int:
        with self._lock:
            return self._frames_sent

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    @property
    def status(self) -> str:
        with self._lock:
            if self._last_error is not None:
                return "NO_SIGNAL"
            return "LIVE" if self._subscribers else "IDLE"

    def start(self) -> None:
        """Start the pump. It then runs continuously — full rate while watched,
        idle rate with no subscribers — so the HDMI link stays hot and the
        LIVE/DARK signal is always fresh. Idempotent."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._running = True
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name=f"pump-{self._seat_id}"
            )
            self._thread.start()

    def subscribe(self) -> queue.Queue[Frame]:
        """Tap into the running pump; returns a queue of frames."""
        subscriber: queue.Queue[Frame] = queue.Queue(maxsize=self._queue_size)
        with self._lock:
            self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue[Frame]) -> None:
        """Detach a viewer. The pump keeps running at idle rate."""
        with self._lock:
            self._subscribers.discard(subscriber)

    def close(self) -> None:
        """Stop the pump. Safe to call more than once.

        The join is bounded: on a wedged read the daemon thread is left to
        die with the process rather than hanging teardown. Sources are
        released after the pump stops so no reader is mid-frame.
        """
        with self._lock:
            self._subscribers.clear()
            self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while self._running:
            started = time.monotonic()
            try:
                frame = self._refresh()
            except Exception as exc:  # the pump must survive signal loss; the error is recorded for the HUD
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
            else:
                with self._lock:
                    self._latest = frame
                    self._last_error = None
                    self._frames_sent += 1
                    for subscriber in self._subscribers:
                        try:
                            subscriber.put_nowait(frame)
                        except queue.Full:
                            try:
                                subscriber.get_nowait()
                            except queue.Empty:
                                pass
                            try:
                                subscriber.put_nowait(frame)
                            except queue.Full:
                                pass
                            else:
                                self._dropped += 1
            with self._lock:
                interval = self._interval if self._subscribers else self._idle_interval
            elapsed = time.monotonic() - started
            time.sleep(max(0.0, interval - elapsed))
