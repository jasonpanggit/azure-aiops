"""A pull request may mark a phase complete only if that phase passes the completion gate.

It may list a new quick task as completed only if that task passes the independent-review
gate; this is checked at the pull-request boundary only, not on a push to main.

The runtime hooks act inside a Copilot session; this check also covers work done
without them, at the merge boundary.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gsd_autoloop_ci", ROOT / "scripts" / "gsd_autoloop.py")
assert SPEC is not None and SPEC.loader is not None
autoloop = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(autoloop)


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=False)


def merge_base() -> tuple[str, str]:
    """Where the branch left origin/main, and HEAD. CI must be able to resolve it."""
    base = git("merge-base", "origin/main", "HEAD")
    if base.returncode:
        assert "GITHUB_ACTIONS" not in os.environ, "CI needs origin/main to compare completion"
        pytest.skip("origin/main is not available")
    return base.stdout.strip(), git("rev-parse", "HEAD").stdout.strip()


def replaced_commit(head: str) -> str:
    """On a push to main, the commit the push replaced, so that every commit in the push is checked."""
    event = os.environ.get("GITHUB_EVENT_PATH")
    before = json.loads(Path(event).read_text(encoding="utf-8")).get("before") if event else None
    return before if before and before != head and set(before) != {"0"} else "HEAD^"


def test_only_listed_quick_ids_are_read_from_state():
    state = (
        "| 261230-out | before the section |\n### Quick Tasks Completed\n\n"
        "| # | Description |\n|---|---|\n| 261230-abc | task |\n| 7 | fast task |\n\n## Next\n| 261230-zzz | x |\n"
    )
    assert autoloop.listed_quick_tasks(state) == {"261230-abc"}


def test_only_new_completion_marks_are_checked():
    before = "- [x] **Phase 1: A**\n- [ ] **Phase 2: B**\n- [ ] **Phase 3.7: C**\n"
    after = "- [x] **Phase 1: A**\n  * [X] __Phase 2: B__\n- [ ] **Phase 3.7: C**\n"
    assert autoloop.newly_completed(before, after) == ["2"]


def test_newly_completed_phases_pass_the_completion_gate():
    start, head = merge_base()
    if start == head:
        start = replaced_commit(head)
    before = git("show", f"{start}:.planning/ROADMAP.md").stdout
    phases = autoloop.newly_completed(before, (ROOT / ".planning" / "ROADMAP.md").read_text(encoding="utf-8"))
    if phases and shutil.which("node") is None:
        pytest.fail("node is required to check a newly completed phase")
    failures = {}
    for phase in phases:
        result = autoloop.check_gates(ROOT, phase, "complete")
        if not result["passed"]:
            failures[phase] = result["problems"]
    assert not failures, f"phases marked complete without passing the completion gate: {failures}"


def test_newly_listed_quick_tasks_pass_the_review_gate():
    start, head = merge_base()
    if start == head:  # a push to main: nothing is being merged
        return
    before = git("show", f"{start}:.planning/STATE.md").stdout
    after = (ROOT / ".planning" / "STATE.md").read_text(encoding="utf-8")
    quick_ids = sorted(autoloop.listed_quick_tasks(after) - autoloop.listed_quick_tasks(before))
    if quick_ids and shutil.which("node") is None:
        pytest.fail("node is required to check a newly listed quick task")
    failures = {}
    for quick_id in quick_ids:
        try:
            problems = autoloop.check_quick(ROOT, quick_id)["problems"]
        except autoloop.LoopError as error:
            problems = [str(error)]
        if problems:
            failures[quick_id] = problems
    assert not failures, f"quick tasks listed as completed without passing the review gate: {failures}"
