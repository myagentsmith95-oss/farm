"""Real Maa recognition engine (LGPL lives behind this module only).

Nothing in `farm/` may import this module (import-linter `maa-boundary`
contract): the farm talks to the service over stdio and never loads the
native library. The ADB controller below exists only because the tasker
refuses unbound work; it is connected read-only at startup and the farm's
frames — never Maa screencaps, never Maa actions — are what get recognized.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np


class MaaEngine:
    """TemplateMatch over caller-supplied JPEG bytes."""

    def __init__(
        self, library_dir: str, bundle_dir: str, user_dir: str, adb_address: str
    ) -> None:
        from maa import (
            Library,  # local import: maa must never leak past here
            toolkit,
        )
        from maa import controller as controller_mod
        from maa import pipeline as pipe  # noqa: F401 (re-exported by recognize)
        from maa import resource as resource_mod
        from maa import tasker as tasker_mod

        Library.open(Path(library_dir))
        toolkit.Toolkit.init_option(user_dir)
        self._pipe = pipe
        resource = resource_mod.Resource()
        resource.post_bundle(bundle_dir).wait()
        self._resource = resource
        self._tasker = tasker_mod.Tasker()
        import os

        adb_bin = os.environ.get("ADB_BIN", "adb")
        controller = controller_mod.AdbController(adb_bin, adb_address)
        self._tasker.bind(resource, controller)
        controller.post_connection().wait()

    def recognize(
        self, image_b64: str, template: str, threshold: float
    ) -> Sequence[Mapping[str, Any]]:
        """JPEG in, scored boxes out. Raises on engine failure."""
        raw = base64.b64decode(image_b64)
        image = np.frombuffer(raw, dtype=np.uint8)
        import cv2

        frame = cv2.imdecode(image, cv2.IMREAD_COLOR)
        job = self._tasker.post_recognition(
            "TemplateMatch",
            self._pipe.JTemplateMatch(template=[template], threshold=[threshold]),
            frame,
        )
        job.wait()
        detail = job.get()
        boxes: list[dict[str, Any]] = []
        for node_id in detail.node_id_list:
            node = self._tasker.get_node_detail(node_id)
            reco = node.recognition if node is not None else None
            results = getattr(reco, "filtered_results", None) or []
            for hit in results:
                boxes.append({"box": list(hit.box), "score": float(hit.score)})
        return boxes
