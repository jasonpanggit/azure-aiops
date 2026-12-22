"""Verify explicitly selected source overlays without invoking cloud builds."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "infra/scripts/build_source_context.py"


def test_historical_recovery_cannot_be_selected_as_an_image_overlay():
    helper = runpy.run_path(str(HELPER))
    with pytest.raises(helper["ContextError"], match="outside the image source trees"):
        helper["_path"]("historical-recovery/unfinished.py.txt")
    assert helper["_path"]("src/app.py") == "src/app.py"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _helper(*args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HELPER), *(str(arg) for arg in args)],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def source(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "src").mkdir()
    (root / "web").mkdir()
    (root / "scripts").mkdir()
    (root / "src/app.py").write_text("committed app\n")
    (root / "src/untouched.py").write_text("committed untouched\n")
    (root / "src/deleted.py").write_text("committed deletion\n")
    (root / "web/index.js").write_text("committed web\n")
    (root / "Dockerfile").write_text("FROM scratch\n")
    (root / ".gitignore").write_text("src/ignored.py\n.env*\n")
    (root / "unrelated.txt").write_text("not an image input\n")
    _git(root, "add", ".")
    _git(
        root, "-c", "user.name=Test", "-c", "user.email=test@example.test",
        "commit", "-qm", "base",
    )
    (root / "src/app.py").write_text("selected app\n")
    (root / "src/untouched.py").write_text("unselected working tree change\n")
    (root / "src/deleted.py").unlink()
    (root / "scripts/tool.sh").write_text("#!/bin/sh\n")
    (root / "scripts/tool.sh").chmod(0o755)
    (root / "src/ignored.py").write_text("ignored secret\n")
    manifest = tmp_path / "source.json"
    stage = tmp_path / "context"
    stage.mkdir()
    return root, manifest, stage


def _create(root: Path, manifest: Path, *paths: str) -> subprocess.CompletedProcess[str]:
    return _helper("create", "--root", root, "--output", manifest, *paths)


def _prepare(root: Path, manifest: Path, stage: Path) -> subprocess.CompletedProcess[str]:
    return _helper("prepare", "--root", root, "--manifest", manifest, "--stage", stage)


def test_selected_changes_are_bound_and_unselected_changes_are_excluded(source):
    root, manifest, stage = source
    result = _create(root, manifest, "src/app.py", "src/deleted.py", "scripts/tool.sh")
    assert result.returncode == 0, result.stderr
    assert manifest.stat().st_mode & 0o777 == 0o600
    recorded = json.loads(manifest.read_text())
    assert recorded["base_commit"] == _git(root, "rev-parse", "HEAD").stdout.strip()
    assert [entry["path"] for entry in recorded["files"]] == [
        "scripts/tool.sh", "src/app.py", "src/deleted.py",
    ]

    result = _prepare(root, manifest, stage)
    assert result.returncode == 0, result.stderr
    assert (stage / "src/app.py").read_text() == "selected app\n"
    assert (stage / "src/untouched.py").read_text() == "committed untouched\n"
    assert not (stage / "src/deleted.py").exists()
    assert not (stage / "src/ignored.py").exists()
    assert not (stage / "unrelated.txt").exists()
    assert (stage / "scripts/tool.sh").stat().st_mode & 0o111
    fingerprint = _helper("fingerprint", "--stage", stage)
    assert fingerprint.returncode == 0, fingerprint.stderr
    assert result.stdout == fingerprint.stdout


@pytest.mark.parametrize(
    "path",
    [
        "../secret", "src/../secret", "src//app.py", "/tmp/file",
        "src/ignored.py", "src/.env.local", "web/.npmrc",
        "src/private.pem", "infra/terraform/terraform.tfvars",
    ],
)
def test_manifest_rejects_unsafe_or_protected_selection(source, path):
    root, manifest, _ = source
    result = _create(root, manifest, path)
    assert result.returncode != 0
    assert not manifest.exists()


@pytest.mark.parametrize("change", ["contents", "mode", "head", "deleted-reappeared"])
def test_manifest_rejects_drift(source, change):
    root, manifest, stage = source
    assert _create(root, manifest, "src/app.py", "src/deleted.py").returncode == 0
    if change == "contents":
        (root / "src/app.py").write_text("changed after review\n")
    elif change == "mode":
        (root / "src/app.py").chmod(0o755)
    elif change == "head":
        _git(root, "add", "src/app.py")
        _git(
            root, "-c", "user.name=Test", "-c", "user.email=test@example.test",
            "commit", "-qm", "changed",
        )
    else:
        (root / "src/deleted.py").write_text("reappeared\n")
    result = _prepare(root, manifest, stage)
    assert result.returncode != 0


def test_manifest_rejects_symlink_components_and_nonregular_sources(source, tmp_path):
    root, manifest, _ = source
    (root / "src/link").symlink_to(tmp_path, target_is_directory=True)
    assert _create(root, manifest, "src/link/nonexistent.py").returncode != 0
    (root / "src/link.py").symlink_to(root / "src/app.py")
    assert _create(root, manifest, "src/link.py").returncode != 0
    os.mkfifo(root / "src/fifo")
    assert _create(root, manifest, "src/fifo").returncode != 0


def test_rejects_symlink_in_base_archive(source):
    root, manifest, stage = source
    (root / "src/link.py").symlink_to("app.py")
    _git(root, "add", "src/link.py")
    _git(
        root, "-c", "user.name=Test", "-c", "user.email=test@example.test",
        "commit", "-qm", "symlink",
    )
    assert _create(root, manifest, "src/app.py").returncode == 0
    result = _prepare(root, manifest, stage)
    assert result.returncode != 0
    assert "unsafe entry" in result.stderr


def test_manifest_is_exclusive_and_duplicate_json_keys_are_rejected(source):
    root, manifest, stage = source
    assert _create(root, manifest, "src/app.py").returncode == 0
    original = manifest.read_bytes()
    assert _create(root, manifest, "src/app.py").returncode != 0
    assert manifest.read_bytes() == original
    content = manifest.read_text().replace('"version": 1', '"version": 1, "version": 1')
    manifest.write_text(content)
    result = _prepare(root, manifest, stage)
    assert result.returncode != 0
    assert "Duplicate key" in result.stderr


def test_staged_context_cannot_be_inside_the_checkout(source):
    root, manifest, _ = source
    assert _create(root, manifest, "src/app.py").returncode == 0
    stage = root / "context"
    stage.mkdir()
    result = _prepare(root, manifest, stage)
    assert result.returncode != 0
    assert not any(stage.iterdir())


def test_context_fingerprint_covers_permissions_and_empty_directories(source):
    root, manifest, stage = source
    assert _create(root, manifest, "src/app.py").returncode == 0
    original = _prepare(root, manifest, stage)
    assert original.returncode == 0, original.stderr
    (stage / "src/app.py").chmod(0o600)
    changed_mode = _helper("fingerprint", "--stage", stage)
    assert changed_mode.returncode == 0, changed_mode.stderr
    assert changed_mode.stdout != original.stdout
    (stage / "src/app.py").chmod(0o644)
    (stage / "web/empty").mkdir()
    changed_directory = _helper("fingerprint", "--stage", stage)
    assert changed_directory.returncode == 0, changed_directory.stderr
    assert changed_directory.stdout != original.stdout
