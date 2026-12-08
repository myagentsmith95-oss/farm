"""Device identity: link a seat to its physical phone, by reading — never typing.

One record joins three worlds: the ESP32 board serial (HID path), the
phone serial/model/android_id (ADB `getprop`, read-only), and the `device_id`
the EventLog already stamps on every action. Accounts and logs reference the
record; secret values never enter it.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict


@runtime_checkable
class ShellRunner(Protocol):
    """Minimal surface device_identity needs: run one argv command."""

    def run(self, argv: list[str], timeout_s: float) -> tuple[int, bytes, bytes]: ...


class DeviceIdentity(BaseModel):
    """Inventory facts for one seat. No credentials, no tokens, ever.

    The join key is the phone serial (unique per handset); `seat_id` is the
    farm slot it currently occupies and may change across rig rebuilds.
    `ip` is the last-seen WiFi address — accounts are registered under it,
    so reads of "which IP was this account created from" join here.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    seat_id: str
    board_serial: str | None = None
    phone_serial: str | None = None
    hardware_serial: str | None = None
    model: str | None = None
    android_id: str | None = None
    android_release: str | None = None
    ip: str | None = None


def _getprop(transport: ShellRunner, key: str, timeout_s: float) -> str | None:
    code, out, _ = transport.run(["shell", "getprop", key], timeout_s)
    if code != 0:
        return None
    value = out.decode("utf-8", errors="ignore").strip()
    return value or None


def _settings_get(
    transport: ShellRunner, table_key: str, timeout_s: float
) -> str | None:
    table, _, key = table_key.partition(" ")
    code, out, _ = transport.run(["shell", "settings", "get", table, key], timeout_s)
    if code != 0:
        return None
    value = out.decode("utf-8", errors="ignore").strip()
    return value or None


def _wifi_ip(transport: ShellRunner, timeout_s: float) -> str | None:
    """Last-seen WiFi address (the IP accounts are registered under)."""
    import re

    code, out, _ = transport.run(
        ["shell", "ip", "-o", "-4", "addr", "show", "wlan0"], timeout_s
    )
    if code != 0:
        return None
    match = re.search(rb"inet (\d+\.\d+\.\d+\.\d+)/", out)
    return match.group(1).decode("ascii") if match else None


def collect_device_info(
    transport: ShellRunner, seat_id: str, timeout_s: float = 15.0
) -> DeviceIdentity:
    """Read-only probe: getprop model/serial/release + android_id + WiFi IP."""
    return DeviceIdentity(
        seat_id=seat_id,
        model=_getprop(transport, "ro.product.model", timeout_s),
        phone_serial=_getprop(transport, "ro.serialno", timeout_s),
        android_release=_getprop(transport, "ro.build.version.release", timeout_s),
        android_id=_settings_get(transport, "secure android_id", timeout_s),
        ip=_wifi_ip(transport, timeout_s),
    )


def with_board(identity: DeviceIdentity, board_serial: str) -> DeviceIdentity:
    """Attach the HID board serial; returns a new record (frozen model)."""
    return identity.model_copy(update={"board_serial": board_serial})


def with_hardware_serial(
    identity: DeviceIdentity, hardware_serial: str
) -> DeviceIdentity:
    """Attach the Settings > Status serial; returns a new record (frozen model)."""
    return identity.model_copy(update={"hardware_serial": hardware_serial})
