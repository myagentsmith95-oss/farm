"""Device store keyed by phone serial; log join reads last-seen IP."""

from farm.registry.device_identity import DeviceIdentity
from farm.registry.device_store import by_serial, last_ip_for_serial, upsert


def _ident(seat="seat2", serial="S1", ip="192.168.0.9"):
    return DeviceIdentity(seat_id=seat, phone_serial=serial, model="M", ip=ip)


def test_upsert_keys_by_phone_serial_not_seat(tmp_path):
    store = tmp_path / "devices.json"
    upsert(store, _ident(seat="seat2", serial="S1", ip="192.168.0.9"))
    upsert(store, _ident(seat="seat9", serial="S1", ip="192.168.0.10"))
    record = by_serial(store, "S1")
    assert record is not None
    assert record["ip"] == "192.168.0.10"
    assert record["seat_id"] == "seat9"
    assert last_ip_for_serial(store, "S1") == "192.168.0.10"


def test_unknown_serial_reads_none():
    assert by_serial("/nonexistent.json", "ZZ") is None
    assert last_ip_for_serial("/nonexistent.json", "ZZ") is None
