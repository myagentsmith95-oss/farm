"""Vision-guided tap (see -> find -> tap), one layer above control.

Runner may import both control and vision: match a template, tap its center
through the routed backend. Below threshold nothing taps (UnsupportedAction).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from farm.contracts.actions import Tap
from farm.contracts.errors import UnsupportedAction
from farm.contracts.input import InputBackend
from farm.contracts.models import InputMode
from farm.control.action_router import route_action
from farm.vision.match import Match, match_template


def find_then_tap(
    frame_gray: np.ndarray,
    template_gray: np.ndarray,
    threshold: float,
    profile_modes: Sequence[InputMode],
    backends: Mapping[InputMode, InputBackend],
) -> tuple[Match, InputBackend]:
    """Match, then tap the center through the routed backend."""
    match = match_template(frame_gray, template_gray)
    if match.score < threshold:
        raise UnsupportedAction(f"template score {match.score:.3f} < {threshold}")
    h, w = frame_gray.shape[:2]
    tap = Tap(x=(match.x + match.w / 2) / w, y=(match.y + match.h / 2) / h)
    backend = route_action(tap, profile_modes, backends)
    backend.perform(tap)
    return match, backend
