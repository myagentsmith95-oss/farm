"""SeatStream: on-demand frame pump with subscriber fan-out."""
import queue
import time

import cv2
import numpy as np
import pytest

from farm.console.stream import SeatStream
from farm.contracts.errors import StaleFrame
from farm.contracts.frame import Frame, FrameSource


def jpeg_frame(value: int, ns: int) -> Frame:
    img = np.full((64, 64, 3), value, dtype=np.uint8)
    data = cv2.imencode(".jpg", img)[1].tobytes()
    return Frame(width=64, height=64, captured_ns=ns, source=FrameSource.UVC, data=data)


def scripted(frames: list[Frame]):
    it = iter(frames)

    def _refresh() -> Frame:
        return next(it)

    return _refresh


def cycling(value: int):
    ns = 0

    def _refresh() -> Frame:
        nonlocal ns
        ns += 1
        return jpeg_frame(value, ns)

    return _refresh


def drain(q: queue.Queue, timeout: float = 2.0) -> Frame:
    return q.get(timeout=timeout)


def test_no_subscribers_means_no_refresh_calls():
    calls = []

    def _refresh() -> Frame:
        calls.append(1)
        return jpeg_frame(1, 1)

    stream = SeatStream("s1", _refresh)
    time.sleep(0.05)
    assert calls == []
    stream.close()


def test_first_subscribe_starts_pump_and_fans_out():
    stream = SeatStream("s1", cycling(9), fps=50.0)
    a = stream.subscribe()
    b = stream.subscribe()
    try:
        assert stream.subscriber_count == 2
        assert drain(a).data == drain(b).data
        assert stream.latest is not None
        assert stream.frames_sent >= 1
    finally:
        stream.unsubscribe(a)
        stream.unsubscribe(b)
        stream.close()


def test_last_unsubscribe_stops_pump():
    count = 0

    def _refresh() -> Frame:
        nonlocal count
        count += 1
        return jpeg_frame(1, count)

    stream = SeatStream("s1", _refresh, fps=50.0)
    q = stream.subscribe()
    drain(q)
    before = count
    stream.unsubscribe(q)
    time.sleep(0.1)
    assert count == before
    stream.close()


def test_fps_cap_is_honored():
    stream = SeatStream("s1", cycling(7), fps=5.0)
    q = stream.subscribe()
    try:
        start = time.monotonic()
        for _ in range(3):
            drain(q)
        elapsed = time.monotonic() - start
        assert elapsed >= 0.3
    finally:
        stream.unsubscribe(q)
        stream.close()


def test_refresh_errors_do_not_kill_pump():
    bad = {"fail": True}

    def _refresh() -> Frame:
        if bad["fail"]:
            raise StaleFrame("no signal")
        return jpeg_frame(3, 99)

    stream = SeatStream("s1", _refresh, fps=50.0)
    q = stream.subscribe()
    try:
        time.sleep(0.1)
        assert stream.last_error is not None
        bad["fail"] = False
        frame = drain(q)
        assert frame.captured_ns == 99
        assert stream.last_error is None
    finally:
        stream.unsubscribe(q)
        stream.close()


def test_slow_subscriber_does_not_block_pump():
    stream = SeatStream("s1", cycling(5), fps=50.0, queue_size=2)
    q = stream.subscribe()
    try:
        time.sleep(0.15)
        assert stream.frames_sent > 2
        assert stream.dropped > 0
        assert isinstance(drain(q), Frame)
    finally:
        stream.unsubscribe(q)
        stream.close()


def test_invalid_budgets_rejected():
    with pytest.raises(ValueError):
        SeatStream("s1", cycling(1), fps=0)
    with pytest.raises(ValueError):
        SeatStream("s1", cycling(1), fps=-1.0)


def test_close_is_idempotent():
    stream = SeatStream("s1", cycling(1))
    stream.close()
    stream.close()
