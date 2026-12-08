"""Device identity over a fake transport (canned getprop, no device)."""

from farm.registry.device_identity import collect_device_info, with_board


class FakeTransport:
    def __init__(self, values):
        self.values = values
        self.sent = []

    def run(self, argv, timeout_s):
        self.sent.append(list(argv))
        if len(argv) >= 5 and argv[1:3] == ["settings", "get"]:
            key = "settings:" + argv[-1]
        elif len(argv) >= 2 and argv[1] == "ip":
            key = "ip:wlan0"
        else:
            key = argv[-1]
        if key in self.values:
            return 0, (self.values[key] + "\n").encode(), b""
        return 1, b"", b"FAIL"


VALUES = {
    "ro.product.model": "SM-G965F",
    "ro.serialno": "emulator-5554",
    "ro.build.version.release": "10",
    "settings:android_id": "abc123",
}


def test_collect_reads_only_getprop_and_settings():
    identity = collect_device_info(FakeTransport(VALUES), "seat9")
    assert identity.seat_id == "seat9"
    assert identity.model == "SM-G965F"
    assert identity.phone_serial == "emulator-5554"
    assert identity.android_release == "10"
    assert identity.android_id == "abc123"
    assert identity.board_serial is None


def test_with_board_returns_new_record_with_hid_link():
    identity = collect_device_info(FakeTransport(VALUES), "seat9")
    linked = with_board(identity, "5C63002523")
    assert linked.board_serial == "5C63002523"
    assert linked.phone_serial == "emulator-5554"
    assert identity.board_serial is None


def test_with_hardware_serial_links_settings_serial():
    from farm.registry.device_identity import with_hardware_serial

    identity = collect_device_info(FakeTransport(VALUES), "seat9")
    linked = with_hardware_serial(identity, "RF8K0000000")
    assert linked.hardware_serial == "RF8K0000000"
    assert identity.hardware_serial is None


def test_missing_keys_become_none_not_failure():
    identity = collect_device_info(FakeTransport({}), "seat9")
    assert identity.model is None
    assert identity.phone_serial is None
    assert identity.ip is None


def test_collect_reads_wifi_ip():
    identity = collect_device_info(
        FakeTransport(
            {
                **VALUES,
                "ip:wlan0": "16: wlan0    inet 192.168.0.155/24 brd x scope global",
            }
        ),
        "seat9",
    )
    assert identity.ip == "192.168.0.155"
