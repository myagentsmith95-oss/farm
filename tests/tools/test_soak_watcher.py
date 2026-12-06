"""Soak watcher: HTTP-only soak gate, no device opens.

Seat-1 keeps the unbroken soak while seat-2 goes dev (C114). The watcher
polls /api/seats and the raw last_error text only — it never opens V4L2
cards or serial ports, so it is soak-safe by construction.
"""
import json


def _seat(seat_id="seat1", status="LIVE", frames_sent=100, last_error=None):
    return {
        "id": seat_id,
        "status": status,
        "subscribers": 1,
        "frames_sent": frames_sent,
        "last_error": last_error,
    }


def test_healthy_seat_is_ok_and_clears_dark():
    from tools.soak_watcher import SoakWatcher

    watcher = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 1000.0)
    watcher.poll([_seat(last_error="StaleFrame: no HDMI signal")], now=1000.0)
    verdict = watcher.poll([_seat(frames_sent=101)], now=1010.0)
    assert verdict["seat1"].startswith("OK")
    assert watcher.dark_since("seat1") is None


def test_black_stretch_never_trips():
    from tools.soak_watcher import SoakWatcher

    watcher = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 0.0)
    verdict = {}
    for now in (0.0, 60.0, 600.0, 3600.0):
        verdict = watcher.poll(
            [_seat(last_error="StaleFrame: no active area")], now=now
        )
    assert verdict["seat1"] == "BLACK"
    assert not watcher.failed("seat1")


def test_no_signal_short_stretch_is_pending_not_fail():
    from tools.soak_watcher import SoakWatcher

    watcher = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 0.0)
    verdict = watcher.poll(
        [_seat(last_error="StaleFrame: no HDMI signal")], now=0.0
    )
    assert verdict["seat1"] == "NO_SIGNAL_PENDING"
    verdict = watcher.poll(
        [_seat(last_error="StaleFrame: no HDMI signal")], now=119.0
    )
    assert verdict["seat1"] == "NO_SIGNAL_PENDING"
    assert not watcher.failed("seat1")


def test_no_signal_sustained_trips_and_restarts_window():
    from tools.soak_watcher import SoakWatcher

    watcher = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 0.0)
    watcher.poll([_seat(last_error="StaleFrame: no HDMI signal")], now=0.0)
    verdict = watcher.poll(
        [_seat(last_error="StaleFrame: no HDMI signal")], now=120.0
    )
    assert verdict["seat1"] == "FAIL:NO_SIGNAL"
    assert watcher.failed("seat1")
    assert watcher.window_start("seat1") == 120.0


def test_other_capture_error_sustained_trips():
    from tools.soak_watcher import SoakWatcher

    watcher = SoakWatcher(["seat1"], fail_after_s=60.0, clock=lambda: 0.0)
    watcher.poll([_seat(last_error="CaptureError: boom")], now=0.0)
    verdict = watcher.poll([_seat(last_error="CaptureError: boom")], now=60.0)
    assert verdict["seat1"] == "FAIL:ERROR"
    assert watcher.failed("seat1")


def test_stalled_frames_trip_even_when_status_looks_live():
    from tools.soak_watcher import SoakWatcher

    watcher = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 0.0)
    watcher.poll([_seat(status="LIVE", frames_sent=500)], now=0.0)
    verdict = watcher.poll([_seat(status="LIVE", frames_sent=500)], now=120.0)
    assert verdict["seat1"] == "FAIL:STALL"
    assert watcher.failed("seat1")


def test_progressing_frames_do_not_trip():
    from tools.soak_watcher import SoakWatcher

    watcher = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 0.0)
    watcher.poll([_seat(status="LIVE", frames_sent=500)], now=0.0)
    verdict = watcher.poll([_seat(status="LIVE", frames_sent=9999)], now=600.0)
    assert verdict["seat1"] == "OK"
    assert not watcher.failed("seat1")


def test_classify_reason_distinguishes_hdmi_from_black():
    from tools.soak_watcher import classify_reason

    assert classify_reason(None) == "OK"
    assert classify_reason("StaleFrame: no HDMI signal") == "NO_SIGNAL"
    assert classify_reason("StaleFrame: no active area") == "BLACK"
    assert classify_reason("CaptureError: boom") == "ERROR"


def test_state_roundtrip_preserves_window(tmp_path):
    from tools.soak_watcher import SoakWatcher

    state_file = tmp_path / "soak.json"
    watcher = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 0.0)
    watcher.poll([_seat(frames_sent=10)], now=42.0)
    watcher.save(state_file)
    data = json.loads(state_file.read_text())
    assert data["seats"]["seat1"]["window_start"] == 42.0
    restored = SoakWatcher(["seat1"], fail_after_s=120.0, clock=lambda: 0.0)
    restored.load(state_file)
    assert restored.window_start("seat1") == 42.0
