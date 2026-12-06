"""Action router: pick a backend per action, never per scenario.

Profile order decides preference (HID-first or ADB-first); `supports()`
decides fitness for this specific action. APP_SWITCH is the canonical
split: HID refuses it (D-7), ADB takes it. Pure function over backends —
the lease check stays in the caller (InputRouter), not here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from farm.contracts.actions import Action
from farm.contracts.errors import UnsupportedAction
from farm.contracts.input import InputBackend
from farm.contracts.models import InputMode


def route_action(
    action: Action,
    profile_modes: Sequence[InputMode],
    backends: Mapping[InputMode, InputBackend],
) -> InputBackend:
    """First backend in profile order that supports the action."""
    for mode in profile_modes:
        backend = backends.get(mode)
        if backend is not None and backend.supports(action):
            return backend
    raise UnsupportedAction(f"no backend supports {type(action).__name__}")
