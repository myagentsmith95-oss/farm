"""Per-seat rig file: parsing, validation, hardware coverage."""

import pytest

from farm.registry.seat_config import load_seats_file

SEAT2 = {
    "device_id": "seat2",
    "input_modes": ["hid"],
    "video_dev": "usb-534d:2109-pci-0000:0a:00.0",
    "board_serial": "5C63002523",
    "res_w": 494,
    "res_h": 1080,
    "touch_comp": {
        "display_w": 1080,
        "display_h": 2220,
        "x_translate": -1563,
        "x_scale": 0.128448,
        "y_translate": 0,
        "y_scale": 0.067749,
    },
    "display_w": 1080,
    "display_h": 2220,
}


def _write(tmp_path, seats):
    import yaml

    path = tmp_path / "seats.yaml"
    path.write_text(yaml.safe_dump({"seats": seats}))
    return path


def test_loads_valid_two_mode_seat(tmp_path):
    seats = load_seats_file(_write(tmp_path, [SEAT2]))
    assert len(seats) == 1
    assert seats[0].device_id == "seat2"
    assert seats[0].touch_comp is not None
    assert seats[0].touch_comp.x_translate == -1563


def test_loads_optional_visual_id(tmp_path):
    with_id = dict(SEAT2, visual_id={"hue": 159, "hue_tolerance": 20, "sat_min": 0.5})
    seats = load_seats_file(_write(tmp_path, [with_id]))
    assert seats[0].visual_id is not None
    assert seats[0].visual_id.hue == 159


def test_rejects_out_of_range_visual_id(tmp_path):
    bad = dict(SEAT2, visual_id={"hue": 190})
    with pytest.raises(ValueError):
        load_seats_file(_write(tmp_path, [bad]))


def test_rejects_duplicate_device_id(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        load_seats_file(_write(tmp_path, [SEAT2, SEAT2]))


def test_hid_needs_video_and_board(tmp_path):
    bad = dict(SEAT2)
    del bad["board_serial"]
    with pytest.raises(ValueError, match="board_serial"):
        load_seats_file(_write(tmp_path, [bad]))


def test_adb_needs_adb_serial(tmp_path):
    bad = dict(SEAT2, input_modes=["adb"])
    with pytest.raises(ValueError, match="adb_serial"):
        load_seats_file(_write(tmp_path, [bad]))


def test_touch_comp_needs_display_size(tmp_path):
    bad = dict(SEAT2)
    del bad["display_w"]
    with pytest.raises(ValueError, match="display_w"):
        load_seats_file(_write(tmp_path, [bad]))


def test_adb_only_seat_loads(tmp_path):
    seat = {
        "device_id": "seat3",
        "input_modes": ["adb"],
        "adb_serial": "192.168.0.99:5555",
        "display_w": 1080,
        "display_h": 2400,
    }
    seats = load_seats_file(_write(tmp_path, [seat]))
    assert seats[0].adb_serial == "192.168.0.99:5555"


def test_adb_needs_display_size(tmp_path):
    seat = {
        "device_id": "seat3",
        "input_modes": ["adb"],
        "adb_serial": "192.168.0.99:5555",
    }
    with pytest.raises(ValueError, match="display_w"):
        load_seats_file(_write(tmp_path, [seat]))


def test_device_serial_is_optional_and_carried(tmp_path):
    seat = dict(SEAT2)
    seat["device_serial"] = "RF8K0000000"
    seats = load_seats_file(_write(tmp_path, [seat]))
    assert seats[0].device_serial == "RF8K0000000"
    plain = load_seats_file(_write(tmp_path, [SEAT2]))
    assert plain[0].device_serial is None
