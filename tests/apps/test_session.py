"""Generic AppSession: snapshots, anchors, guards, normalized actions, receipts."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import cv2
import numpy as np
import pytest

from farm.apps.session import (
    AppSession,
    AppSessionError,
    ForbiddenScreenError,
    ScreenSnapshot,
    ScreenTimeoutError,
)
from farm.contracts.actions import Tap
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection, TextTarget

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()


def _view(area=(0, 0, 1919, 1079), captured_ns=1):
    return FrameView(
        jpeg=_JPEG,
        width=1920,
        height=1080,
        area=area,
        source="TEST",
        captured_ns=captured_ns,
    )


def _det(text="Continue", *, x=940, y=520, w=40, h=40, score=0.99):
    return Detection(box=(x, y, w, h), score=score, text=text, label=text, engine="fake")


class FakeRecognition:
    def __init__(self, screens):
        self.screens = list(screens)
        self.calls = []
        self.index = 0

    def resolve(self, target, frame):
        self.calls.append((target, frame))
        if not self.screens:
            return []
        idx = min(self.index, len(self.screens) - 1)
        self.index += 1
        return list(self.screens[idx])


class FakePerformer:
    def __init__(self):
        self.actions = []

    def __call__(self, action):
        self.actions.append(action)


def _session(screens, *, forbidden=(), receipt_path=None, ocr_model="ru", perform=None, closer=None):
    recognition = FakeRecognition(screens)
    performer = perform or FakePerformer()
    sleeps = []
    def clock():
        return datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    session = AppSession(
        fetch_frame=_view,
        recognition=recognition,
        perform=performer,
        ocr_model=ocr_model,
        forbidden_screens=forbidden,
        receipt_path=receipt_path,
        sleep=sleeps.append,
        clock=clock,
        closer=closer,
    )
    return session, recognition, performer, sleeps


def test_snapshot_runs_full_ocr_with_session_model():
    session, recognition, _, _ = _session([[_det("Откуда"), _det("Москва")]])
    snap = session.snapshot()
    assert isinstance(snap, ScreenSnapshot)
    assert snap.texts == ("Откуда", "Москва")
    target, frame = recognition.calls[0]
    assert isinstance(target, TextTarget)
    assert target.query == "."
    assert target.mode == "regex"
    assert target.model == "ru"
    assert frame.view.width == 1920
    assert snap.matching_text("откуда").text == "Откуда"


def test_wait_for_polls_until_anchor_appears():
    session, _, _, sleeps = _session([[], [_det("Продолжить")]])
    snap = session.wait_for("Продолжить", timeout_s=1.0, poll_s=0.25)
    assert snap.matching_text("Продолжить") is not None
    assert sleeps == [0.25]


def test_text_target_threshold_filters_low_score_detection():
    session, _, _, _ = _session([[_det("Продолжить", score=0.2)]])
    with pytest.raises(ScreenTimeoutError):
        session.wait_for(TextTarget("Продолжить", threshold=0.8), timeout_s=0)
    session2, _, _, _ = _session([[_det("Продолжить", score=0.9)]])
    snap = session2.wait_for(TextTarget("Продолжить", threshold=0.8), timeout_s=0)
    assert snap.texts == ("Продолжить",)


def test_wait_for_times_out_and_records_event(tmp_path):
    receipt = tmp_path / "session.jsonl"
    session, _, _, sleeps = _session([[]], receipt_path=receipt)
    with pytest.raises(ScreenTimeoutError, match="not visible"):
        session.wait_for("Нет", timeout_s=0.2, poll_s=0.1)
    assert sleeps == [0.1, 0.1]
    row = json.loads(receipt.read_text().splitlines()[0])
    assert row["event"] == "timeout"
    assert row["anchor"] == "Нет"
    assert row["attempts"] == 3


def test_forbidden_screen_blocks_wait_and_actions(tmp_path):
    receipt = tmp_path / "session.jsonl"
    session, _, performer, _ = _session(
        [[_det("Оформить билеты"), _det("Continue")]],
        forbidden=("Оформить билеты",),
        receipt_path=receipt,
    )
    with pytest.raises(ForbiddenScreenError, match="Оформить билеты"):
        session.tap_text("Continue")
    assert performer.actions == []
    assert json.loads(receipt.read_text().splitlines()[0])["event"] == "forbidden"

    session2, _, performer2, _ = _session(
        [[_det("Оформить билеты")]], forbidden=("Оформить билеты",)
    )
    with pytest.raises(ForbiddenScreenError):
        session2.tap_display(540, 1110)
    assert performer2.actions == []


def test_tap_text_maps_box_to_normalized_tap_and_records(tmp_path):
    receipt = tmp_path / "session.jsonl"
    session, _, performer, sleeps = _session(
        [[_det("Continue", x=940, y=520, w=40, h=40)]], receipt_path=receipt
    )
    hit = session.tap_text("Continue", exact=True, settle_s=0.2)
    assert hit.text == "Continue"
    assert len(performer.actions) == 1
    action = performer.actions[0]
    assert isinstance(action, Tap)
    assert action.x == pytest.approx(0.5)
    assert action.y == pytest.approx(0.5)
    assert sleeps == [0.2]
    row = json.loads(receipt.read_text().splitlines()[0])
    assert row["event"] == "tap_text"
    assert row["target"] == "Continue"
    assert row["text"] == "Continue"


def test_tap_detection_uses_snapshot_and_settle():
    session, _, performer, sleeps = _session([[_det("11")]])
    snap = session.snapshot()
    det = snap.detections[0]
    session.tap_detection(det, snap, settle_s=0.0)
    assert len(performer.actions) == 1
    action = performer.actions[0]
    assert isinstance(action, Tap)
    assert action.x == pytest.approx(0.5)
    assert action.y == pytest.approx(0.5)
    assert sleeps == []


def test_swipe_key_and_type_text_actions_and_sensitive_text_not_logged(tmp_path):
    receipt = tmp_path / "session.jsonl"
    session, _, performer, sleeps = _session(
        [[_det("Continue")]], receipt_path=receipt
    )
    session.swipe_display(0, 0, 1080, 2220, duration_ms=450, settle_s=0)
    session.press_key("HOME", count=2, settle_s=0)
    session.type_text("secret-value", settle_s=0)
    kinds = [type(a).__name__ for a in performer.actions]
    assert kinds == ["Swipe", "Key", "Text"]
    swipe, key, typed = performer.actions
    assert (swipe.x1, swipe.y1, swipe.x2, swipe.y2) == (0, 0, 1, 1)
    assert swipe.duration_ms == 450
    assert (key.code.value, key.count) == ("HOME", 2)
    assert typed.value == "secret-value"
    text = receipt.read_text()
    assert "secret-value" not in text
    assert '"chars": 12' in text


def test_park_home_bypasses_guard_and_close_is_idempotent():
    closed = []
    session, _, performer, _ = _session(
        [[_det("Оформить билеты")]],
        forbidden=("Оформить билеты",),
        closer=lambda: closed.append(True),
    )
    session.park_home(settle_s=0)
    assert [type(a).__name__ for a in performer.actions] == ["Key", "Key"]
    assert [a.code.value for a in performer.actions] == ["HOME", "HOME"]
    session.close()
    session.close()
    assert closed == [True]
    with pytest.raises(AppSessionError, match="input performer"):
        session2, _, _, _ = _session([[_det("Continue")]], perform=None)
        session2._perform = None  # type: ignore[assignment]
        session2.tap_display(540, 1110, guard=False)
