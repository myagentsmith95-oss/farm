"""Action observer: every successful injection becomes an event.

Wraps one `InputBackend`; `perform()` runs the backend first and, only on
success, appends `action.performed` (device id, action payload, backend mode)
to the injected log. A refused or failed injection raises before anything is
recorded, so the log — and any overlay reading it — never shows an action that
did not happen.
"""

from farm.contracts.actions import Action
from farm.contracts.event_log import EventLog
from farm.contracts.input import InputBackend
from farm.contracts.models import InputMode


class ActionObserver:
    """Transparent `InputBackend` that records what it injects."""

    def __init__(
        self,
        backend: InputBackend,
        log: EventLog,
        device_id: str | None = None,
        device_serial: str | None = None,
    ) -> None:
        self._backend = backend
        self._log = log
        self._device_id = device_id
        self._device_serial = device_serial

    @property
    def mode(self) -> InputMode:
        return self._backend.mode

    def supports(self, action: Action) -> bool:
        return self._backend.supports(action)

    def perform(self, action: Action) -> None:
        self._backend.perform(action)
        data = {
            "action": action.model_dump(mode="json"),
            "mode": self._backend.mode.value,
        }
        # The handset serial rides on every row: logs stay self-identifying
        # even if the device registry file is lost or rotated. None when
        # unknown — never guessed.
        if self._device_serial is not None:
            data["device_serial"] = self._device_serial
        self._log.append(
            "action.performed",
            device_id=self._device_id,
            data=data,
        )

    def close(self) -> None:
        self._backend.close()
