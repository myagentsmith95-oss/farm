"""Farm-level errors. Adapters translate library errors into these at the seam."""
from farm.contracts.frame import Frame


class FarmError(Exception):
    """Base class for every error the farm raises on purpose."""


class UnsupportedAction(FarmError):
    """The backend cannot perform this kind of action."""


class InputError(FarmError):
    """Injecting input failed, or the backend is closed."""


class CaptureError(FarmError):
    """Capture failed, was never started, or is closed."""


class StaleFrame(FarmError):
    """No frame is fresh enough."""


class SettleTimeoutError(FarmError):
    """The screen did not settle within the budget.

    `last_frame` is the newest frame seen, attached for diagnosis — it shows
    what the screen looked like when the wait gave up.
    """

    def __init__(self, message: str, last_frame: Frame | None = None) -> None:
        super().__init__(message)
        self.last_frame = last_frame


class UnknownTemplate(FarmError):
    """The requested template is not registered with the matcher."""


class LeaseHeld(FarmError):
    """The device is already leased to a holder whose lease has not expired."""


class LeaseExpired(FarmError):
    """The lease expired, was released, or was taken over by a newer holder."""
