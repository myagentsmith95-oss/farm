"""ADB transport: one seam for shell commands, fakes in tests, subprocess live.

`adb -s <serial> ...` argv lists only — never a shell string — so Text
payloads cannot inject a second command (same boundary rule as serial_v1).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@runtime_checkable
class AdbTransport(Protocol):
    def run(self, argv: list[str], timeout_s: float) -> tuple[int, bytes, bytes]:
        """Run one adb command. Returns (returncode, stdout, stderr)."""
        ...


@dataclass
class SubprocessAdbTransport:
    """Live transport. `serial` is the `adb devices` id (`...:5555` included)."""

    serial: str
    adb_bin: str = "adb"

    def run(self, argv: list[str], timeout_s: float) -> tuple[int, bytes, bytes]:
        proc = subprocess.run(
            [self.adb_bin, "-s", self.serial, *argv],
            capture_output=True,
            timeout=timeout_s,
        )
        return proc.returncode, proc.stdout, proc.stderr
