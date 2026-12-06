"""Device store: identities keyed by phone serial, readable next to logs.

The phone serial is the unique handset key; seat slots change, handsets do
not. EventLog lines carry `device_id` (the seat); `last_ip_for_seat` joins
seat -> serial -> last-seen IP so reads of "which IP was this account
registered under" resolve without touching the phones again. JSON file,
local only (var/), never committed.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from farm.registry.device_identity import DeviceIdentity


def _key(identity: DeviceIdentity) -> str:
    return identity.phone_serial or f"seat:{identity.seat_id}"


def upsert(store_path: str | Path, identity: DeviceIdentity) -> dict[str, object]:
    """Store one record under its handset key; returns the stored document."""
    path = Path(store_path)
    doc: dict[str, object] = {}
    if path.is_file():
        loaded = json.loads(path.read_text())
        if isinstance(loaded, dict):
            doc = loaded
    devices = doc.get("devices")
    if not isinstance(devices, dict):
        devices = {}
        doc["devices"] = devices
    record = identity.model_dump()
    record["stored_ns"] = time.monotonic_ns()
    devices[_key(identity)] = record
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return record


def by_serial(store_path: str | Path, phone_serial: str) -> dict[str, object] | None:
    """Fetch one handset record by its unique serial."""
    path = Path(store_path)
    if not path.is_file():
        return None
    doc = json.loads(path.read_text())
    devices = doc.get("devices")
    if not isinstance(devices, dict):
        return None
    record = devices.get(phone_serial)
    return record if isinstance(record, dict) else None


def last_ip_for_serial(store_path: str | Path, phone_serial: str) -> str | None:
    """Last-seen IP for a handset; None when unknown."""
    record = by_serial(store_path, phone_serial)
    if record is None:
        return None
    ip = record.get("ip")
    return ip if isinstance(ip, str) else None
