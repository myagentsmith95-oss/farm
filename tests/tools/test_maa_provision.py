"""Maa provisioning tool: manifest-driven bundle download/copy and venv setup."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tools import maa_provision


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(tmp_path: Path, model_bytes=b"model", icon_bytes=b"icon") -> Path:
    src = tmp_path / "src" / "icon.png"
    src.parent.mkdir(parents=True)
    src.write_bytes(icon_bytes)
    manifest = {
        "bundle": "test-bundle",
        "version": 1,
        "files": [
            {
                "path": "model/ocr/det.onnx",
                "url": "http://example.invalid/det.onnx",
                "sha256": _sha(model_bytes),
            }
        ],
        "pipeline": {"pipeline/default.json": "{}\n"},
        "images": [
            {
                "path": "image/icon.png",
                "source": "src/icon.png",
                "sha256": _sha(icon_bytes),
            }
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    return path


def test_provision_bundle_downloads_copies_and_verifies(tmp_path):
    manifest = _manifest(tmp_path)
    bundle = tmp_path / "bundle"
    calls = []

    def download(url):
        calls.append(url)
        return b"model"

    maa_provision.provision_bundle(manifest, bundle, root=tmp_path, download=download)
    assert calls == ["http://example.invalid/det.onnx"]
    assert (bundle / "model/ocr/det.onnx").read_bytes() == b"model"
    assert (bundle / "pipeline/default.json").read_text() == "{}\n"
    assert (bundle / "image/icon.png").read_bytes() == b"icon"
    assert maa_provision.verify_bundle(manifest, bundle, root=tmp_path) == []


def test_provision_bundle_skips_valid_existing_files(tmp_path):
    manifest = _manifest(tmp_path)
    bundle = tmp_path / "bundle"
    maa_provision.provision_bundle(
        manifest, bundle, root=tmp_path, download=lambda url: b"model"
    )
    calls = []
    maa_provision.provision_bundle(
        manifest, bundle, root=tmp_path, download=lambda url: calls.append(url) or b"x"
    )
    assert calls == []


def test_verify_bundle_reports_missing_and_mismatch(tmp_path):
    manifest = _manifest(tmp_path)
    bundle = tmp_path / "bundle"
    problems = maa_provision.verify_bundle(manifest, bundle, root=tmp_path)
    assert any("missing" in p for p in problems)
    maa_provision.provision_bundle(
        manifest, bundle, root=tmp_path, download=lambda url: b"model"
    )
    (bundle / "model/ocr/det.onnx").write_bytes(b"changed")
    problems = maa_provision.verify_bundle(manifest, bundle, root=tmp_path)
    assert any("sha256" in p for p in problems)


def test_provision_bundle_rejects_checksum_mismatch(tmp_path):
    manifest = _manifest(tmp_path)
    with pytest.raises(ValueError, match="sha256"):
        maa_provision.provision_bundle(
            manifest,
            tmp_path / "bundle",
            root=tmp_path,
            download=lambda url: b"tampered",
        )


def test_provision_venv_creates_and_installs(tmp_path):
    venv = tmp_path / "maa-venv"
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("maafw==6.0.0\n")
    calls = []

    def run(argv, **kwargs):
        calls.append(list(argv))
        if argv[1:3] == ["-m", "venv"]:
            py = Path(argv[-1]) / "bin" / "python"
            py.parent.mkdir(parents=True)
            py.write_text("")
        return subprocess.CompletedProcess(argv, 0)

    maa_provision.provision_venv(venv, requirements, python="/usr/bin/python3", run=run)
    assert calls[0] == ["/usr/bin/python3", "-m", "venv", str(venv)]
    assert calls[1][0] == str(venv / "bin" / "python")
    assert calls[1][1:4] == ["-m", "pip", "install"]
    assert str(requirements) in calls[1]


def test_load_manifest_rejects_missing_fields(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"bundle": "x"}')
    with pytest.raises(ValueError):
        maa_provision.load_manifest(path)


def test_repo_manifest_pins_cyrillic_ocr_model():
    manifest = maa_provision.load_manifest("services/maa_service/bundle_manifest.json")
    by_path = {entry["path"]: entry for entry in manifest["files"]}
    for rel in (
        "model/ocr/ru/det.onnx",
        "model/ocr/ru/rec.onnx",
        "model/ocr/ru/keys.txt",
    ):
        assert rel in by_path
        assert len(by_path[rel]["sha256"]) == 64
        assert by_path[rel]["url"].startswith("https://")
    assert "cyrillic" in by_path["model/ocr/ru/rec.onnx"]["url"]
