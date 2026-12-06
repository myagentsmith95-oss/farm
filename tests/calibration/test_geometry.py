"""Geometry map: one tested home for every crop/RES/full-frame conversion.

Two real bugs came from hand-derived math: the 6% tap shift from syncing RES
to the wrong size (C111) and partial crops nobody labeled as partial (C117).
Every conversion below is pure (stdlib only, no devices) and pinned against
the conventions it must agree with: the overlay's full-frame remap and the
serial backend's normalized-to-pixel mapping.
"""
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from farm.console.overlay import remap_to_full_frame

LIVE_AREA = (713, 0, 1206, 1079)  # observed glass crop, both seats (area header)
FULL_W, FULL_H = 1920, 1080
RES_CALIBRATED = (494, 1019)  # enrolled tap space (C111)


def _tap(nx, ny):
    return {"kind": "tap", "x": nx, "y": ny, "mode": "hid"}


def test_area_size_is_inclusive_bounds():
    from farm.calibration.geometry import area_size

    assert area_size(LIVE_AREA) == (494, 1080)
    assert area_size((0, 0, 0, 0)) == (1, 1)


def test_full_frame_map_agrees_with_overlay_remap():
    from farm.calibration.geometry import crop_norm_to_full_norm

    for nx, ny in [(0.0, 0.0), (0.5, 0.25), (1.0, 1.0)]:
        mine = crop_norm_to_full_norm(nx, ny, LIVE_AREA, FULL_W, FULL_H)
        theirs = remap_to_full_frame(_tap(nx, ny), LIVE_AREA, FULL_W, FULL_H)
        assert mine == pytest.approx((theirs["x"], theirs["y"]))


def test_pixel_mapping_agrees_with_serial_backend():
    from farm.adapters.esp32_serial import Esp32SerialBackend
    from farm.calibration.geometry import norm_to_pixels
    from farm.contracts.actions import Tap
    from farm.testing.fake_serial import FakeEsp32Serial

    for nx, ny in [(0.0, 0.0), (0.5, 0.25), (1.0, 1.0)]:
        fake = FakeEsp32Serial()
        fake.feed("DONE")
        backend = Esp32SerialBackend(fake, 494, 1019)
        backend.perform(Tap(x=nx, y=ny))
        line = fake.sent[0].decode()
        _, xs, ys = line.split()
        assert (int(xs), int(ys)) == (
            norm_to_pixels(nx, 494),
            norm_to_pixels(ny, 1019),
        )


def test_c111_mismatch_is_flagged_with_percent():
    from farm.calibration.geometry import describe_mismatch

    assert describe_mismatch((494, 1080), (494, 1080)) is None
    note = describe_mismatch(RES_CALIBRATED, (494, 1080))
    assert note is not None and "5.6%" in note


def test_c124_compensation_inverts_external_viewport():
    from farm.calibration.geometry import compensate_board_x, compensate_board_y

    # Seat-2 dumpsys input Device 28: XTranslate -1563, XScale 0.128448,
    # display 1080 wide; RES 494x1080. Only raw 12168..20577 lands on screen.
    assert compensate_board_x(60, 494, 1080, -1563.0, 0.128448) == 199
    assert compensate_board_x(0, 494, 1080, -1563.0, 0.128448) == 183
    assert compensate_board_x(494, 494, 1080, -1563.0, 0.128448) == 310
    # Middle is the fixed point: center maps to center.
    assert compensate_board_x(247, 494, 1080, -1563.0, 0.128448) == 247
    # Y offset is 0 on our rig: identity through the viewport.
    assert compensate_board_y(700, 1080, 2220, 0.0, 0.067749) == 700
    assert compensate_board_y(1040, 1080, 2220, 0.0, 0.067749) == 1040


def test_seed_manifest_dims_match_real_jpegs():
    import cv2

    from farm.vision.corpus import load_manifest

    root = Path("corpus/seed-v1")
    for frame in load_manifest(root):
        img = cv2.imread(str(root / frame.file))
        h, w = img.shape[:2]
        assert (w, h) == (frame.width, frame.height)


@given(
    area=st.tuples(
        st.integers(0, 1500), st.integers(0, 800),
        st.integers(0, 1500), st.integers(0, 800),
    ).filter(lambda a: a[2] > a[0] and a[3] > a[1]),
    point=st.tuples(
        st.floats(0.0, 1.0, allow_nan=False),
        st.floats(0.0, 1.0, allow_nan=False),
    ),
)
def test_round_trip_is_identity(area, point):
    from farm.calibration.geometry import crop_norm_to_full, full_to_crop_norm

    fx, fy = crop_norm_to_full(*point, area, FULL_W, FULL_H)
    back = full_to_crop_norm(fx, fy, area, FULL_W, FULL_H)
    assert back[0] == pytest.approx(point[0], abs=1e-9)
    assert back[1] == pytest.approx(point[1], abs=1e-9)
