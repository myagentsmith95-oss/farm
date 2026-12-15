"""Repin tests: deterministic rewrite, never a guess."""

import pytest

from farm.diag.repin import apply_repin, plan_repin
from farm.diag.verdicts import Card

OLD = "pci-0000:0a:00.0-usb-0:2:1.0"
NEW = "pci-0000:00:1d.0-usb-0:1.3.1.2:1.0"
OTHER = "pci-0000:00:1d.0-usb-0:1.2:1.0"

RIG = """\
# Rig wiring: USB port paths, not /dev/videoN (C66: numbers shift on reset).
seats:
  - device_id: seat1
    input_modes: [hid]
    video_dev: OTHER
    board_serial: usb-1a86_USB_Single_Serial_5C63001367-if00
  - device_id: seat2
    input_modes: [hid]
    video_dev: OLD
    board_serial: usb-1a86_USB_Single_Serial_5C63002523-if00
"""


def _cards(*pins):
    return [Card(pin=pin, node=f"/dev/video{i}") for i, pin in enumerate(pins)]


def test_noop_when_everything_resolves() -> None:
    plan = plan_repin({"seat1": OTHER, "seat2": NEW}, _cards(OTHER, NEW))
    assert plan.action == "noop"
    assert plan.changes == {}


def test_single_moved_card_is_apply() -> None:
    plan = plan_repin({"seat1": OTHER, "seat2": OLD}, _cards(OTHER, NEW))
    assert plan.action == "apply"
    assert plan.changes == {"seat2": NEW}
    assert OLD in plan.detail and NEW in plan.detail


def test_two_moved_cards_is_ambiguous() -> None:
    plan = plan_repin({"seat1": OLD, "seat2": "pci-x"}, _cards(NEW, "pci-y"))
    assert plan.action == "ambiguous"
    assert plan.changes == {}


def test_missing_with_no_unmatched_is_ambiguous() -> None:
    plan = plan_repin({"seat1": OTHER, "seat2": OLD}, _cards(OTHER))
    assert plan.action == "ambiguous"


def test_apply_rewrites_only_the_pin_line(tmp_path) -> None:
    rig = tmp_path / "rig.yaml"
    rig.write_text(RIG.replace("OTHER", OTHER).replace("OLD", OLD))
    plan = plan_repin({"seat1": OTHER, "seat2": OLD}, _cards(OTHER, NEW))
    apply_repin(rig, plan)
    text = rig.read_text()
    assert f"video_dev: {NEW}" in text
    assert f"video_dev: {OTHER}" in text
    assert OLD not in text
    assert text.startswith("# Rig wiring")
    assert "board_serial: usb-1a86_USB_Single_Serial_5C63002523-if00" in text


def test_apply_refuses_non_apply_plan(tmp_path) -> None:
    rig = tmp_path / "rig.yaml"
    rig.write_text("seats: []\n")
    plan = plan_repin({"seat1": OTHER}, _cards())
    assert plan.action == "ambiguous"
    with pytest.raises(ValueError):
        apply_repin(rig, plan)


def test_apply_refuses_stale_plan(tmp_path) -> None:
    rig = tmp_path / "rig.yaml"
    rig.write_text(RIG.replace("OTHER", OTHER).replace("OLD", "pci-changed"))
    plan = plan_repin({"seat1": OTHER, "seat2": OLD}, _cards(OTHER, NEW))
    with pytest.raises(ValueError):
        apply_repin(rig, plan)
