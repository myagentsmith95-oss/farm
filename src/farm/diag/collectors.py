"""Evidence collectors for rig diagnosis: sysfs, kernel log, holders, frames.

Every collector takes its source as a parameter (a root path, a runner,
or a read callable) so tests inject fakes; production passes the real
roots. No farm imports except contracts (layer rule): hardware-touching
readers (console/direct device opens) live in tools/rig_doctor.py.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from farm.contracts.errors import StaleFrame
from farm.contracts.frame import Frame
from farm.diag.verdicts import Controller


class Runner(Protocol):
    """Minimal surface collectors need: run one argv command."""

    def run(self, argv: list[str], timeout_s: float) -> tuple[int, bytes, bytes]: ...


_USB_CLASS_PREFIX = "0x0c03"
_USB_DEVICE_RE = re.compile(r"^\d+-\d+(\.\d+)*$")
_USB_LOG_TOKENS = ("usb", "xhci", "ehci", "ohci", "uhci", "uvcvideo")


def pci_usb_controllers(sysfs_root: str | Path = "/sys") -> list[Controller]:
    """USB host controllers present on PCI. Presence only: a dead-but-listed
    controller is marked by the verdict engine from kernel evidence."""
    found = []
    for entry in sorted(Path(sysfs_root, "bus/pci/devices").iterdir()):
        try:
            cls = (entry / "class").read_text().strip()
        except OSError:
            continue
        if not cls.startswith(_USB_CLASS_PREFIX):
            continue
        driver_link = entry / "driver"
        driver = ""
        try:
            driver = Path(os.readlink(driver_link)).name
        except OSError:
            pass
        found.append(Controller(pci=entry.name, driver=driver, alive=True))
    return found


def kernel_usb_lines(
    runner: Runner, timeout_s: float = 15.0, tail: int = 300
) -> list[str]:
    """Recent kernel lines about USB/video. Empty on runner failure:
    missing logs are not evidence."""
    code, out, _ = runner.run(
        ["journalctl", "-k", "-n", str(tail), "--no-pager", "-q"], timeout_s
    )
    if code != 0:
        return []
    lines = []
    for raw in out.decode("utf-8", errors="ignore").splitlines():
        lowered = raw.lower()
        if any(token in lowered for token in _USB_LOG_TOKENS):
            lines.append(raw.strip())
    return lines


def usb_power_states(sysfs_root: str | Path = "/sys") -> dict[str, str]:
    """power/control per USB device port ("on" vs "auto")."""
    states = {}
    for entry in sorted(Path(sysfs_root, "bus/usb/devices").iterdir()):
        if not _USB_DEVICE_RE.match(entry.name):
            continue
        try:
            states[entry.name] = (entry / "power" / "control").read_text().strip()
        except OSError:
            continue
    return states


def usb_power_delays(sysfs_root: str | Path = "/sys") -> dict[str, int]:
    """autosuspend_delay_ms per USB device port. Negative means disabled
    (what usbcore.autosuspend=-1 writes on probe)."""
    delays = {}
    for entry in sorted(Path(sysfs_root, "bus/usb/devices").iterdir()):
        if not _USB_DEVICE_RE.match(entry.name):
            continue
        try:
            raw = (entry / "power" / "autosuspend_delay_ms").read_text().strip()
            delays[entry.name] = int(raw)
        except (OSError, ValueError):
            continue
    return delays


def usbcore_autosuspend(sysfs_root: str | Path = "/sys") -> int | None:
    """Kernel default autosuspend delay in seconds; -1 means disabled."""
    try:
        raw = (
            Path(sysfs_root, "module/usbcore/parameters/autosuspend")
            .read_text()
            .strip()
        )
        return int(raw)
    except (OSError, ValueError):
        return None


def video_holders(
    proc_root: str | Path, nodes: list[str], exclude_pid: int | None = None
) -> dict[str, str]:
    """Map held video nodes to 'pid N (comm)' via /proc fd scan.

    `exclude_pid` skips the caller's own process — a direct-mode probe holds
    the card itself, so without this it reports itself as the holder.
    """
    wanted = {Path(node).name for node in nodes}
    holders = {}
    proc = Path(proc_root)
    try:
        pids = [p for p in proc.iterdir() if p.name.isdigit()]
    except OSError:
        return {}
    for pid in pids:
        if exclude_pid is not None and pid.name == str(exclude_pid):
            continue
        fd_dir = pid / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                target = Path(os.readlink(fd)).name
            except OSError:
                continue
            if target in wanted:
                try:
                    comm = (pid / "comm").read_text().strip()
                except OSError:
                    comm = "?"
                holders[f"/dev/{target}"] = f"pid {pid.name} ({comm})"
    return holders


def sample_frames(
    read: Callable[[str], Frame], seats: list[str], n: int = 3, interval_s: float = 1.0
) -> tuple[dict[str, list[str]], dict[str, bool], dict[str, list[int]]]:
    """Hash n frames per seat plus their capture times; a StaleFrame read
    means no signal. Identical pixels with advancing times is a static
    screen, not a frozen pump — space samples wider than the pump's idle
    period so a stuck pump cannot hide behind its cache."""
    hashes: dict[str, list[str]] = {}
    signals: dict[str, bool] = {}
    times: dict[str, list[int]] = {}
    for seat in seats:
        seat_hashes = []
        seat_times = []
        live = True
        for i in range(n):
            try:
                frame = read(seat)
            except StaleFrame:
                live = False
                break
            seat_hashes.append(hashlib.sha256(frame.data).hexdigest())
            seat_times.append(frame.captured_ns)
            if i < n - 1 and interval_s > 0:
                time.sleep(interval_s)
        hashes[seat] = seat_hashes
        signals[seat] = live and bool(seat_hashes)
        times[seat] = seat_times
    return hashes, signals, times
