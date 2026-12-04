"""wait_until_settled and the mean-diff settle checker."""
import itertools

import cv2
import numpy as np
import pytest

from farm.capture.settle import MeanDiffSettleChecker, wait_until_settled
from farm.contracts.errors import SettleTimeoutError, StaleFrame
from farm.contracts.frame import Frame, FrameSource
from tests.contracts.matching_suite import SettleContract, SettleRig


def jpeg_frame(value: int, ns: int, width: int = 64, height: int = 64) -> Frame:
    img = np.full((height, width, 3), value, dtype=np.uint8)
    data = cv2.imencode(".jpg", img)[1].tobytes()
    return Frame(width=width, height=height, captured_ns=ns, source=FrameSource.UVC, data=data)


def scripted(frames: list[Frame]):
    it = iter(frames)

    def _refresh() -> Frame:
        return next(it)

    return _refresh


class ScriptChecker:
    """Returns scripted settled answers; records the tolerance it got."""

    def __init__(self, results: list[bool] | None) -> None:
        self._results = list(results) if results is not None else None
        self.tolerances: list[float] = []

    def settled(self, previous: Frame, current: Frame, *, tolerance: float = 0.05) -> bool:
        self.tolerances.append(tolerance)
        if self._results is None:
            return False
        return self._results.pop(0)


class TestMeanDiffSettleChecker(SettleContract):
    def make_rig(self):
        return SettleRig(
            checker=MeanDiffSettleChecker(),
            frame=jpeg_frame(128, 1),
            same=jpeg_frame(128, 2),
            different=jpeg_frame(200, 3),
        )


def test_mean_diff_rejects_bad_tolerance():
    checker = MeanDiffSettleChecker()
    frame = jpeg_frame(128, 1)
    with pytest.raises(ValueError):
        checker.settled(frame, frame, tolerance=-0.1)
    with pytest.raises(ValueError):
        checker.settled(frame, frame, tolerance=1.5)


def test_mean_diff_ignores_capture_noise_but_sees_real_change():
    checker = MeanDiffSettleChecker()
    assert checker.settled(jpeg_frame(128, 1), jpeg_frame(130, 2), tolerance=0.05)
    assert not checker.settled(jpeg_frame(128, 1), jpeg_frame(200, 2), tolerance=0.05)


def test_mean_diff_different_sizes_never_settled():
    checker = MeanDiffSettleChecker()
    small = jpeg_frame(128, 1, width=32, height=32)
    assert not checker.settled(jpeg_frame(128, 1), small, tolerance=1.0)


def test_returns_frame_once_stable_for_is_reached():
    frames = [jpeg_frame(10, n) for n in range(4)]
    result = wait_until_settled(
        scripted(frames), checker=ScriptChecker([True, True, True]), stable_for=3
    )
    assert result == frames[3]


def test_unstable_pair_resets_the_counter():
    frames = [jpeg_frame(10, n) for n in range(6)]
    result = wait_until_settled(
        scripted(frames),
        checker=ScriptChecker([False, False, True, True, True]),
        stable_for=3,
    )
    assert result == frames[5]


def test_timeout_raises_with_last_frame_attached():
    frames = [jpeg_frame(10, n) for n in range(4)]
    cycling = itertools.cycle(frames)
    with pytest.raises(SettleTimeoutError) as exc:
        wait_until_settled(
            lambda: next(cycling),
            checker=ScriptChecker(None),
            timeout_s=0.02,
            sleep=lambda s: None,
        )
    assert isinstance(exc.value.last_frame, Frame)


def test_tolerance_is_plumbed_to_checker():
    checker = ScriptChecker([True])
    wait_until_settled(
        scripted([jpeg_frame(10, 1), jpeg_frame(10, 2)]),
        checker=checker,
        tolerance=0.2,
        stable_for=1,
    )
    assert checker.tolerances == [0.2]


def test_refresh_errors_propagate():
    def _boom() -> Frame:
        raise StaleFrame("no signal")

    with pytest.raises(StaleFrame):
        wait_until_settled(_boom, checker=ScriptChecker([True]))


@pytest.mark.parametrize("kwargs", [{"stable_for": 0}, {"timeout_s": 0}, {"poll_s": -1.0}])
def test_invalid_budgets_rejected(kwargs):
    with pytest.raises(ValueError):
        wait_until_settled(
            scripted([jpeg_frame(10, 1), jpeg_frame(10, 2)]),
            checker=ScriptChecker([True]),
            **kwargs,
        )


def test_default_checker_handles_identical_frames():
    frames = [jpeg_frame(128, n) for n in range(4)]
    result = wait_until_settled(scripted(frames), stable_for=3)
    assert result == frames[3]
