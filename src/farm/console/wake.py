"""Wake-on-DARK: sustained signal loss earns one automatic HOME key.

The always-on pump records NO_SIGNAL within one refresh budget of a link
flap, but nothing acts on it. This watcher closes that loop: a seat that
stays dark past the grace period gets one proven-safe Key HOME through its
own input observer (the same path the demo and the overlay already use, so
the wake is recorded in the event log like any other injection). Attempts —
successful or not — are rate-limited by the cooldown, so a dead seat costs
one HOME per cooldown window while a human investigates; recovery clears the
state so a re-sickened seat is woken again.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping

from farm.console.stream import SeatStream
from farm.contracts.actions import Key, KeyCode
from farm.control.input_router import ActionObserver


class WakeOnDark:
    """Poll seat statuses; wake seats that stay dark."""

    def __init__(
        self,
        streams: Mapping[str, SeatStream],
        performers: Mapping[str, ActionObserver],
        *,
        dark_grace_s: float = 30.0,
        cooldown_s: float = 300.0,
        poll_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if dark_grace_s <= 0:
            raise ValueError(f"dark_grace_s must be positive, got {dark_grace_s}")
        if cooldown_s <= 0:
            raise ValueError(f"cooldown_s must be positive, got {cooldown_s}")
        if poll_s <= 0:
            raise ValueError(f"poll_s must be positive, got {poll_s}")
        self._streams = streams
        self._performers = performers
        self._grace = dark_grace_s
        self._cooldown = cooldown_s
        self._poll_s = poll_s
        self._clock = clock
        self._dark_since: dict[str, float] = {}
        self._last_wake: dict[str, float] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def poll(self) -> None:
        """One check pass. Pure step function — safe to drive by hand in tests."""
        now = self._clock()
        for seat_id, stream in self._streams.items():
            performer = self._performers.get(seat_id)
            if performer is None:
                continue
            if stream.status != "NO_SIGNAL":
                self._dark_since.pop(seat_id, None)
                continue
            since = self._dark_since.setdefault(seat_id, now)
            if now - since < self._grace:
                continue
            last = self._last_wake.get(seat_id)
            if last is not None and now - last < self._cooldown:
                continue
            try:
                performer.perform(Key(code=KeyCode.HOME))
            except Exception:
                # A failed wake is a signal problem, not a crash: back off
                # for the full cooldown before trying again, like a success.
                self._last_wake[seat_id] = now
                self._dark_since[seat_id] = now
            else:
                self._last_wake[seat_id] = now
                self._dark_since.pop(seat_id, None)

    def start(self) -> None:
        """Begin background polling. Idempotent."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="wake-on-dark"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.wait(self._poll_s):
            try:
                self.poll()
            except Exception:
                pass
