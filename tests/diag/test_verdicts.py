"""Fixture tests for farm.diag.verdicts: every recorded rig incident must
classify to exactly one verdict with exactly one fix.

Fixtures are recorded host outputs (kernel log lines, by-path snapshots,
frame hashes) with vendor specifics kept as data, never as logic: the
verdict engine matches generic shapes (dead host controller, vanished
device, stale pin, busy node, dark signal, frozen frames). The NEC
uPD720200 death of 2026-12-13 is one fixture among others proving that.
"""

from farm.diag.verdicts import RigState, diagnose


def _base_state(**overrides):
    args = {
        "controllers": [
            {"pci": "0000:00:1d.0", "driver": "ehci_hcd", "alive": True},
            {"pci": "0000:0a:00.0", "driver": "xhci_hcd", "alive": True},
        ],
        "kernel_lines": [],
        "cards": [
            {"pin": "pci-0000:00:1d.0-usb-0:1.2:1.0", "node": "/dev/video0"},
            {"pin": "pci-0000:00:1d.0-usb-0:1.3.1.2:1.0", "node": "/dev/video4"},
        ],
        "seat_pins": {
            "seat1": "pci-0000:00:1d.0-usb-0:1.2:1.0",
            "seat2": "pci-0000:00:1d.0-usb-0:1.3.1.2:1.0",
        },
        "holders": {},
        "signals": {"seat1": True, "seat2": True},
        "frame_hashes": {"seat1": ["a1", "b2", "c3"], "seat2": ["d4", "e5", "f6"]},
        "power_controls": {"1-1.2": "on", "1-1.3.1.2": "on"},
    }
    args.update(overrides)
    return RigState(**args)


def test_all_ok_when_nothing_wrong():
    report = diagnose(_base_state())
    assert report.verdict == "ALL_OK"
    assert report.fix_kind == "none"


def test_controller_death_beats_device_gone():
    """2026-12-13: xHCI host died, card vanished as collateral. The fix is
    the controller (reboot), not the cable — layer order matters."""
    report = diagnose(
        _base_state(
            controllers=[
                {"pci": "0000:00:1d.0", "driver": "ehci_hcd", "alive": True},
                {"pci": "0000:0a:00.0", "driver": "xhci_hcd", "alive": False},
            ],
            kernel_lines=[
                "xhci_hcd 0000:0a:00.0: xHCI host controller not responding, assume dead",
                "xhci_hcd 0000:0a:00.0: HC died; cleaning up",
                "usb 2-2: USB disconnect, device number 6",
                "uvcvideo 2-2:1.1: Failed to set UVC probe control : -110 (exp. 26).",
            ],
            cards=[
                {"pin": "pci-0000:00:1d.0-usb-0:1.2:1.0", "node": "/dev/video0"},
            ],
            seat_pins={
                "seat1": "pci-0000:00:1d.0-usb-0:1.2:1.0",
                "seat2": "pci-0000:0a:00.0-usb-0:2:1.0",
            },
        )
    )
    assert report.verdict == "CONTROLLER_DEAD"
    assert "0a:00.0" in report.detail
    assert report.fix_kind == "host"


def test_controller_death_is_generic_not_nec_specific():
    """Same shape on a different controller/driver: still CONTROLLER_DEAD,
    never a vendor-named verdict."""
    report = diagnose(
        _base_state(
            controllers=[
                {"pci": "0000:00:1d.0", "driver": "ehci_hcd", "alive": False},
            ],
            kernel_lines=[
                "ehci_hcd 0000:00:1d.0: host controller not responding, assume dead",
                "ehci_hcd 0000:00:1d.0: HC died; cleaning up",
            ],
            cards=[],
            seat_pins={"seat1": "pci-0000:00:1d.0-usb-0:1.2:1.0"},
        )
    )
    assert report.verdict == "CONTROLLER_DEAD"
    assert "NEC" not in report.detail and "uPD" not in report.detail


def test_plain_unplug_is_card_gone_not_controller_dead():
    """Disconnect lines with a living controller: cable/card, not host."""
    report = diagnose(
        _base_state(
            kernel_lines=["usb 2-2: USB disconnect, device number 6"],
            cards=[
                {"pin": "pci-0000:00:1d.0-usb-0:1.2:1.0", "node": "/dev/video0"},
            ],
            seat_pins={
                "seat1": "pci-0000:00:1d.0-usb-0:1.2:1.0",
                "seat2": "pci-0000:00:1d.0-usb-0:1.3.1.2:1.0",
            },
        )
    )
    assert report.verdict == "CARD_GONE"
    assert report.fix_kind == "physical"


def test_single_moved_card_is_recoverable():
    """2026-12-14: one stale pin, one unmatched card — deterministic repin."""
    report = diagnose(
        _base_state(
            seat_pins={
                "seat1": "pci-0000:00:1d.0-usb-0:1.2:1.0",
                "seat2": "pci-0000:0a:00.0-usb-0:2:1.0",
            },
        )
    )
    assert report.verdict == "PIN_STALE_RECOVERABLE"
    assert report.fix_kind == "config"
    assert "pci-0000:00:1d.0-usb-0:1.3.1.2:1.0" in report.detail


def test_two_moved_cards_is_ambiguous():
    report = diagnose(
        _base_state(
            cards=[
                {"pin": "pci-0000:00:1d.0-usb-0:1.9:1.0", "node": "/dev/video0"},
                {"pin": "pci-0000:00:1d.0-usb-0:1.9.1.2:1.0", "node": "/dev/video4"},
            ],
        )
    )
    assert report.verdict == "PIN_STALE_AMBIGUOUS"
    assert report.fix_kind == "human"


def test_busy_node_names_holder():
    report = diagnose(_base_state(holders={"/dev/video4": "pid 3580 (farm.app)"}))
    assert report.verdict == "NODE_BUSY"
    assert "3580" in report.detail
    assert report.fix_kind == "host"


def test_dark_signal_is_not_dead_card():
    report = diagnose(_base_state(signals={"seat1": True, "seat2": False}))
    assert report.verdict == "NO_SIGNAL"
    assert report.fix_kind == "physical"


def test_frozen_frames_differ_from_no_signal():
    """Identical hashes with a working card: stale pump, not dead hardware.
    Yesterday's confusion (taps fine, screen static) must land here."""
    report = diagnose(
        _base_state(
            frame_hashes={"seat1": ["a1", "b2", "c3"], "seat2": ["zz", "zz", "zz"]},
        )
    )
    assert report.verdict == "FROZEN"
    assert report.fix_kind == "host"


def test_static_screen_with_advancing_time_is_not_frozen():
    """Identical pixels but new captures arriving: a still screen (lock
    screen, idle home), not a stuck pump. This false positive fired live
    on 2026-12-15."""
    report = diagnose(
        _base_state(
            frame_hashes={"seat1": ["a1", "b2", "c3"], "seat2": ["zz", "zz", "zz"]},
            frame_times={"seat1": [10, 20, 30], "seat2": [11, 21, 31]},
        )
    )
    assert report.verdict == "ALL_OK"


def test_autosuspend_auto_is_advisory_not_failure():
    report = diagnose(
        _base_state(power_controls={"1-1.2": "auto", "1-1.3.1.2": "auto"})
    )
    assert report.verdict == "POWER_RISK"
    assert report.fix_kind == "host"


def test_power_risk_cleared_when_autosuspend_disabled_globally():
    """GRUB usbcore.autosuspend=-1: control=auto stays, but delay is
    negative (disabled) on every device — no risk left."""
    report = diagnose(
        _base_state(
            power_controls={"1-1.2": "auto", "1-1.3.1.2": "auto"},
            power_delays_ms={"1-1.2": -1000, "1-1.3.1.2": -1000},
            usbcore_autosuspend=-1,
        )
    )
    assert report.verdict == "ALL_OK"


def test_power_risk_fires_when_device_delay_positive():
    """Even with the module param disabled, a device explicitly given a
    positive delay with control=auto can autosuspend — that is real risk."""
    report = diagnose(
        _base_state(
            power_controls={"1-1.2": "auto", "1-1.3.1.2": "on"},
            power_delays_ms={"1-1.2": 2000, "1-1.3.1.2": 2000},
            usbcore_autosuspend=-1,
        )
    )
    assert report.verdict == "POWER_RISK"
    assert "1-1.2" in report.detail


def test_power_risk_cleared_when_device_delay_negative():
    report = diagnose(
        _base_state(
            power_controls={"1-1.2": "auto"},
            power_delays_ms={"1-1.2": -1000},
            usbcore_autosuspend=None,
        )
    )
    assert report.verdict == "ALL_OK"


def test_console_down_verdict_when_explicitly_down():
    report = diagnose(_base_state(console_alive=False))
    assert report.verdict == "CONSOLE_DOWN"
    assert report.fix_kind == "host"


def test_console_unknown_does_not_fail():
    report = diagnose(_base_state(console_alive=None))
    assert report.verdict == "ALL_OK"


def test_identity_mismatch_verdict():
    report = diagnose(
        _base_state(identity_mismatches={"seat2": "hue 14 vs expected 159"})
    )
    assert report.verdict == "IDENTITY_MISMATCH"
    assert report.layer == "identity"
    assert "seat2" in report.detail
    assert report.fix_kind == "physical"
