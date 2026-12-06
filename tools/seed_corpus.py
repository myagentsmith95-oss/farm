#!/usr/bin/env python3
"""Build corpus/seed-v1 from a gitignored evidence run (byte-for-byte copies).

Reads the evidence manifest for board serial -> card by-path pairing, copies
every device JPEG into images/ under a stable frame id, and writes
manifest.json with sha256 hashes, dimensions and provenance. Labels stay a
human artifact (labels.json is authored separately, never overwritten).
"""
import argparse
import hashlib
import json
import shutil
import struct
from pathlib import Path


def jpeg_size(data: bytes) -> tuple[int, int]:
    """Width/height from JPEG SOF markers (stdlib, no image dependency)."""
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", data[pos + 5 : pos + 9])
            return width, height
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        pos += 2 + length
    raise ValueError("no SOF marker found")


def build(run_dir: Path, out_dir: Path) -> Path:
    manifest_path = run_dir / "manifest.json"
    doc = json.loads(manifest_path.read_text())
    mapping = doc.get("mapping", {})
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError(f"{manifest_path} has no board->card mapping")
    images = out_dir / "images"
    if images.exists():
        shutil.rmtree(images)
    images.mkdir(parents=True)
    frames = []
    for folder in sorted(run_dir.iterdir()):
        if not folder.is_dir() or not folder.name.startswith("device-"):
            continue
        serial = folder.name.split("--")[0].removeprefix("device-")
        by_path = mapping.get(serial)
        if not isinstance(by_path, str):
            raise ValueError(f"no card mapping for board {serial}")
        for shot in sorted(folder.glob("*.jpg")):
            data = shot.read_bytes()
            width, height = jpeg_size(data)
            frame_id = f"{serial}_{shot.stem}"
            dest = images / f"{frame_id}.jpg"
            dest.write_bytes(data)
            frames.append(
                {
                    "id": frame_id,
                    "file": f"images/{frame_id}.jpg",
                    "width": width,
                    "height": height,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "board": serial,
                    "card_by_path": by_path,
                    "shot": shot.stem,
                    "source_path": str(shot.relative_to(run_dir)),
                }
            )
    if not frames:
        raise ValueError(f"no device JPEGs in {run_dir}")
    manifest = {
        "version": 1,
        "name": "seed-v1",
        "source_run": str(run_dir),
        "frames": frames,
        "notes": [
            "Byte-for-byte copies of the evidence run; /dev/videoN numbers",
            "from that run are stale (kernel numbering moves) — card by-path",
            "is the stable identity. Crop sizes vary per shot (crop jitter);",
            "01-current and 03-after-swipe-2 on 5C63001367 are byte-identical.",
        ],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "manifest.json"
    out_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, help="evidence run dir")
    parser.add_argument("--out", required=True, help="corpus output dir")
    args = parser.parse_args()
    out = build(Path(args.run), Path(args.out))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
