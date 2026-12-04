"""Gate on the custom HID report descriptor in the seat firmware.

The composite device is touch (report IDs 2, 3) + consumer control (ID 4) in
`TouchDevice.desc`; report ID 1 belongs to the stock `USBHIDKeyboard` class and
must never be claimed by the custom descriptor. A shared report ID would make
the kernel merge two collections and silently misplace fields — the class of
bug this gate exists to catch.

This test does not replace `hid_desc_check.py` (kept outside the repo, see the
runbook wire-capture playbook); it fails loudly on any descriptor edit so the
full checker gets run before the change lands.
"""
import re
from pathlib import Path

FIRMWARE = (
    Path(__file__).resolve().parents[2]
    / "firmware"
    / "esp32_seat"
    / "hil_touch_updated.ino"
)

# The only report IDs the custom descriptor may declare, in order.
EXPECTED_CUSTOM_IDS = [2, 3, 4]
# Owned by the stock USBHIDKeyboard class; claiming it here would merge two
# keyboard collections under one ID.
FORBIDDEN_ID = 1


def _defines(source: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for name, value in re.findall(r"#define\s+(RID_\w+|MAX_FINGERS)\s+(0x[0-9A-Fa-f]+|\d+)", source):
        values[name] = int(value, 0)
    return values


def _custom_report_ids(source: str, defines: dict[str, int]) -> list[int]:
    start = source.index("static const uint8_t desc[] = {")
    # The consumer collection ends the descriptor; take everything up to its close.
    region = source[start : source.index("0x81, 0x00,\n  0xC0", start) + len("0x81, 0x00,\n  0xC0")]
    ids: list[int] = []
    for token in re.findall(r"0x85,\s*([A-Z_0-9]+|0x[0-9A-Fa-f]+|\d+)", region):
        token = token.strip()
        if token in defines:
            ids.append(defines[token])
        elif token.lower().startswith("0x"):
            ids.append(int(token, 16))
        else:
            ids.append(int(token))
    return ids


def test_custom_descriptor_report_ids_are_stable():
    source = FIRMWARE.read_text(encoding="utf-8")
    ids = _custom_report_ids(source, _defines(source))
    assert ids == EXPECTED_CUSTOM_IDS, (
        f"custom HID descriptor report IDs changed to {ids}; if intentional, run "
        "hid_desc_check.py against the new descriptor (see HARDWARE_DIAGNOSTICS.md "
        "wire-capture playbook), then update EXPECTED_CUSTOM_IDS"
    )


def test_stock_keyboard_id_not_claimed_by_custom_descriptor():
    source = FIRMWARE.read_text(encoding="utf-8")
    ids = _custom_report_ids(source, _defines(source))
    assert FORBIDDEN_ID not in ids, (
        "custom descriptor claims report ID 1, which belongs to the stock "
        "USBHIDKeyboard class — the kernel would merge the two collections"
    )
