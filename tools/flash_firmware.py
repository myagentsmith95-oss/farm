#!/usr/bin/env python3
"""Compile once, then flash and verify any number of ESP32 boards.

Board identity always comes from the by-id serial discovered at run time, never
from a /dev/ttyACM number. One build is reused for every board; uploads and
verifications run sequentially, one board at a time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from farm.adapters.esp32_serial import SerialLike, open_esp32_no_reset
from farm.adapters.udev import enumerate_esp32

DEFAULT_FQBN = "esp32:esp32:esp32s3"
DEFAULT_CLI = "arduino-cli"
DEFAULT_SKETCH = (
    Path(__file__).resolve().parents[1] / "firmware" / "esp32_seat" / "hil_touch_updated.ino"
)
CommandRunner = Callable[[list[str]], tuple[int, str]]
Opener = Callable[[str], SerialLike]


@dataclass(frozen=True)
class BoardFlash:
    serial: str
    port: str
    uploaded: bool
    verified: bool
    detail: str


@dataclass(frozen=True)
class FlashReport:
    binary: str
    sha256: str
    sketch: str
    results: tuple[BoardFlash, ...]

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(r.uploaded and r.verified for r in self.results)


def _field(obj: object, name: str) -> object:
    """Read a field from a mapping (tests) or a udev dataclass (live)."""
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def select_boards(
    boards: Sequence[object], serials: Sequence[str], all_boards: bool
) -> list[object]:
    """Resolve an explicit set of boards, preserving the requested order."""
    if not serials and not all_boards:
        raise ValueError("select boards with --serial SERIAL (repeatable) or --all")
    if all_boards:
        return list(boards)
    available = sorted(str(_field(b, "serial")) for b in boards)
    selected: list[object] = []
    for serial in serials:
        matches = [b for b in boards if _field(b, "serial") == serial]
        if not matches:
            raise ValueError(
                f"no ESP32 board with serial {serial!r} is connected "
                f"(available: {', '.join(available) or 'none'})"
            )
        selected.append(matches[0])
    return selected


def _default_runner(argv: list[str]) -> tuple[int, str]:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=600, check=False)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _verify(port: str, opener: Opener, timeout_s: float) -> tuple[bool, str]:
    """After upload, require the board to answer PING with READY and identify itself.

    The VERSION reply is checked for shape (`OK <fw> <proto>`), not for a
    specific value — the tool flashes whatever sketch it was given. The
    firmware identity lands in the detail string so the log records *which*
    firmware answered, not just that something answered.
    """
    handle = opener(port)
    try:
        handle.write(b"PING\n")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            raw = handle.readline()
            if raw:
                text = raw.decode("utf-8", errors="ignore").strip()
                if text == "READY":
                    return _verify_version(handle, timeout_s)
            else:
                time.sleep(0.01)
        return False, "timeout waiting for READY"
    except (OSError, RuntimeError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        handle.close()


def _verify_version(handle: SerialLike, timeout_s: float) -> tuple[bool, str]:
    """Read the VERSION banner once; fail closed when it is missing or malformed."""
    handle.write(b"VERSION\n")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        raw = handle.readline()
        if raw:
            text = raw.decode("utf-8", errors="ignore").strip()
            if text.startswith("BOOT "):
                return False, f"board reset during VERSION check ({text})"
            if text.startswith("#") or not text:
                continue
            parts = text.split()
            if len(parts) == 3 and parts[0] == "OK":
                return True, f"READY, VERSION {parts[1]} {parts[2]}"
            return False, f"unexpected VERSION reply: {text}"
        time.sleep(0.01)
    return False, "no VERSION reply"


def flash_boards(
    sketch: Path,
    boards: Sequence[object],
    *,
    fqbn: str = DEFAULT_FQBN,
    cli: str = DEFAULT_CLI,
    runner: CommandRunner | None = None,
    opener: Opener | None = None,
    verify_timeout_s: float = 8.0,
) -> FlashReport:
    """Compile `sketch` once, then upload and verify each board in order."""
    run = _default_runner if runner is None else runner
    open_port = (lambda port: open_esp32_no_reset(port, baud=115200, timeout=0.2)) if opener is None else opener

    stem = sketch.stem
    sketch_root = Path(tempfile.mkdtemp(prefix="farm-sketch-"))
    build_dir: Path | None = None
    try:
        build_dir = Path(tempfile.mkdtemp(prefix="farm-fw-"))
        sketch_dir = sketch_root / stem
        sketch_dir.mkdir()
        if sketch.is_file():
            shutil.copy2(sketch, sketch_dir / sketch.name)

        code, output = run(
            [cli, "compile", "--fqbn", fqbn, "--build-path", str(build_dir), str(sketch_dir)]
        )
        if code != 0:
            raise RuntimeError(f"compile failed ({code}): {output}")

        binary = build_dir / f"{stem}.ino.bin"
        if not binary.is_file():
            raise RuntimeError(f"compiled binary not found at {binary}")
        sha256 = hashlib.sha256(binary.read_bytes()).hexdigest()

        results: list[BoardFlash] = []
        for board in boards:
            serial = str(_field(board, "serial"))
            port = str(_field(board, "port"))
            code, output = run(
                [cli, "upload", "--fqbn", fqbn, "--port", port, "--input-dir", str(build_dir)]
            )
            if code != 0:
                results.append(BoardFlash(serial, port, False, False, f"upload failed: {output}"))
                continue
            verified, detail = _verify(port, open_port, verify_timeout_s)
            results.append(BoardFlash(serial, port, True, verified, detail))

        return FlashReport(str(binary), sha256, sketch.name, tuple(results))
    finally:
        # Each build strands a multi-MB binary; never leave it behind (L4).
        shutil.rmtree(sketch_root, ignore_errors=True)
        if build_dir is not None:
            shutil.rmtree(build_dir, ignore_errors=True)


def write_log(path: Path, report: FlashReport) -> None:
    """Append one JSON record per flash run: identity, hash and per-board result."""
    record: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "sketch": report.sketch,
        "binary_sha256": report.sha256,
        # The build directory is removed after flashing (L4), so no path is
        # logged — a temp-dir path would be a dead pointer. The SHA-256 is the
        # artifact identity; `sketch` names the source.
        "build": "ephemeral, removed after upload",
        "boards": [asdict(r) for r in report.results],
        "ok": report.ok,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def print_report(report: FlashReport) -> None:
    print(f"sketch: {report.sketch}")
    print(f"sha256: {report.sha256} (build dir removed after upload)")
    for r in report.results:
        print(f"  {r.serial}  {r.port}")
        print(f"    upload={'OK' if r.uploaded else 'FAIL'}  verify={'OK' if r.verified else 'FAIL'}  {r.detail}")
    print(f"RESULT: {'OK' if report.ok else 'FAILED'}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sketch", type=Path, default=DEFAULT_SKETCH, help="path to the .ino file")
    parser.add_argument("--serial", action="append", default=[], help="board serial (repeatable)")
    parser.add_argument("--all", action="store_true", help="flash every discovered board")
    parser.add_argument("--fqbn", default=DEFAULT_FQBN)
    parser.add_argument("--cli", default=DEFAULT_CLI)
    parser.add_argument("--log", type=Path, help="append a JSON record to this file")
    parser.add_argument("--verify-timeout", type=float, default=8.0)
    args = parser.parse_args(argv)

    try:
        if not args.sketch.is_file():
            raise ValueError(f"sketch not found: {args.sketch}")
        boards = select_boards(enumerate_esp32(), args.serial, args.all)
        print(f"flashing {len(boards)} board(s): {', '.join(str(_field(b, 'serial')) for b in boards)}")
        report = flash_boards(
            args.sketch,
            boards,
            fqbn=args.fqbn,
            cli=args.cli,
            verify_timeout_s=args.verify_timeout,
        )
        if args.log:
            write_log(args.log, report)
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"setup error: {exc}")
        return 2

    print_report(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
