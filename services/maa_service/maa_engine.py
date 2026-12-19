"""Real Maa recognition engine (LGPL lives behind this module only).

Nothing in `farm/` may import this module (import-linter `maa-boundary`
contract): the farm talks to the process over stdio and never loads the native
library. Recognition only — no controller, no ADB, no actions. Frames are the
farm's own HDMI JPEG bytes; the tasker is bound to the resource alone and runs
in CPU mode (the GPU path hangs on this host).
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np

_KINDS = (
    "template",
    "ocr",
    "feature",
    "color",
    "and",
    "or",
    "classify",
    "detect",
)


class MaaEngine:
    """Resource-only CPU recognition over caller-supplied JPEG bytes."""

    name = "maa"
    capabilities = _KINDS

    def __init__(
        self,
        library_dir: str | None,
        bundle_dir: str,
        user_dir: str,
    ) -> None:
        import maa as maa_pkg
        from maa import Library, toolkit
        from maa import resource as resource_mod
        from maa import tasker as tasker_mod

        bin_dir = (
            Path(library_dir) if library_dir else Path(maa_pkg.__file__).parent / "bin"
        )
        Library.open(bin_dir.resolve())
        toolkit.Toolkit.init_option(str(Path(user_dir).resolve()))
        resource = resource_mod.Resource()
        resource.use_cpu()
        resource.post_bundle(str(Path(bundle_dir).resolve())).wait()
        if not resource.loaded:
            raise RuntimeError(f"resource bundle failed to load: {bundle_dir}")
        self._resource = resource
        self._tasker = tasker_mod.Tasker()
        if not Library.framework().MaaTaskerBindResource(
            self._tasker._handle, resource._handle
        ):
            raise RuntimeError("failed to bind resource to tasker")
        if not self._tasker.inited:
            raise RuntimeError("Maa tasker did not initialise (resource-only mode)")

    def recognize(
        self, kind: str, image_b64: str, params: Mapping[str, Any]
    ) -> Sequence[Mapping[str, Any]]:
        """JPEG + kind + params in, normalized detections out."""
        if kind not in _KINDS:
            raise ValueError(f"unsupported kind: {kind!r}")
        frame = self._decode(image_b64)
        reco_type, reco_param = self._build_request(kind, params)
        job = self._tasker.post_recognition(reco_type, reco_param, frame)
        job.wait()
        if not getattr(job, "succeeded", False):
            raise RuntimeError(f"Maa recognition failed ({kind})")
        return _detections_from_detail(job.get())

    @staticmethod
    def _decode(image_b64: str) -> np.ndarray:
        raw = base64.b64decode(image_b64)
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError("frame decode failed")
        return frame

    @staticmethod
    def _roi(params: Mapping[str, Any]) -> Any:
        roi = params.get("roi", (0, 0, 0, 0))
        if isinstance(roi, list):
            return tuple(int(v) for v in roi)
        return roi

    @staticmethod
    def _roi_offset(params: Mapping[str, Any]) -> tuple[int, int, int, int]:
        raw = params.get("roi_offset", (0, 0, 0, 0))
        if not isinstance(raw, (list, tuple)) or len(raw) != 4:
            raise ValueError("roi_offset must be four ints")
        return tuple(int(v) for v in raw)  # type: ignore[return-value]

    @staticmethod
    def _str_list(value: Any, name: str) -> list[str]:
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value]
        raise ValueError(f"{name} must be a string or list of strings")

    @staticmethod
    def _float_list(value: Any, default: float) -> list[float]:
        if value is None:
            return [default]
        if isinstance(value, (list, tuple)):
            return [float(v) for v in value]
        return [float(value)]

    def _build_request(self, kind: str, params: Mapping[str, Any]) -> tuple[Any, Any]:
        from maa.pipeline import (
            JOCR,
            JAnd,
            JColorMatch,
            JFeatureMatch,
            JNeuralNetworkClassify,
            JNeuralNetworkDetect,
            JOr,
            JRecognitionType,
            JTemplateMatch,
        )

        roi = self._roi(params)
        roi_offset = self._roi_offset(params)
        if kind == "template":
            template = self._str_list(params.get("template"), "template")
            return JRecognitionType.TemplateMatch, JTemplateMatch(
                template=template,
                roi=roi,
                roi_offset=roi_offset,
                threshold=self._float_list(params.get("threshold"), 0.7),
                order_by=str(params.get("order_by", "Horizontal")),
                index=int(params.get("index", 0)),
                method=int(params.get("method", 5)),
                green_mask=bool(params.get("green_mask", False)),
            )
        if kind == "ocr":
            expected = params.get("expected", [])
            expected_list = self._str_list(expected, "expected") if expected else []
            return JRecognitionType.OCR, JOCR(
                expected=expected_list,
                roi=roi,
                roi_offset=roi_offset,
                threshold=float(params.get("threshold", 0.3)),
                replace=[
                    [str(pair[0]), str(pair[1])] for pair in params.get("replace", [])
                ],
                order_by=str(params.get("order_by", "Horizontal")),
                index=int(params.get("index", 0)),
                only_rec=bool(params.get("only_rec", False)),
                engine=str(params.get("engine", "Default")),
                model=str(params.get("model", "")),
                color_filter=str(params.get("color_filter", "")),
                condition=str(params.get("condition", "")),
            )
        if kind == "feature":
            return JRecognitionType.FeatureMatch, JFeatureMatch(
                template=self._str_list(params.get("template"), "template"),
                roi=roi,
                roi_offset=roi_offset,
                detector=str(params.get("detector", "SIFT")),
                order_by=str(params.get("order_by", "Horizontal")),
                count=int(params.get("count", 4)),
                index=int(params.get("index", 0)),
                green_mask=bool(params.get("green_mask", False)),
                ratio=float(params.get("ratio", 0.6)),
            )
        if kind == "color":
            if "lower" not in params or "upper" not in params:
                raise ValueError("color needs lower and upper")
            return JRecognitionType.ColorMatch, JColorMatch(
                lower=[[int(v) for v in row] for row in params["lower"]],
                upper=[[int(v) for v in row] for row in params["upper"]],
                roi=roi,
                roi_offset=roi_offset,
                order_by=str(params.get("order_by", "Horizontal")),
                method=int(params.get("method", 4)),
                count=int(params.get("count", 1)),
                index=int(params.get("index", 0)),
                connected=bool(params.get("connected", False)),
            )
        if kind == "and":
            all_of = params.get("all_of")
            if not isinstance(all_of, list) or not all_of:
                raise ValueError("and needs a non-empty all_of list")
            return JRecognitionType.And, JAnd(
                all_of=all_of, box_index=int(params.get("box_index", 0))
            )
        if kind == "or":
            any_of = params.get("any_of")
            if not isinstance(any_of, list) or not any_of:
                raise ValueError("or needs a non-empty any_of list")
            return JRecognitionType.Or, JOr(any_of=any_of)
        if kind == "classify":
            return JRecognitionType.NeuralNetworkClassify, JNeuralNetworkClassify(
                model=str(params["model"]),
                expected=list(params.get("expected", [])),
                roi=roi,
                roi_offset=roi_offset,
                labels=self._str_list(params.get("labels", []), "labels")
                if params.get("labels")
                else [],
                order_by=str(params.get("order_by", "Horizontal")),
                index=int(params.get("index", 0)),
            )
        if kind == "detect":
            return JRecognitionType.NeuralNetworkDetect, JNeuralNetworkDetect(
                model=str(params["model"]),
                expected=list(params.get("expected", [])),
                roi=roi,
                roi_offset=roi_offset,
                labels=self._str_list(params.get("labels", []), "labels")
                if params.get("labels")
                else [],
                threshold=self._float_list(params.get("threshold"), 0.3),
                order_by=str(params.get("order_by", "Horizontal")),
                index=int(params.get("index", 0)),
            )
        raise ValueError(f"unsupported kind: {kind!r}")


def _detections_from_detail(detail: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for node in getattr(detail, "nodes", []) or []:
        reco = getattr(node, "recognition", None)
        if reco is None:
            continue
        for item in getattr(reco, "all_results", None) or []:
            out.extend(_items_from_result(item))
    return out


def _items_from_result(item: Any) -> list[dict[str, Any]]:
    sub_results = getattr(item, "sub_results", None)
    if sub_results is not None:
        out: list[dict[str, Any]] = []
        for sub in sub_results:
            if getattr(sub, "hit", True) is False:
                continue
            best = getattr(sub, "best_result", None)
            out.extend(_items_from_result(best if best is not None else sub))
        return out
    box = getattr(item, "box", None)
    if box is None:
        return []
    if hasattr(box, "x"):
        coords = [box.x, box.y, box.w, box.h]
    else:
        coords = list(box)
    if len(coords) < 4:
        return []
    entry: dict[str, Any] = {
        "box": [int(v) for v in coords[:4]],
        "score": float(getattr(item, "score", 0.0)),
    }
    text = getattr(item, "text", None)
    if text is not None:
        entry["text"] = str(text)
    label = getattr(item, "label", None)
    if label is not None:
        entry["label"] = str(label)
    return [entry]
