"""A pull request may mark a phase complete only if that phase passes the completion gate.

The runtime hooks act inside a Copilot session; this check also covers work done
without them, at the merge boundary.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gsd_autoloop_ci", ROOT / "scripts" / "gsd_autoloop.py")
assert SPEC is not None and SPEC.loader is not None
autoloop = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(autoloop)

COMPLETED = re.compile(r"^\s*[-*+]\s*\[[xX]\]\s*(?:\*\*|__)?\s*Phase\s+(\d+(?:\.\d+)*)\b", re.MULTILINE)


def replaced_commit(head: str) -> str:
    """On a push to main, the commit the push replaced, so that every commit in the push is checked."""
    event = os.environ.get("GITHUB_EVENT_PATH")
    before = json.loads(Path(event).read_text(encoding="utf-8")).get("before") if event else None
    return before if before and before != head and set(before) != {"0"} else "HEAD^"


def newly_completed(before: str, after: str) -> list[str]:
    return sorted(set(COMPLETED.findall(after)) - set(COMPLETED.findall(before)))


def test_only_new_completion_marks_are_checked():
    before = "- [x] **Phase 1: A**\n- [ ] **Phase 2: B**\n- [ ] **Phase 3.7: C**\n"
    after = "- [x] **Phase 1: A**\n  * [X] __Phase 2: B__\n- [ ] **Phase 3.7: C**\n"
    assert newly_completed(before, after) == ["2"]


def test_newly_completed_phases_pass_the_completion_gate():
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=False)

    base = git("merge-base", "origin/main", "HEAD")
    if base.returncode:
        assert "GITHUB_ACTIONS" not in os.environ, "CI needs origin/main to compare phase completion"
        pytest.skip("origin/main is not available")
    start = base.stdout.strip()
    head = git("rev-parse", "HEAD").stdout.strip()
    if start == head:
        start = replaced_commit(head)
    before = git("show", f"{start}:.planning/ROADMAP.md").stdout
    phases = newly_completed(before, (ROOT / ".planning" / "ROADMAP.md").read_text(encoding="utf-8"))
    if phases and shutil.which("node") is None:
        pytest.fail("node is required to check a newly completed phase")
    failures = {}
    for phase in phases:
        result = autoloop.check_gates(ROOT, phase, "complete")
        if not result["passed"]:
            failures[phase] = result["problems"]
    assert not failures, f"phases marked complete without passing the completion gate: {failures}"
