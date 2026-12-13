"""Capture image helpers, tested with synthetic frames — no camera needed."""
import cv2
import numpy as np
import pytest

from farm.adapters.uvc_cv2 import (
    UvcCaptureSource,
    find_active_area,
    is_color_bars,
    stable_area,
)


def color_bar_frame():
    hsv = np.zeros((1080, 1920, 3), dtype=np.uint8)
    hsv[:, :, 0] = 90
    hsv[:, :, 1] = 255
    hsv[:, :, 2] = 255
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


def phone_frame():
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[0:1019, 713:1207] = 200
    return frame


def test_finds_portrait_phone_inside_pillarboxes():
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[0:1019, 713:1207] = 200
    assert find_active_area(frame) == (713, 0, 1206, 1018)


def test_dim_screen_is_detected_by_coverage_not_mean():
    # Dim content (luma 30 covering 80% of the phone rect) has a column mean
    # of 24, below the old bg+25 threshold, but clearly covers the area.
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[0:1019, 713:1207, :] = 30
    assert find_active_area(frame) == (713, 0, 1206, 1018)


def test_dark_glass_found_by_floor_not_brightness():
    # Drawer-like frame: dark gradient floor (luma 8) with a bright search
    # bar and nav dots. Brightness coverage would amputate the dark bands;
    # the backlight floor (pillarboxes are pure 0) marks the whole glass.
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[:, 713:1207] = 8
    frame[40:80, 750:1170] = 200
    frame[1040:1050, 900:1020] = 220
    assert find_active_area(frame) == (713, 0, 1206, 1079)


def test_padded_crop_serves_glass_with_margin():
    class FakeCap:
        def read(self):
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            frame[:, 713:1207] = 8
            frame[40:80, 750:1170] = 200
            return True, frame

    source = UvcCaptureSource("/dev/fake", signal_timeout_s=0.2, retry_interval_s=0.01)
    source._cap = FakeCap()
    source._started = True
    frame = source.refresh()
    assert frame.area == (713, 0, 1206, 1079)
    assert (frame.width, frame.height) == (510, 1080)


def test_no_signal_returns_none():
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert find_active_area(frame) is None


def test_wide_test_pattern_is_rejected():
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[:, :] = 200
    assert find_active_area(frame) is None


def test_solid_high_saturation_is_no_signal():
    hsv = np.zeros((36, 64, 3), dtype=np.uint8)
    hsv[:, :, 0] = 90
    hsv[:, :, 1] = 255
    hsv[:, :, 2] = 255
    frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    assert is_color_bars(frame) is True


def test_neutral_photo_is_not_no_signal():
    frame = np.full((36, 64, 3), 128, dtype=np.uint8)
    frame[10:20, 10:30] = 40
    assert is_color_bars(frame) is False


def test_stable_area_picks_the_dominant_cluster():
    jittery = [
        (713, 10, 1205, 1059),
        (746, 17, 1202, 1060),
        (715, 12, 1204, 1058),
        (743, 15, 1203, 1061),
        (714, 11, 1205, 1060),
    ]
    area = stable_area(jittery)
    assert area is not None
    assert 713 <= area[0] <= 715
    assert 1204 <= area[2] <= 1205


def test_stable_area_needs_enough_good_samples():
    assert stable_area([(713, 10, 1205, 1059), None]) is None


def test_refresh_waits_for_hdmi_lock_after_color_bars():
    class FakeCap:
        def __init__(self, frames):
            self.frames = frames
            self.index = 0

        def read(self):
            frame = self.frames[min(self.index, len(self.frames) - 1)]
            self.index += 1
            return True, frame

    source = UvcCaptureSource(
        "/dev/fake", signal_timeout_s=0.2, retry_interval_s=0.01
    )
    source._cap = FakeCap([color_bar_frame(), color_bar_frame(), phone_frame()])
    source._started = True
    frame = source.refresh()
    # Glass plus the _PAD margin per side, clamped to the capture.
    assert frame.width == 510 and frame.height == 1027
    assert source.area == (713, 0, 1206, 1018)


def test_raw_mode_serves_full_frame_with_detected_area():
    class FakeCap:
        def read(self):
            return True, phone_frame()

    source = UvcCaptureSource(
        "/dev/fake", signal_timeout_s=0.2, retry_interval_s=0.01, crop=False
    )
    source._cap = FakeCap()
    source._started = True
    frame = source.refresh()
    assert (frame.width, frame.height) == (1920, 1080)
    assert frame.area == (713, 0, 1206, 1018)


def test_raw_mode_still_rejects_no_signal():
    class FakeCap:
        def read(self):
            return True, color_bar_frame()

    source = UvcCaptureSource(
        "/dev/fake", signal_timeout_s=0.05, retry_interval_s=0.01, crop=False
    )
    source._cap = FakeCap()
    source._started = True
    try:
        source.refresh()
        assert False, "expected StaleFrame"
    except Exception as exc:
        assert type(exc).__name__ == "StaleFrame"


def phone_frame_at(x0, y0, x1, y1):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[y0 : y1 + 1, x0 : x1 + 1] = 200
    return frame


def test_refresh_discards_stale_buffered_frames():
    class FakeCap:
        def __init__(self, frames):
            self.frames = frames
            self.index = 0

        def read(self):
            frame = self.frames[min(self.index, len(self.frames) - 1)]
            self.index += 1
            return True, frame

    cap = FakeCap(
        [phone_frame_at(713, 0, 1206, 1018), phone_frame_at(600, 50, 1000, 900)]
    )
    source = UvcCaptureSource(
        "/dev/fake", drain=2, signal_timeout_s=0.2, retry_interval_s=0.01
    )
    source._cap = cap
    source._started = True
    source.refresh()
    assert source.area == (600, 50, 1000, 900)
    assert cap.index == 2


def test_refresh_rejects_a_zero_drain():
    with pytest.raises(ValueError):
        UvcCaptureSource("/dev/fake", drain=0)


def test_refresh_times_out_when_signal_never_appears():
    class FakeCap:
        def read(self):
            return True, color_bar_frame()

    source = UvcCaptureSource(
        "/dev/fake", signal_timeout_s=0.05, retry_interval_s=0.01
    )
    source._cap = FakeCap()
    source._started = True
    try:
        source.refresh()
        assert False, "expected StaleFrame"
    except Exception as exc:
        assert type(exc).__name__ == "StaleFrame"


class ScriptedCap:
    """Replays a script of frames, holding the last one."""

    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def read(self):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return True, frame


def glass_frame(x0=713, y0=0, x1=1206, y1=1079, floor=8):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[y0 : y1 + 1, x0 : x1 + 1] = floor
    frame[y0 + 40 : y0 + 80, x0 + 37 : x1 - 36] = 200
    return frame


def test_latch_freezes_crop_across_content_change():
    from farm.adapters.uvc_cv2 import UvcCaptureSource

    frames = [glass_frame()] * 4 + [glass_frame(800, 100, 1100, 900)] * 5
    source = UvcCaptureSource("/dev/fake", signal_timeout_s=0.2,
                              retry_interval_s=0.01, drain=1)
    source._cap = ScriptedCap(frames)
    source._started = True
    dims = set()
    for _ in range(9):
        frame = source.refresh()
        dims.add((frame.width, frame.height))
    assert dims == {(510, 1080)}
    assert source.area == (713, 0, 1206, 1079)


def test_latch_serves_through_fullbright_blindness():
    from farm.adapters.uvc_cv2 import UvcCaptureSource

    frames = [glass_frame()] * 4 + [np.full((1080, 1920, 3), 200, dtype=np.uint8)] * 3
    source = UvcCaptureSource("/dev/fake", signal_timeout_s=0.2,
                              retry_interval_s=0.01, drain=1)
    source._cap = ScriptedCap(frames)
    source._started = True
    for _ in range(4):
        source.refresh()
    for _ in range(3):
        frame = source.refresh()
        assert (frame.width, frame.height) == (510, 1080)


def test_latch_still_reports_true_dark():
    from farm.adapters.uvc_cv2 import UvcCaptureSource
    from farm.contracts.errors import StaleFrame

    frames = [glass_frame()] * 4 + [np.zeros((1080, 1920, 3), dtype=np.uint8)] * 2
    source = UvcCaptureSource("/dev/fake", signal_timeout_s=0.05,
                              retry_interval_s=0.01, drain=1)
    source._cap = ScriptedCap(frames)
    source._started = True
    for _ in range(4):
        source.refresh()
    try:
        source.refresh()
        assert False, "expected StaleFrame"
    except StaleFrame:
        pass


def test_sustained_shift_relatches():
    from farm.adapters.uvc_cv2 import UvcCaptureSource

    frames = [glass_frame()] * 4 + [glass_frame(800, 100, 1100, 900)] * 12
    source = UvcCaptureSource("/dev/fake", signal_timeout_s=0.2,
                              retry_interval_s=0.01, drain=1)
    source._cap = ScriptedCap(frames)
    source._started = True
    last = None
    for _ in range(16):
        last = source.refresh()
    assert (last.width, last.height) == (317, 817)
    assert source.area == (800, 100, 1100, 900)


class FailingCap:
    """Every read fails, like a card whose /dev node vanished mid-run."""

    def __init__(self):
        self.released = False

    def read(self):
        return False, None

    def isOpened(self):
        return True

    def release(self):
        self.released = True

    def set(self, *args):
        return True


class GoodCap:
    """Always delivers a phone frame."""

    def __init__(self):
        self.released = False

    def read(self):
        return True, phone_frame()

    def isOpened(self):
        return True

    def release(self):
        self.released = True

    def set(self, *args):
        return True


def test_reopen_switches_to_reresolved_node_after_streak():
    from farm.adapters.uvc_cv2 import UvcCaptureSource
    from farm.contracts.errors import CaptureError

    opened = []

    def opener(path):
        opened.append(path)
        return GoodCap() if path == "/dev/new" else FailingCap()

    source = UvcCaptureSource(
        "/dev/old", signal_timeout_s=0.2, retry_interval_s=0.01,
        resolve=lambda: "/dev/new", reopen_after=3, opener=opener,
        warmup=2,
    )
    source._cap = FailingCap()
    source._started = True
    for _ in range(3):
        with pytest.raises(CaptureError, match="capture read failed"):
            source.refresh()
    assert source.video_dev == "/dev/new"
    assert opened == ["/dev/new"]
    frame = source.refresh()
    assert frame.area is not None


def test_no_reopen_without_resolver():
    from farm.adapters.uvc_cv2 import UvcCaptureSource
    from farm.contracts.errors import CaptureError

    opened = []
    source = UvcCaptureSource(
        "/dev/old", signal_timeout_s=0.2, retry_interval_s=0.01,
        reopen_after=2, opener=opened.append,
    )
    old_cap = FailingCap()
    source._cap = old_cap
    source._started = True
    for _ in range(4):
        with pytest.raises(CaptureError, match="capture read failed"):
            source.refresh()
    assert opened == []
    assert source.video_dev == "/dev/old"
    assert source._cap is old_cap


def test_streak_resets_on_success():
    from farm.adapters.uvc_cv2 import UvcCaptureSource
    from farm.contracts.errors import CaptureError

    opened = []

    class ScriptedCap:
        def __init__(self, script):
            self.script = list(script)
            self.index = 0

        def read(self):
            entry = self.script[min(self.index, len(self.script) - 1)]
            self.index += 1
            return entry

        def isOpened(self):
            return True

        def release(self):
            pass

        def set(self, *args):
            return True

    good = (True, phone_frame())
    cap = ScriptedCap([(False, None), (False, None), good, (False, None), (False, None)])
    source = UvcCaptureSource(
        "/dev/old", signal_timeout_s=0.2, retry_interval_s=0.01,
        resolve=lambda: "/dev/new", reopen_after=3, drain=1,
        opener=lambda path: opened.append(path) or GoodCap(),
        warmup=1,
    )
    source._cap = cap
    source._started = True
    for _ in range(5):
        try:
            source.refresh()
        except CaptureError:
            pass
    assert opened == []


def test_no_signal_does_not_trigger_reopen():
    from farm.adapters.uvc_cv2 import UvcCaptureSource
    from farm.contracts.errors import StaleFrame

    opened = []
    source = UvcCaptureSource(
        "/dev/old", signal_timeout_s=0.05, retry_interval_s=0.01,
        resolve=lambda: "/dev/new", reopen_after=2,
        opener=lambda path: opened.append(path) or FailingCap(),
    )
    source._cap = _StaticColorCap()
    source._started = True
    for _ in range(3):
        with pytest.raises(StaleFrame):
            source.refresh()
    assert opened == []


class _StaticColorCap:
    """Module-level so the no-signal test stays readable."""

    def read(self):
        return True, color_bar_frame()

    def isOpened(self):
        return True

    def release(self):
        pass

    def set(self, *args):
        return True


def test_unresolvable_keeps_failing_cleanly():
    from farm.adapters.uvc_cv2 import UvcCaptureSource
    from farm.contracts.errors import CaptureError

    opened = []
    source = UvcCaptureSource(
        "/dev/old", signal_timeout_s=0.2, retry_interval_s=0.01,
        resolve=lambda: None, reopen_after=2,
        opener=lambda path: opened.append(path) or GoodCap(),
    )
    source._cap = FailingCap()
    source._started = True
    for _ in range(4):
        with pytest.raises(CaptureError, match="capture read failed"):
            source.refresh()
    assert opened == []
    assert source.video_dev == "/dev/old"


def test_reopen_resets_latch():
    from farm.adapters.uvc_cv2 import UvcCaptureSource
    from farm.contracts.errors import CaptureError

    source = UvcCaptureSource(
        "/dev/old", signal_timeout_s=0.2, retry_interval_s=0.01,
        resolve=lambda: "/dev/new", reopen_after=2,
        opener=lambda path: GoodCap(),
        warmup=1,
    )
    source._cap = FailingCap()
    source._started = True
    source._latched = (1, 2, 3, 4)
    for _ in range(2):
        with pytest.raises(CaptureError):
            source.refresh()
    assert source._latched is None
    assert source._votes == []
