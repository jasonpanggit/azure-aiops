from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("reconcile_gsd_block", ROOT / "scripts" / "reconcile_gsd_block.py")
assert SPEC is not None and SPEC.loader is not None
reconcile = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reconcile)

FILES = (*reconcile.TARGETS, reconcile.BASELINE, "CLAUDE.md")
TEMPLATE = ROOT / ".github" / "gsd-core" / "templates" / "copilot-instructions.md"


def _copy(root: Path) -> dict[str, bytes]:
    for name in FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    return {name: (root / name).read_bytes() for name in FILES}


def _reinstall(root: Path) -> None:
    """Apply the installer's marker replacement (mergeCopilotInstructions, gsd-core 1.24.0)."""
    block = f"{reconcile.OPEN}\n{TEMPLATE.read_text(encoding='utf-8').strip()}\n{reconcile.CLOSE}"
    for name in reconcile.TARGETS:
        text = (root / name).read_text(encoding="utf-8")
        before = text[: text.index(reconcile.OPEN)].rstrip()
        after = text[text.index(reconcile.CLOSE) + len(reconcile.CLOSE) :].lstrip()
        merged = "\n\n".join(part for part in (before, block, after) if part)
        (root / name).write_text(merged.rstrip("\n") + "\n", encoding="utf-8")


def test_committed_instruction_files_carry_the_approved_block():
    assert reconcile.main([], ROOT) == 0


def test_installer_block_is_reported_then_restored_byte_for_byte(tmp_path):
    original = _copy(tmp_path)
    _reinstall(tmp_path)
    reinstalled = {name: (tmp_path / name).read_bytes() for name in FILES}
    assert reconcile.main([], tmp_path) == 1
    assert {name: (tmp_path / name).read_bytes() for name in FILES} == reinstalled
    assert reconcile.main(["--apply"], tmp_path) == 0
    assert reconcile.main(["--apply"], tmp_path) == 0
    assert {name: (tmp_path / name).read_bytes() for name in FILES} == original


@pytest.mark.parametrize(
    "damage",
    [
        lambda text: text.replace("- Treat `/gsd-...`", "- Always ask before `/gsd-...`", 1),
        lambda text: text + f"\n{reconcile.OPEN}\n{reconcile.CLOSE}\n",
        lambda text: text.replace(reconcile.CLOSE, "", 1),
    ],
    ids=["edited-block", "duplicate-block", "missing-marker"],
)
def test_unexpected_difference_changes_nothing(tmp_path, damage):
    _copy(tmp_path)
    _reinstall(tmp_path)
    target = tmp_path / "AGENTS.md"
    target.write_text(damage(target.read_text(encoding="utf-8")), encoding="utf-8")
    before = {name: (tmp_path / name).read_bytes() for name in FILES}
    assert reconcile.main(["--apply"], tmp_path) == 2
    assert {name: (tmp_path / name).read_bytes() for name in FILES} == before
