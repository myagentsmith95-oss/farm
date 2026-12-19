"""rig_doctor check: composition of collected facts into one verdict."""

import pytest

from tools import rig_doctor


def _collected(**overrides):
    base = {
        "controllers": [],
        "kernel_lines": [],
        "cards": [],
        "seat_pins": {},
        "holders": {},
        "signals": {},
        "frame_hashes": {},
        "power_controls": {},
    }
    base.update(overrides)
    return base


def test_check_ok_for_healthy_rig() -> None:
    report = rig_doctor.check(_collected())
    assert report.verdict == "ALL_OK"


def test_check_controller_dead() -> None:
    report = rig_doctor.check(
        _collected(
            controllers=[{"pci": "0000:0a:00.0", "driver": "xhci_hcd", "alive": False}],
            kernel_lines=["xhci_hcd 0000:0a:00.0: HC died; cleaning up"],
            seat_pins={"seat2": "pci-0000:0a:00.0-usb-0:2:1.0"},
        )
    )
    assert report.verdict == "CONTROLLER_DEAD"
    assert "0a:00.0" in report.detail


def test_format_report_names_verdict_and_fix() -> None:
    report = rig_doctor.check(
        _collected(
            cards=[{"pin": "pci-0000:00:1d.0-usb-0:1.2:1.0", "node": "/dev/video0"}],
            seat_pins={
                "seat1": "pci-0000:00:1d.0-usb-0:1.2:1.0",
                "seat2": "pci-0000:00:1d.0-usb-0:1.9:1.0",
            },
        )
    )
    text = rig_doctor.format_report(report)
    assert "CARD_GONE" in text
    assert "reseat" in text


def test_json_report_is_single_line_machine_readable() -> None:
    import json

    report = rig_doctor.check(_collected())
    text = rig_doctor.report_json(report)
    assert "\n" not in text
    data = json.loads(text)
    assert data["verdict"] == "ALL_OK"
    assert data["layer"] == "none"
    assert "fix" in data


def test_check_console_down() -> None:
    report = rig_doctor.check(_collected(console_alive=False))
    assert report.verdict == "CONSOLE_DOWN"


def test_format_vision_health() -> None:
    from farm.vision.recognition import RecognitionHealth

    ok = rig_doctor.format_vision_health(
        RecognitionHealth(available=True, engine="opencv-template+maa", detail="ok")
    )
    assert ok.startswith("vision: OK")
    bad = rig_doctor.format_vision_health(
        RecognitionHealth(available=False, engine="opencv-template+maa", detail="down")
    )
    assert bad.startswith("vision: UNAVAILABLE")
    assert "down" in bad


def test_check_identities_flags_swapped_seat() -> None:
    import cv2
    import numpy as np

    from farm.contracts.frame import Frame, FrameSource
    from farm.registry.seat_config import SeatConfig, VisualId

    hsv = np.zeros((40, 40, 3), dtype=np.uint8)
    hsv[:, :] = (14, 200, 200)  # orange-looking frame
    ok, data = cv2.imencode(".jpg", hsv)
    assert ok
    frame = Frame(
        width=40,
        height=40,
        captured_ns=1,
        source=FrameSource.UVC,
        data=data.tobytes(),
    )
    seats = [
        SeatConfig(
            device_id="seat1",
            input_modes=["hid"],
            video_dev="p1",
            board_serial="b1",
            visual_id=VisualId(hue=14),
        ),
        SeatConfig(
            device_id="seat2",
            input_modes=["hid"],
            video_dev="p2",
            board_serial="b2",
            visual_id=VisualId(hue=159),
        ),
    ]
    mismatches = rig_doctor.check_identities(seats, {"seat1": frame, "seat2": frame})
    assert "seat2" in mismatches
    assert "seat1" not in mismatches


def test_format_cards_lists_pins_nodes_and_seats() -> None:
    text = rig_doctor.format_cards(
        _collected(
            cards=[{"pin": "pci-0000:00:1d.0-usb-0:1.2:1.0", "node": "/dev/video0"}],
            seat_pins={
                "seat1": "pci-0000:00:1d.0-usb-0:1.2:1.0",
                "seat2": "pci-0000:00:1d.0-usb-0:1.9:1.0",
            },
        )
    )
    assert "/dev/video0" in text
    assert "pci-0000:00:1d.0-usb-0:1.2:1.0" in text
    assert "seat1" in text
    assert "missing" in text


def test_exit_code_matches_verdict() -> None:
    assert rig_doctor.exit_for("ALL_OK") == 0
    assert rig_doctor.exit_for("POWER_RISK") == 0
    assert rig_doctor.exit_for("NO_SIGNAL") == 1
    assert rig_doctor.exit_for("CONTROLLER_DEAD") == 1
    assert rig_doctor.exit_for("PIN_STALE_RECOVERABLE") == 1


def test_direct_reader_reports_unopenable_as_dark() -> None:
    from farm.contracts.errors import StaleFrame

    def fail(node: str):
        raise OSError(16, "Device or resource busy")

    reader = rig_doctor.DirectReader({"seat2": "/dev/video4"}, opener=fail)
    with pytest.raises(StaleFrame):
        reader("seat2")
    reader.close()


def test_direct_reader_reports_unreadable_as_dark() -> None:
    from farm.contracts.errors import CaptureError, StaleFrame

    class Dead:
        def start(self) -> None:
            return None

        def refresh(self):
            raise CaptureError("capture read failed")

        def close(self) -> None:
            return None

    reader = rig_doctor.DirectReader(
        {"seat2": "/dev/video4"}, opener=lambda node: Dead()
    )
    with pytest.raises(StaleFrame):
        reader("seat2")
    reader.close()
