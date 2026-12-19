#!/usr/bin/env python3
"""Provision/verify the Maa service venv and recognition bundle from a manifest.

The bundle manifest pins each OCR model file URL + sha256 and each bundled
image's repo source + sha256. This tool installs the service venv requirements
into services/maa_service/.venv (gitignored), downloads models into var/maa/
(gitignored), copies bundle images, and verifies every checksum. Run with
--verify-only in CI/doctor to check the deployed bundle without network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(path: str | Path) -> dict[str, Any]:
    doc = json.loads(Path(path).read_text())
    if not isinstance(doc, dict):
        raise ValueError("manifest must be a JSON object")
    if not isinstance(doc.get("bundle"), str) or not doc["bundle"]:
        raise ValueError("manifest needs non-empty bundle name")
    if not isinstance(doc.get("version"), int):
        raise ValueError("manifest needs integer version")
    for key in ("files", "images"):
        if not isinstance(doc.get(key), list):
            raise ValueError(f"manifest needs {key} list")
    if not isinstance(doc.get("pipeline"), dict):
        raise ValueError("manifest needs pipeline object")
    return doc


def default_download(url: str, timeout_s: float = 120.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout_s) as response:
        return response.read()


def provision_bundle(
    manifest_path: str | Path,
    bundle_dir: str | Path,
    *,
    root: str | Path = ".",
    download: Callable[[str], bytes] = default_download,
) -> list[str]:
    manifest = load_manifest(manifest_path)
    bundle = Path(bundle_dir)
    repo = Path(root)
    actions: list[str] = []
    for entry in manifest["files"]:
        rel = str(entry["path"])
        expected = str(entry["sha256"])
        target = bundle / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and sha256_file(target) == expected:
            continue
        data = download(str(entry["url"]))
        actual = sha256_bytes(data)
        if actual != expected:
            raise ValueError(
                f"sha256 mismatch for {rel}: got {actual}, expected {expected}"
            )
        target.write_bytes(data)
        actions.append(f"downloaded {rel}")
    for rel, content in manifest["pipeline"].items():
        target = bundle / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        text = str(content)
        if not target.exists() or target.read_text() != text:
            target.write_text(text)
            actions.append(f"wrote {rel}")
    for entry in manifest["images"]:
        rel = str(entry["path"])
        expected = str(entry["sha256"])
        source = repo / str(entry["source"])
        data = source.read_bytes()
        actual = sha256_bytes(data)
        if actual != expected:
            raise ValueError(
                f"source sha256 mismatch for {source}: got {actual}, expected {expected}"
            )
        target = bundle / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or sha256_file(target) != expected:
            target.write_bytes(data)
            actions.append(f"copied {rel}")
    return actions


def verify_bundle(
    manifest_path: str | Path,
    bundle_dir: str | Path,
    *,
    root: str | Path = ".",
) -> list[str]:
    del root  # bundle verification checks the deployed artifacts only
    manifest = load_manifest(manifest_path)
    bundle = Path(bundle_dir)
    problems: list[str] = []
    for entry in manifest["files"]:
        rel = str(entry["path"])
        expected = str(entry["sha256"])
        target = bundle / rel
        if not target.is_file():
            problems.append(f"missing {rel}")
        elif sha256_file(target) != expected:
            problems.append(f"sha256 mismatch {rel}")
    for rel, content in manifest["pipeline"].items():
        target = bundle / rel
        if not target.is_file():
            problems.append(f"missing {rel}")
        elif target.read_text() != str(content):
            problems.append(f"content mismatch {rel}")
    for entry in manifest["images"]:
        rel = str(entry["path"])
        expected = str(entry["sha256"])
        target = bundle / rel
        if not target.is_file():
            problems.append(f"missing {rel}")
        elif sha256_file(target) != expected:
            problems.append(f"sha256 mismatch {rel}")
    return problems


def provision_venv(
    venv_dir: str | Path,
    requirements_path: str | Path,
    *,
    python: str = sys.executable,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> None:
    venv = Path(venv_dir)
    venv_python = venv / "bin" / "python"
    if not venv_python.exists():
        run([python, "-m", "venv", str(venv)], check=True)
    run(
        [str(venv_python), "-m", "pip", "install", "-q", "-r", str(requirements_path)],
        check=True,
    )


def _resolve(root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument(
        "--manifest", default="services/maa_service/bundle_manifest.json"
    )
    parser.add_argument("--bundle-dir", default="var/maa/bundle_v6")
    parser.add_argument("--venv", default="services/maa_service/.venv")
    parser.add_argument(
        "--requirements", default="services/maa_service/requirements.txt"
    )
    parser.add_argument("--skip-venv", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    manifest = _resolve(root, args.manifest)
    bundle = _resolve(root, args.bundle_dir)
    if not args.verify_only:
        if not args.skip_venv:
            provision_venv(_resolve(root, args.venv), _resolve(root, args.requirements))
            print(f"venv ready: {_resolve(root, args.venv)}")
        actions = provision_bundle(manifest, bundle, root=root)
        for action in actions:
            print(action)
        if not actions:
            print("bundle already up to date")
    problems = verify_bundle(manifest, bundle, root=root)
    if problems:
        for problem in problems:
            print(f"PROBLEM {problem}", file=sys.stderr)
        return 1
    print(f"bundle verified: {bundle}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
