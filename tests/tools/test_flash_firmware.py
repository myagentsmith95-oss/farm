"""N-board flash tool: compile once, upload to every board, verify each."""

import hashlib
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from farm.testing.fake_serial import FakeEsp32Serial
from tools.flash_firmware import (
    BoardFlash,
    _field,
    flash_boards,
    select_boards,
    write_log,
)

BOARDS = [
    {
        "serial": "5C63001367",
        "port": "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63001367-if00",
    },
    {
        "serial": "5C63002523",
        "port": "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63002523-if00",
    },
]


@dataclass(frozen=True)
class DeviceLike:
    """Mirrors farm.adapters.udev.Esp32Device, which is a dataclass."""

    serial: str
    port: str


class RecordingRunner:
    """Fake arduino-cli: records calls and fabricates the compiled binary."""

    def __init__(self, *, fail_upload_for: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail_upload_for = fail_upload_for

    def __call__(self, argv: list[str]) -> tuple[int, str]:
        self.calls.append(list(argv))
        if argv[1] == "compile":
            build = Path(argv[argv.index("--build-path") + 1])
            build.mkdir(parents=True, exist_ok=True)
            (build / "sketch.ino.bin").write_bytes(b"firmware-bytes")
            return 0, "compiled"
        if argv[1] == "upload":
            port = argv[argv.index("--port") + 1]
            if port == self.fail_upload_for:
                return 1, "upload failed"
            return 0, "uploaded"
        raise AssertionError(f"unexpected command: {argv}")


class ReadySerial(FakeEsp32Serial):
    def __init__(
        self,
        *,
        answer: bool = True,
        version_reply: str = "OK touch-fw-3.4-pinch serial_v1",
    ) -> None:
        super().__init__()
        self.answer = answer
        self.version_reply = version_reply

    def write(self, data: bytes) -> int:
        result = super().write(data)
        if data == b"PING\n" and self.answer:
            self.feed("READY")
        elif data == b"VERSION\n" and self.answer:
            self.feed(self.version_reply)
        return result


def make_opener(*, answer_for: str | None = None):
    handles: dict[str, FakeEsp32Serial] = {}

    def opener(port: str) -> FakeEsp32Serial:
        handle = ReadySerial(answer=port != answer_for)
        handles[port] = handle
        return handle

    return opener, handles


def flash(sketch: Path, boards, *, runner=None, opener=None, **kwargs) -> tuple:
    if runner is None:
        runner = RecordingRunner()
    if opener is None:
        opener, _ = make_opener()
    kwargs.setdefault("verify_timeout_s", 0.05)
    report = flash_boards(sketch, boards, runner=runner, opener=opener, **kwargs)
    return report, runner


def test_field_reads_mappings_and_dataclasses():
    assert _field(BOARDS[0], "serial") == "5C63001367"
    assert _field(DeviceLike("x", "p"), "port") == "p"


def test_select_all_preserves_discovery_order():
    selected = select_boards(BOARDS, serials=[], all_boards=True)
    assert [b["serial"] for b in selected] == ["5C63001367", "5C63002523"]


def test_select_by_serial_respects_requested_order():
    selected = select_boards(
        BOARDS, serials=["5C63002523", "5C63001367"], all_boards=False
    )
    assert [b["serial"] for b in selected] == ["5C63002523", "5C63001367"]


def test_select_requires_a_selector():
    with pytest.raises(ValueError, match="--serial"):
        select_boards(BOARDS, serials=[], all_boards=False)


def test_select_rejects_unknown_serial():
    with pytest.raises(ValueError, match="no ESP32 board"):
        select_boards(BOARDS, serials=["nope"], all_boards=False)


def test_compile_once_then_upload_each_board_sequentially(tmp_path: Path):
    report, runner = flash(tmp_path / "sketch.ino", BOARDS)
    kinds = [argv[1] for argv in runner.calls]
    assert kinds == ["compile", "upload", "upload"]
    assert report.ok is True
    assert len(report.results) == 2


def test_upload_uses_by_id_port_not_tty_number(tmp_path: Path):
    _, runner = flash(tmp_path / "sketch.ino", BOARDS)
    uploads = [argv for argv in runner.calls if argv[1] == "upload"]
    ports = [argv[argv.index("--port") + 1] for argv in uploads]
    assert ports == [b["port"] for b in BOARDS]
    assert all("/dev/ttyACM" not in p for p in ports)


def test_binary_hash_is_recorded(tmp_path: Path):
    report, _ = flash(tmp_path / "sketch.ino", BOARDS)
    assert report.sha256 == hashlib.sha256(b"firmware-bytes").hexdigest()
    assert report.binary.endswith(".bin")


def test_failed_upload_is_recorded_but_other_board_still_attempted(tmp_path: Path):
    runner = RecordingRunner(fail_upload_for=BOARDS[0]["port"])
    report, _ = flash(tmp_path / "sketch.ino", BOARDS, runner=runner)
    assert report.ok is False
    assert [r.uploaded for r in report.results] == [False, True]
    assert len([argv for argv in runner.calls if argv[1] == "upload"]) == 2


def test_verification_failure_is_recorded(tmp_path: Path):
    opener, _ = make_opener(answer_for=BOARDS[1]["port"])
    report, _ = flash(tmp_path / "sketch.ino", BOARDS, opener=opener)
    assert report.ok is False
    assert [r.verified for r in report.results] == [True, False]


def test_board_flash_carries_identity(tmp_path: Path):
    report, _ = flash(tmp_path / "sketch.ino", BOARDS)
    assert all(isinstance(r, BoardFlash) for r in report.results)
    assert report.results[0].serial == "5C63001367"
    assert report.results[0].port == BOARDS[0]["port"]


def test_temp_dirs_are_removed_after_flash(tmp_path: Path, monkeypatch):
    created: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def tracking_mkdtemp(prefix: str | None = None) -> str:
        path = real_mkdtemp(prefix=prefix)
        created.append(Path(path))
        return path

    monkeypatch.setattr("tools.flash_firmware.tempfile.mkdtemp", tracking_mkdtemp)
    report, _ = flash(tmp_path / "sketch.ino", BOARDS)
    assert report.ok
    assert len(created) == 2
    assert all(not path.exists() for path in created)


def test_write_log_appends_json_lines(tmp_path: Path):
    log = tmp_path / "flash.jsonl"
    report, _ = flash(tmp_path / "sketch.ino", BOARDS)
    write_log(log, report)
    write_log(log, report)
    lines = log.read_text().splitlines()
    assert len(lines) == 2
    for line in lines:
        record = json.loads(line)
        assert record["binary_sha256"] == report.sha256
        assert len(record["boards"]) == 2
        assert set(record) >= {"timestamp", "sketch", "binary_sha256", "boards", "ok"}
        # The build directory is removed after flashing (L4); the log must
        # not point at a path that no longer exists.
        assert "binary" not in record
        assert record["sketch"] == "sketch.ino"


def test_verify_records_firmware_identity(tmp_path: Path):
    opener, handles = make_opener()
    report, _ = flash(tmp_path / "sketch.ino", BOARDS, opener=opener)
    assert report.ok is True
    assert all("touch-fw-3.4-pinch" in r.detail for r in report.results)
    assert len(handles) == 2


def test_verify_fails_on_unparseable_version(tmp_path: Path):
    def opener(port: str) -> FakeEsp32Serial:
        return ReadySerial(version_reply="ERR unknown command")

    report, _ = flash(tmp_path / "sketch.ino", BOARDS, opener=opener)
    assert report.ok is False
    assert [r.verified for r in report.results] == [False, False]
