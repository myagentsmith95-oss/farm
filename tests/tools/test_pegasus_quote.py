"""Live Pegasus quote tool: drawer label, known-screen recovery, receipts."""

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
from tools import pegasus_quote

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
        item = offer(day=query.dates.start, source="pegasus", currency="TRY")
        return QuoteBatch(
            source="pegasus",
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


class RecoverySession:
    """Fake AppSession state: results screen -> tap back arrow -> search form."""

    display_w = 1080
    display_h = 2220

    def __init__(self) -> None:
        self.state = "results"
        self.actions: list[object] = []
        self.waits: list[object] = []

    def park_home(self, **kwargs: object) -> None:
        self.actions.append("park_home")

    def swipe_display(self, *args: object, **kwargs: object) -> None:
        self.actions.append("swipe")

    def wait_for(self, anchor: object, **kwargs: object) -> ScreenSnapshot:
        self.waits.append(anchor)
        text = getattr(anchor, "query", str(anchor))
        if "SEARCH CHEAP" in text and self.state != "form":
            raise ScreenTimeoutError("not visible")
        return self.snapshot()

    def snapshot(self) -> ScreenSnapshot:
        if self.state == "form":
            return _snap(("SEARCH CHEAP FLIGHTS",))
        return _snap(("Departure Flights", "←"))

    def tap_text(self, query: str, **kwargs: object) -> None:
        self.actions.append(query)
        if query == "Pegasus":
            self.state = "results"
        elif query == "←":
            self.state = "form"


def test_prepare_pegasus_launches_label_and_recovers_from_results():
    session = RecoverySession()
    pegasus_quote._prepare_pegasus(session)  # type: ignore[arg-type]
    assert session.state == "form"
    assert "Pegasus" in session.actions
    assert "←" in session.actions
    assert "park_home" in session.actions


class SlowLaunchSession(RecoverySession):
    """App shows an unlabeled splash for four OCR snapshots, then the form."""

    def __init__(self) -> None:
        super().__init__()
        self.loading_snapshots = 0

    def tap_text(self, query: str, **kwargs: object) -> None:
        super().tap_text(query, **kwargs)
        if query == "Pegasus":
            self.state = "loading"

    def snapshot(self) -> ScreenSnapshot:
        if self.state == "loading":
            self.loading_snapshots += 1
            if self.loading_snapshots < 4:
                return _snap(("PEGASUS",))
            self.state = "form"
        return super().snapshot()


def test_prepare_pegasus_tolerates_slow_splash_before_form():
    session = SlowLaunchSession()
    pegasus_quote._prepare_pegasus(session)  # type: ignore[arg-type]
    assert session.state == "form"
    assert session.loading_snapshots == 4


class PermissionDialogSession(RecoverySession):
    """Android location permission dialog appears instead of the search form."""

    def __init__(self) -> None:
        super().__init__()
        self.state = "permission"

    def snapshot(self) -> ScreenSnapshot:
        if self.state == "permission":
            return _snap(
                (
                    "PEGASUS",
                    "Allow Pegasus to access this device's location?",
                    "Allow only while using the app",
                    "Deny & don't ask again",
                    "Deny",
                )
            )
        return super().snapshot()

    def tap_text(self, query: str, **kwargs: object) -> None:
        self.actions.append(query)
        if query == "Deny & don't ask again":
            self.state = "form"
        elif query == "Pegasus":
            self.state = "permission"
        elif query == "←":
            self.state = "form"


def test_prepare_pegasus_denies_location_permission_dialog():
    session = PermissionDialogSession()
    pegasus_quote._prepare_pegasus(session)  # type: ignore[arg-type]
    assert session.state == "form"
    assert "Deny & don't ask again" in session.actions


def test_pegasus_quote_tool_runs_already_open_and_parks_home(tmp_path, capsys):
    backend = FakeBackend()
    recognition = FakeRecognition()
    source = FakeSource()
    log = tmp_path / "quote.jsonl"

    code = pegasus_quote.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--date", "2027-02-15",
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
    assert summary["tool"] == "pegasus_quote"
    assert summary["ok"] is True
    assert summary["offers"][0]["currency"] == "TRY"
    assert '"ok": true' in capsys.readouterr().out


def test_pegasus_quote_tool_launch_taps_pegasus_and_parks(tmp_path):
    backend = FakeBackend()
    recognition = FakeRecognition(("Pegasus", "SEARCH CHEAP FLIGHTS"))
    source = FakeSource()
    log = tmp_path / "quote.jsonl"

    code = pegasus_quote.main(
        [
            "--seat", "seat2",
            "--origin", "MOW",
            "--destination", "AYT",
            "--date", "2027-02-15",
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
    # No login/book/pay commands are ever emitted by the tool.
    assert not any(isinstance(a, Tap) and a.y > 0.9 for a in backend.actions)
