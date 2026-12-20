"""Maa recognition engine adapter (stdio JSON lines, no `maa` import here).

Implements the Recognition module's internal Engine seam for the Maa process:
spawns lazily, speaks protocol v1 (hello + generic recognize), encodes the
frame JPEG, translates Targets to Maa params, filters text targets farm-side
(engine-uniform), and normalizes detections. LGPL stays in the separate
services/maa_service/.venv process.
"""

from __future__ import annotations

import base64
import json
import os
import re
import select
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

import cv2

from farm.vision.recognition import (
    AllOfTarget,
    AnyOfTarget,
    ColorTarget,
    Detection,
    FeatureTarget,
    FrameImage,
    RecognitionError,
    RecognitionHealth,
    RecognitionUnavailable,
    Target,
    TemplateTarget,
    TextTarget,
    UnsupportedTarget,
)

PROTOCOL_VERSION = 1
_CYRILLIC = re.compile(r"[\u0400-\u04ff]")


class Client(Protocol):
    def request(self, payload: Mapping[str, Any]) -> dict[str, Any]: ...

    def close(self) -> None: ...


class _StdioClient:
    """One lazily spawned stdio JSON-lines process, request-id matched."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        cwd: str | Path | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        self._command = tuple(str(part) for part in command)
        self._cwd = str(cwd) if cwd is not None else None
        self._timeout_s = timeout_s
        self._proc: subprocess.Popen[bytes] | None = None
        self._buffer = b""
        self._next_id = 0

    def _start(self) -> None:
        self._proc = subprocess.Popen(
            list(self._command),
            cwd=self._cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self._buffer = b""

    def _stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:  # noqa: BLE001 - best effort cleanup
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass

    def _read_line(self, timeout_s: float) -> bytes:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        deadline = time.monotonic() + timeout_s
        fd = proc.stdout.fileno()
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("service reply timeout")
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                raise TimeoutError("service reply timeout")
            chunk = os.read(fd, 65536)
            if not chunk:
                raise EOFError("service closed stdout")
            self._buffer += chunk
        line, self._buffer = self._buffer.split(b"\n", 1)
        return line

    def request(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if self._proc is None or self._proc.poll() is not None:
            self._start()
        proc = self._proc
        assert proc is not None and proc.stdin is not None
        self._next_id += 1
        ident = self._next_id
        message = dict(payload)
        message["id"] = ident
        try:
            proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            proc.stdin.flush()
            line = self._read_line(self._timeout_s)
        except (OSError, TimeoutError, EOFError, ValueError) as exc:
            self._stop()
            raise RecognitionUnavailable(f"maa process unavailable: {exc}") from exc
        try:
            reply = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise RecognitionUnavailable(f"maa process bad json: {exc}") from exc
        if not isinstance(reply, dict) or reply.get("id") != ident:
            raise RecognitionUnavailable("maa process reply id mismatch")
        return reply

    def close(self) -> None:
        self._stop()


class MaaProcessEngine:
    """Maa recognition behind the Recognition module's Engine seam."""

    name = "maa"

    def __init__(
        self,
        command: Sequence[str] = ("maa-service",),
        *,
        cwd: str | Path | None = None,
        timeout_s: float = 30.0,
        client: Client | None = None,
    ) -> None:
        self._client: Client = client or _StdioClient(
            command, cwd=cwd, timeout_s=timeout_s
        )
        self._capabilities: tuple[str, ...] | None = None

    @classmethod
    def from_repo_root(
        cls,
        root: str | Path,
        *,
        bundle_dir: str | Path | None = None,
        user_dir: str | Path | None = None,
        timeout_s: float = 30.0,
    ) -> "MaaProcessEngine":
        repo = Path(root)
        python = repo / "services/maa_service/.venv/bin/python"
        server = repo / "services/maa_service/server.py"
        bundle = Path(bundle_dir) if bundle_dir else repo / "var/maa/bundle_v6"
        user = Path(user_dir) if user_dir else repo / "var/maa/user"
        command = (
            str(python),
            str(server),
            "--bundle-dir",
            str(bundle),
            "--user-dir",
            str(user),
        )
        return cls(command=command, cwd=repo, timeout_s=timeout_s)

    def close(self) -> None:
        self._client.close()

    def _hello(self) -> tuple[str, ...]:
        if self._capabilities is not None:
            return self._capabilities
        reply = self._client.request({"op": "hello"})
        if not reply.get("ok"):
            raise RecognitionUnavailable(
                f"maa hello failed: {reply.get('error', 'unknown error')}"
            )
        protocol = reply.get("protocol")
        if protocol != PROTOCOL_VERSION:
            raise RecognitionUnavailable(
                f"maa protocol mismatch: got {protocol!r}, want {PROTOCOL_VERSION}"
            )
        caps = reply.get("capabilities")
        if not isinstance(caps, list):
            raise RecognitionUnavailable("maa hello missing capabilities")
        self._capabilities = tuple(str(c) for c in caps)
        return self._capabilities

    def health(self) -> RecognitionHealth:
        try:
            caps = self._hello()
            return RecognitionHealth(
                available=True,
                engine=self.name,
                detail=f"protocol={PROTOCOL_VERSION} capabilities={','.join(caps)}",
            )
        except Exception as exc:  # noqa: BLE001 - health reports, never raises
            return RecognitionHealth(available=False, engine=self.name, detail=str(exc))

    def resolve(self, target: Target, frame: FrameImage) -> list[Detection]:
        started = time.perf_counter()
        capabilities = self._hello()
        kind, params = _target_payload(target, frame)
        if kind not in capabilities:
            raise UnsupportedTarget(
                f"maa engine does not offer {kind!r} (capabilities: {capabilities})"
            )
        reply = self._client.request(
            {
                "op": "recognize",
                "kind": kind,
                "image_b64": _image_b64(frame),
                "params": params,
            }
        )
        if not reply.get("ok"):
            raise RecognitionError(str(reply.get("error", "maa recognition failed")))
        raw = reply.get("detections", [])
        if not isinstance(raw, list):
            raise RecognitionError("maa detections is not a list")
        parsed: list[tuple[tuple[float, float, float, float], float, str | None]] = []
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            box = item.get("box")
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            text = item.get("text")
            text_s = str(text) if text is not None else None
            if isinstance(target, TextTarget):
                if text_s is None or not _text_matches(text_s, target):
                    continue
            parsed.append(
                (
                    (float(box[0]), float(box[1]), float(box[2]), float(box[3])),
                    float(item.get("score", 0.0)),
                    text_s,
                )
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        label = _target_label(target)
        return [
            Detection(
                box=box,
                score=score,
                text=text,
                label=label,
                engine=self.name,
                latency_ms=elapsed_ms,
            )
            for box, score, text in parsed
        ]


def _image_b64(frame: FrameImage) -> str:
    if frame.view is not None and frame.view.jpeg:
        raw = frame.view.jpeg
    else:
        ok, buffer = cv2.imencode(".jpg", frame.bgr)
        if not ok:
            raise RecognitionError("frame encode failed")
        raw = buffer.tobytes()
    return base64.b64encode(raw).decode("ascii")


def _roi_for(
    region: tuple[float, float, float, float] | None, frame: FrameImage
) -> list[int] | None:
    if region is None:
        return None
    x0, y0, x1, y1 = region
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError(
            f"region must be normalized 0..1 with x0<x1, y0<y1: {region!r}"
        )
    height, width = frame.bgr.shape[:2]
    left = int(round(x0 * width))
    top = int(round(y0 * height))
    roi_w = max(1, int(round((x1 - x0) * width)))
    roi_h = max(1, int(round((y1 - y0) * height)))
    return [left, top, roi_w, roi_h]


def _with_roi(params: dict[str, Any], target: Any, frame: FrameImage) -> dict[str, Any]:
    region = getattr(target, "region", None)
    if region is not None:
        roi = _roi_for(region, frame)
        if roi is not None:
            params["roi"] = roi
    return params


def _pattern(query: str, mode: str) -> str:
    escaped = re.escape(query)
    if mode == "exact":
        return f"^{escaped}$"
    if mode == "regex":
        return query
    return f".*{escaped}.*"


def _ocr_model(target: TextTarget) -> str:
    if target.model:
        return target.model
    return "ru" if _CYRILLIC.search(target.query) else ""


def _inline(target: Target, frame: FrameImage) -> dict[str, Any]:
    if isinstance(target, TextTarget):
        params: dict[str, Any] = {
            "recognition": "OCR",
            "expected": [_pattern(target.query, target.mode)],
            "threshold": target.threshold,
        }
        model = _ocr_model(target)
        if model:
            params["model"] = model
        return _with_roi(params, target, frame)
    if isinstance(target, FeatureTarget):
        return _with_roi(
            {
                "recognition": "FeatureMatch",
                "template": [target.template],
                "detector": target.detector,
                "count": target.count,
                "ratio": target.ratio,
            },
            target,
            frame,
        )
    if isinstance(target, ColorTarget):
        return _with_roi(
            {
                "recognition": "ColorMatch",
                "lower": [list(row) for row in target.lower],
                "upper": [list(row) for row in target.upper],
                "method": target.method,
                "count": target.count,
                "connected": target.connected,
            },
            target,
            frame,
        )
    if isinstance(target, AllOfTarget):
        return {
            "recognition": "And",
            "all_of": [_inline(child, frame) for child in target.children],
            "box_index": target.box_index,
        }
    if isinstance(target, AnyOfTarget):
        return {
            "recognition": "Or",
            "any_of": [_inline(child, frame) for child in target.children],
        }
    if isinstance(target, TemplateTarget):
        return _with_roi(
            {
                "recognition": "TemplateMatch",
                "template": [target.name],
                "threshold": [target.threshold or 0.7],
            },
            target,
            frame,
        )
    raise UnsupportedTarget(f"unsupported target: {type(target).__name__}")


def _target_payload(target: Target, frame: FrameImage) -> tuple[str, dict[str, Any]]:
    if isinstance(target, TextTarget):
        params: dict[str, Any] = {"expected": [], "threshold": target.threshold}
        model = _ocr_model(target)
        if model:
            params["model"] = model
        return "ocr", _with_roi(params, target, frame)
    if isinstance(target, FeatureTarget):
        return "feature", _with_roi(
            {
                "template": [target.template],
                "detector": target.detector,
                "count": target.count,
                "ratio": target.ratio,
            },
            target,
            frame,
        )
    if isinstance(target, ColorTarget):
        return "color", _with_roi(
            {
                "lower": [list(row) for row in target.lower],
                "upper": [list(row) for row in target.upper],
                "method": target.method,
                "count": target.count,
                "connected": target.connected,
            },
            target,
            frame,
        )
    if isinstance(target, AllOfTarget):
        return "and", {
            "all_of": [_inline(child, frame) for child in target.children],
            "box_index": target.box_index,
        }
    if isinstance(target, AnyOfTarget):
        return "or", {"any_of": [_inline(child, frame) for child in target.children]}
    if isinstance(target, TemplateTarget):
        return "template", _with_roi(
            {
                "template": [target.name],
                "threshold": target.threshold or 0.7,
            },
            target,
            frame,
        )
    raise UnsupportedTarget(f"unsupported target: {type(target).__name__}")


def _text_matches(text: str, target: TextTarget) -> bool:
    if target.mode == "contains":
        return target.query.casefold() in text.casefold()
    if target.mode == "exact":
        return text.strip().casefold() == target.query.strip().casefold()
    if target.mode == "regex":
        return re.search(target.query, text, re.IGNORECASE) is not None
    raise ValueError(f"unknown text mode: {target.mode!r}")


def _target_label(target: Target) -> str:
    if isinstance(target, TextTarget):
        return target.query
    if isinstance(target, FeatureTarget):
        return target.template
    if isinstance(target, ColorTarget):
        return "color"
    if isinstance(target, TemplateTarget):
        return target.name
    return type(target).__name__
