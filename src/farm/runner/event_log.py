"""Production in-memory EventLog: the supervisor's single writer.

Same contract as the testing fake, but it lives in the runner layer so the
console and the supervisor can share one without importing test code. The
supervisor is the only writer; readers use `since`.
"""
import copy
import time
from collections.abc import Callable, Mapping

from pydantic import JsonValue

from farm.contracts.event_log import Event


class InMemoryEventLog:
    def __init__(self, clock_ns: Callable[[], int] = time.monotonic_ns) -> None:
        self._clock_ns = clock_ns
        self._events: list[Event] = []
        self._last_ts = 0

    def append(
        self,
        kind: str,
        *,
        device_id: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
    ) -> Event:
        ts_ns = max(self._clock_ns(), self._last_ts)
        event = Event(  # validates before anything is recorded
            seq=len(self._events) + 1,
            ts_ns=ts_ns,
            kind=kind,
            device_id=device_id,
            data=copy.deepcopy(dict(data or {})),
        )
        self._events.append(event)
        self._last_ts = ts_ns
        return event

    def since(self, seq: int) -> list[Event]:
        if seq < 0:
            raise ValueError(f"seq must not be negative, got {seq}")
        # A consumer must not be able to edit the log by editing its result.
        # Event is frozen only at the attribute level; data is a mutable dict.
        return copy.deepcopy(self._events[seq:])
