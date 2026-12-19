"""Collector tests: fake sysfs/proc/journal, assert parsed facts."""

import hashlib
from pathlib import Path

from farm.diag import collectors
from farm.diag.verdicts import diagnose


def _pci(sysroot: Path, addr: str, cls: str, driver: str | None) -> None:
    dev = sysroot / "bus/pci/devices" / addr
    dev.mkdir(parents=True)
    (dev / "class").write_text(cls + "\n")
    if driver is not None:
        (dev / "driver").symlink_to(f"../../../../bus/pci/drivers/{driver}")


def _usb_power(sysroot: Path, port: str, mode: str) -> None:
    power = sysroot / "bus/usb/devices" / port / "power"
    power.mkdir(parents=True)
    (power / "control").write_text(mode + "\n")


def test_pci_controllers_lists_usb_hosts_only() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _pci(root, "0000:00:1d.0", "0x0c0320", "ehci_hcd")
        _pci(root, "0000:0a:00.0", "0x0c0330", "xhci_hcd")
        _pci(root, "0000:00:1f.2", "0x010601", "ahci")
        found = {
            c.pci: (c.driver, c.alive) for c in collectors.pci_usb_controllers(root)
        }
        assert found == {
            "0000:00:1d.0": ("ehci_hcd", True),
            "0000:0a:00.0": ("xhci_hcd", True),
        }


def test_power_states_reads_control_files() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _usb_power(root, "1-1.2", "on")
        _usb_power(root, "4-1.3.1.2", "auto")
        assert collectors.usb_power_states(root) == {"1-1.2": "on", "4-1.3.1.2": "auto"}


def test_power_delays_read_delay_files() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _usb_power(root, "1-1.2", "auto")
        _usb_power(root, "2-2", "auto")
        (root / "bus/usb/devices/1-1.2/power/autosuspend_delay_ms").write_text(
            "-1000\n"
        )
        (root / "bus/usb/devices/2-2/power/autosuspend_delay_ms").write_text("2000\n")
        assert collectors.usb_power_delays(root) == {"1-1.2": -1000, "2-2": 2000}


def test_usbcore_autosuspend_reads_module_param() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        param = root / "module/usbcore/parameters"
        param.mkdir(parents=True)
        (param / "autosuspend").write_text("-1\n")
        assert collectors.usbcore_autosuspend(root) == -1


def test_usbcore_autosuspend_missing_returns_none() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        assert collectors.usbcore_autosuspend(tmp) is None


class FakeRunner:
    def __init__(self, out: bytes, code: int = 0) -> None:
        self.out = out
        self.code = code
        self.argv: list[str] | None = None

    def run(self, argv: list[str], timeout_s: float) -> tuple[int, bytes, bytes]:
        self.argv = argv
        return self.code, self.out, b""


def test_kernel_lines_filters_usb_noise() -> None:
    runner = FakeRunner(
        b"Dec 14 20:25:01 host kernel: xhci_hcd 0000:0a:00.0: HC died; cleaning up\n"
        b"Dec 14 20:25:01 host kernel: usb 2-2: USB disconnect, device number 6\n"
        b"Dec 14 20:25:02 host systemd[1]: Started Daily apt download activities.\n"
    )
    lines = collectors.kernel_usb_lines(runner)
    assert len(lines) == 2
    assert all("usb" in line.lower() or "xhci" in line.lower() for line in lines)


def test_kernel_lines_runner_failure_returns_empty() -> None:
    assert collectors.kernel_usb_lines(FakeRunner(b"", code=1)) == []


def test_video_holders_names_pid_and_comm() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fd_dir = root / "3580" / "fd"
        fd_dir.mkdir(parents=True)
        (root / "3580" / "comm").write_text("python\n")
        (fd_dir / "9").symlink_to("/dev/video4")
        (fd_dir / "3").symlink_to("socket:[123]")
        holders = collectors.video_holders(str(root), ["/dev/video4", "/dev/video0"])
        assert holders == {"/dev/video4": "pid 3580 (python)"}


def test_video_holders_skips_excluded_pid() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for pid, comm in ((15044, "python"), (3580, "python")):
            fd_dir = root / str(pid) / "fd"
            fd_dir.mkdir(parents=True)
            (root / str(pid) / "comm").write_text(comm + "\n")
            (fd_dir / "9").symlink_to("/dev/video2")
        holders = collectors.video_holders(
            str(root), ["/dev/video2"], exclude_pid=15044
        )
        assert holders == {"/dev/video2": "pid 3580 (python)"}


def _fake_read_factory(pages: dict[str, list]) -> object:
    from farm.contracts.frame import Frame, FrameSource

    class Reader:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def __call__(self, seat: str):
            self.calls.append(seat)
            page = pages[seat].pop(0)
            if isinstance(page, Exception):
                raise page
            data, ns = page
            return Frame(
                width=2,
                height=2,
                captured_ns=ns,
                source=FrameSource.UVC,
                data=data,
            )

    return Reader()


def test_sample_frames_hashes_times_and_signals() -> None:
    from farm.contracts.errors import StaleFrame

    reader = _fake_read_factory(
        {
            "seat1": [(b"a", 10), (b"b", 20), (b"c", 30)],
            "seat2": [
                StaleFrame("no HDMI signal"),
                StaleFrame("no HDMI signal"),
                StaleFrame("no HDMI signal"),
            ],
        }
    )
    hashes, signals, times = collectors.sample_frames(
        reader, ["seat1", "seat2"], n=3, interval_s=0
    )
    assert signals == {"seat1": True, "seat2": False}
    assert hashes["seat1"] == [
        hashlib.sha256(x).hexdigest() for x in (b"a", b"b", b"c")
    ]
    assert hashes["seat2"] == []
    assert times["seat1"] == [10, 20, 30]
    assert times["seat2"] == []


def test_collected_pieces_feed_diagnose() -> None:
    from farm.diag.verdicts import RigState

    state = RigState(
        controllers=[{"pci": "0000:00:1d.0", "driver": "ehci_hcd", "alive": True}],
        kernel_lines=[],
        cards=[],
        seat_pins={},
        holders={},
        signals={},
        frame_hashes={},
        power_controls={},
    )
    assert diagnose(state).verdict == "ALL_OK"
