"""Scenario steps: the clean park, backend-agnostic.

CleanPark is Recents -> Close all -> Home using only generic Actions, so HID
(compensated macros) and ADB (keyevents) both run it unchanged. No sleeps
here; callers pace hardware. Vision-guided taps live one layer up, in
runner (control siblings may not import vision).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from farm.contracts.actions import Key, KeyCode, Tap
from farm.contracts.input import InputBackend
from farm.contracts.models import InputMode
from farm.control.action_router import route_action

# Enrolled norms in RES space (C127/C128): compensated edge recents,
# centered close-all, HOME key.
RECENTS_NORM = (60 / 494, 1040 / 1080)
CLOSE_ALL_NORM = (247 / 494, 813 / 1080)


def clean_park(
    profile_modes: Sequence[InputMode],
    backends: Mapping[InputMode, InputBackend],
) -> list[str]:
    """Recents -> Close all -> Home. Returns the step names performed."""
    done: list[str] = []
    recents = Tap(x=RECENTS_NORM[0], y=RECENTS_NORM[1])
    route_action(recents, profile_modes, backends).perform(recents)
    done.append("recents")
    close_all = Tap(x=CLOSE_ALL_NORM[0], y=CLOSE_ALL_NORM[1])
    route_action(close_all, profile_modes, backends).perform(close_all)
    done.append("close-all")
    home = Key(code=KeyCode.HOME)
    route_action(home, profile_modes, backends).perform(home)
    route_action(home, profile_modes, backends).perform(home)
    done.append("home")
    return done
