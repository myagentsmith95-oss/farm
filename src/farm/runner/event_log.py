"""Production in-memory EventLog: shared by console viewers and writers.

Thread-safe: demo loops, the wake watcher and the supervisor may all append
concurrently; sequence numbers stay gapless and unique. Retention is
optionally bounded (oldest events drop first); `since` with a trimmed-away
sequence returns the retained suffix instead of failing.
"""

import copy
import threading
import time
from collections.abc import Callable, Mapping

from pydantic import JsonValue

from farm.contracts.event_log import Event


class InMemoryEventLog:
    def __init__(
        self,
        clock_ns: Callable[[], int] = time.monotonic_ns,
        max_events: int | None = None,
        sink: Callable[[Event], None] | None = None,
    ) -> None:
        """`sink` receives every appended event (e.g. a JSONL file writer).

        Called after the event is recorded so a slow sink never blocks
        readers; a raising sink propagates to the writer (fail loudly,
        never silently drop history).
        """
        if max_events is not None and max_events < 1:
            raise ValueError(f"max_events must be positive, got {max_events}")
        self._clock_ns = clock_ns
        self._max_events = max_events
        self._sink = sink
        if max_events is not None and max_events < 1:
            raise ValueError(f"max_events must be positive, got {max_events}")
        self._clock_ns = clock_ns
        self._max_events = max_events
        self._events: list[Event] = []
        self._first_seq = 1
        self._next_seq = 1
        self._last_ts = 0
        self._lock = threading.Lock()

    def append(
        self,
        kind: str,
        *,
        device_id: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
    ) -> Event:
        with self._lock:
            ts_ns = max(self._clock_ns(), self._last_ts)
            event = Event(  # validates before anything is recorded
                seq=self._next_seq,
                ts_ns=ts_ns,
                kind=kind,
                device_id=device_id,
                data=copy.deepcopy(dict(data or {})),
            )
            self._next_seq += 1
            self._events.append(event)
            if self._max_events is not None:
                overflow = len(self._events) - self._max_events
                if overflow > 0:
                    del self._events[:overflow]
                    self._first_seq += overflow
            self._last_ts = ts_ns
            sink = self._sink
        if sink is not None:
            sink(event)
        return event

    def latest_seq(self) -> int:
        """Highest assigned sequence number (0 when empty): the viewer tail."""
        with self._lock:
            return self._next_seq - 1

    def since(self, seq: int) -> list[Event]:
        if seq < 0:
            raise ValueError(f"seq must not be negative, got {seq}")
        with self._lock:
            # Position, not identity: trimming moves the window, so an old
            # seq clamps to the oldest retained event instead of failing.
            start = max(0, seq - self._first_seq + 1)
            snapshot = list(self._events[start:])
        # A consumer must not be able to edit the log by editing its result.
        # Event is frozen only at the attribute level; data is a mutable dict.
        return copy.deepcopy(snapshot)
