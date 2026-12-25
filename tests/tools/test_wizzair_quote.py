"""Live Wizz Air quote tool: first-run dialogs, launch flow, receipts."""

from __future__ import annotations

import json

import cv2
import numpy as np

from farm.apps.session import ScreenSnapshot, ScreenTimeoutError
from farm.contracts.actions import Key, Swipe, Tap
from farm.travel.model import Coverage, LegQuery, QuoteBatch
from farm.vision.frames import FrameView
from farm.vision.recognition import Detection, FrameImage
from tests.travel.helpers import now, offer
from tools import wizzair_quote

_IMG = np.zeros((20, 20, 3), dtype=np.uint8)
_OK, _BUF = cv2.imencode(".jpg", _IMG)
assert _OK
_JPEG = _BUF.tobytes()


def _view() -> FrameView:
    return FrameView(
        jpeg=_JPEG,
        width=1920,
        height=1080,
        area=(713, 0, 1206, 1079),
        source="TEST",
        captured_ns=1,
    )


def _snap(texts: tuple[str, ...]) -> ScreenSnapshot:
    view = _view()
    dets = tuple(
        Detection(
            box=(900, 800, 80, 30),
            score=0.99,
            text=text,
            label=text,
            engine="fake",
        )
        for text in texts
    )
    return ScreenSnapshot(
        view=view, frame=FrameImage.from_view(view), detections=dets
    )


class FakeBackend:
    def __init__(self) -> None:
        self.actions: list[object] = []
        self.closed = False

    def handshake(self) -> None:
        pass

    def sync_resolution(self) -> None:
        pass

    def perform(self, action: object) -> None:
        self.actions.append(action)

    def close(self) -> None:
        self.closed = True


class FakeRecognition:
    def __init__(self, texts: tuple[str, ...] = ()) -> None:
        self.texts = texts
        self.closed = False

    def resolve(self, target: object, frame: object) -> list[Detection]:
        return [
            Detection(
                box=(900, 800, 80, 30),
                score=0.99,
                text=text,
                label=text,
                engine="fake",
            )
            for text in self.texts
        ]

    def close(self) -> None:
        self.closed = True


class FakeSource:
    def __init__(self) -> None:
        self.queries: list[LegQuery] = []

    def quotes(self, query: LegQuery) -> QuoteBatch:
        self.queries.append(query)
        item = offer(day=query.dates.start, source="wizzair", currency="EUR")
        return QuoteBatch(
            source="wizzair",
            query=query,
            offers=(item,),
            coverage=Coverage(
                requested_dates=(item.depart_date,),
                searched_dates=(item.depart_date,),
                notes=("fixture",),
            ),
            retrieved_at=now(),
        )


def _seat():
    from tools.seat_ctl import _load_seat

    return _load_seat("seats/rig.yaml", "seat2")


class DialogSession:
    """Fake session: first-run location + cookie dialogs -> search form."""

    display_w = 1080
    display_h = 2220

    def __init__(self) -> None:
        self.state = "home"
        self.actions: list[object] = []

    def park_home(self, **kwargs: object) -> None:
        self.actions.append("park_home")

    def swipe_display(self, *args: object, **kwargs: object) -> None:
        self.actions.append("swipe")

    def snapshot(self) -> ScreenSnapshot:
        if self.state == "location":
            return _snap(("Allow Wizz Air to access this device's", "Deny", "Deny & don't ask again"))
        if self.state == "cookie":
            return _snap(("Cookie Notice", "Deny", "Accept All"))
        if self.state == "form":
            return _snap(("Search flights", "Leaving from", "Going to"))
        return _snap(("Wizz Air",))

    def wait_for(self, anchor: object, **kwargs: object) -> ScreenSnapshot:
        return self.snapshot()

    def tap_text(self, query: str, **kwargs: object) -> None:
        self.actions.append(query)
        if query == "Wizz Air":
            self.state = "location"
        elif query == "Deny & don't ask again":
            self.state = "cookie"
        elif query == "Deny":
            self.state = "form"
        elif query == "Skip":
            self.state = "form"

    def tap_detection(
        self, detection: Detection, snapshot: object = None, **kwargs: object
    ) -> None:
        text = detection.text or ""
        self.actions.append(text)
        if "ask again" in text.casefold():
            self.state = "cookie"
        elif text.strip().casefold() == "deny":
            self.state = "form"


def test_prepare_wizzair_dismisses_location_and_cookie_dialogs():
    session = DialogSession()
    wizzair_quote._prepare_wizzair(session)  # type: ignore[arg-type]
    assert session.state == "form"
    assert "Wizz Air" in session.actions
    assert "Deny & don't ask again" in session.actions
    assert "Deny" in session.actions
    assert "park_home" in session.actions


def _snap_at(items: tuple[tuple[str, float], ...]) -> ScreenSnapshot:
    view = _view()
    dets = tuple(
        Detection(
            box=(900, y, 80, 30),
            score=0.99,
            text=text,
            label=text,
            engine="fake",
        )
        for text, y in items
    )
    return ScreenSnapshot(
        view=view, frame=FrameImage.from_view(view), detections=dets
    )


class RecoverySession:
    display_w = 1080
    display_h = 2220

    def __init__(self) -> None:
        self.state = "results"
        self.actions: list[object] = []

    def park_home(self, **kwargs: object) -> None:
        self.actions.append("park_home")

    def swipe_display(self, *args: object, **kwargs: object) -> None:
        self.actions.append("swipe")

    def snapshot(self) -> ScreenSnapshot:
        if self.state == "results":
            return _snap(("Select flight outbound", "←"))
        if self.state == "route_picker":
            return _snap_at(
                (("×", 50), ("Leaving from", 50), ("Search", 144), ("BACK", 952))
            )
        if self.state == "date_picker":
            return _snap_at(
                (("Select dates", 50), ("OUTBOUND", 129), ("December 2026", 516))
            )
        if self.state == "form":
            return _snap(("Search flights", "Leaving from", "Going to"))
        return _snap(("Wizz Air",))

    def wait_for(self, anchor: object, **kwargs: object) -> ScreenSnapshot:
        text = getattr(anchor, "query", str(anchor))
        if text == "Search flights" and self.state != "form":
            raise ScreenTimeoutError("not visible")
        return self.snapshot()

    def tap_text(self, query: str, **kwargs: object) -> None:
        self.actions.append(query)
        if query == "Wizz Air":
            self.state = "results"
        elif query == "←":
            self.state = "form"

    def tap_detection(
        self, detection: Detection, snapshot: object = None, **kwargs: object
    ) -> None:
        self.actions.append(f"tap:{detection.text}")
        self.state = "form"

    def tap_display(
        self, dx: float, dy: float, *, settle_s: float = 0.3, guard: bool = True
    ) -> None:
        del dx, dy, settle_s, guard
        self.actions.append("tap_close")
        self.state = "form"

    def press_key(self, code: object, **kwargs: object) -> None:
        self.actions.append("key")
        self.state = "form"


def test_prepare_wizzair_recovers_from_results_screen():
    session = RecoverySession()
    wizzair_quote._prepare_wizzair(session)  # type: ignore[arg-type]
    assert session.state == "form"
    assert "←" in session.actions


def test_recover_wizzair_closes_route_picker_overlay():
    session = RecoverySession()
    session.state = "route_picker"
    wizzair_quote._recover_wizzair(session)  # type: ignore[arg-type]
    assert session.state == "form"
    assert "tap:×" in session.actions


def test_recover_wizzair_closes_date_picker_overlay_with_back_fallback():
    session = RecoverySession()
    session.state = "date_picker"
    wizzair_quote._recover_wizzair(session)  # type: ignore[arg-type]
    assert session.state == "form"
    assert "key" in session.actions


def test_wizzair_quote_tool_runs_already_open_and_parks_home(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    log = tmp_path / "quote.jsonl"

    code = wizzair_quote.main(
        [
            "--seat", "seat2",
            "--origin", "TLL",
            "--destination", "WAW",
            "--date", "2027-01-15",
            "--direct",
            "--already-open",
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 0
    assert source.queries[0].direct_only is True
    assert [type(a) for a in backend.actions] == [Key, Key]
    assert [a.code.value for a in backend.actions] == ["HOME", "HOME"]
    assert backend.closed is True
    assert recognition.closed is True
    summary = json.loads(log.read_text().splitlines()[0])
    assert summary["tool"] == "wizzair_quote"
    assert summary["ok"] is True
    assert '"ok": true' in capsys.readouterr().out


def test_wizzair_quote_tool_launch_taps_wizzair_and_parks(tmp_path):
    backend = FakeBackend()
    recognition = FakeRecognition(
        ("Wizz Air", "Search flights", "Leaving from", "Going to")
    )
    source = FakeSource()
    log = tmp_path / "quote.jsonl"

    code = wizzair_quote.main(
        [
            "--seat", "seat2",
            "--origin", "TLL",
            "--destination", "WAW",
            "--date", "2027-01-15",
            "--log", str(log),
            "--session-log", str(tmp_path / "session.jsonl"),
        ],
        fetch=lambda url, seat: _view(),
        open_backend=lambda seat: backend,
        recognition_factory=lambda: recognition,
        source_factory=lambda session: source,
        load_seat=lambda path, sid: _seat(),
        sleep=lambda s: None,
    )
    assert code == 0
    kinds = [type(a) for a in backend.actions]
    assert kinds == [Key, Key, Swipe, Tap, Key, Key]
    assert isinstance(backend.actions[2], Swipe)
    assert isinstance(backend.actions[3], Tap)
    assert [a.code.value for a in backend.actions if isinstance(a, Key)] == [
        "HOME",
        "HOME",
        "HOME",
        "HOME",
    ]
