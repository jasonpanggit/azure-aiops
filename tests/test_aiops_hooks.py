from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location("aiops_hooks", ROOT / "scripts" / "aiops_hooks.py")
assert SPEC is not None and SPEC.loader is not None
hooks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hooks)
autoloop = hooks.gsd_autoloop
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True,
    )


def _project(root: Path) -> Path:
    planning = root / ".planning"
    directory = planning / "phases" / "02-slice"
    directory.mkdir(parents=True)
    (planning / "config.json").write_text(json.dumps({"workflow": autoloop.REQUIRED_WORKFLOW_FLAGS}))
    (planning / "STATE.md").write_text("# State\n")
    (planning / "ROADMAP.md").write_text("- [ ] **Phase 2: Slice**\n")
    (root / ".github").mkdir()
    (root / ".github" / "gsd-core").symlink_to(ROOT / ".github" / "gsd-core")
    (directory / "02-01-PLAN.md").write_text('<task type="checkpoint:human-verify" gate="blocking">\n')
    _git(root, "init", "--quiet")
    _git(root, "add", ".planning")
    _git(root, "commit", "-qm", "docs(02): plan")
    return directory


def _bash(command: str) -> dict:
    return {"cwd": "", "toolName": "bash", "toolArgs": {"command": command}}


def _decide(root: Path, payload: dict) -> str:
    output = hooks.handle("preToolUse", {**payload, "cwd": str(root)})
    return output["permissionDecisionReason"] if output else ""


@needs_node
@pytest.mark.parametrize(
    "command",
    [
        "gsd_run query init.execute-phase 2",
        'PHASE="2"; INIT=$(gsd_run query init.execute-phase "${PHASE}")',
        "node .github/gsd-core/bin/gsd-tools.cjs init execute-phase 2",
        'node "$GSD_TOOLS" query init.execute-phase 2',
        'gsd_run query init.execute-phase ${GSD_WS:+--ws=${GSD_WS##* }} "2"',
    ],
)
def test_execution_cannot_start_past_a_failing_plan_gate(tmp_path, command):
    directory = _project(tmp_path)
    assert "checkpoint without" in _decide(tmp_path, _bash(command))
    (directory / "02-01-PLAN.md").write_text('<task type="checkpoint:human-verify" gate="blocking-human">\n')
    assert _decide(tmp_path, _bash(command)) == ""


@needs_node
def test_completion_and_spawned_executor_are_gated(tmp_path):
    _project(tmp_path)
    assert "complete gate" in _decide(tmp_path, _bash('COMPLETION=$(gsd_run query phase.complete "2")'))
    assert "literal phase number" in _decide(tmp_path, _bash('gsd_run query phase.complete "${PHASE_NUMBER}"'))
    spawn = {"toolName": "task", "toolArgs": {"agent_type": "gsd-executor", "prompt": ".planning/phases/02-slice/"}}
    assert "plan gate" in _decide(tmp_path, spawn)


@pytest.mark.parametrize(
    "payload",
    [
        _bash("node gsd-tools.cjs config-set workflow.auto_advance true"),
        _bash("gsd_run query config-set workflow._auto_chain_active true"),
        _bash("echo '{}' > .planning/phases/02-slice/02-REVIEW-RECEIPT.json"),
        {"toolName": "create", "toolArgs": {"path": "/x/02-REVIEW-RECEIPT.json", "file_text": "{}"}},
        {"toolName": "edit", "toolArgs": {"path": "/x/.planning/config.json", "new_str": '"auto_advance": true'}},
    ],
)
def test_auto_mode_and_receipt_forgery_are_denied(tmp_path, payload):
    (tmp_path / ".planning").mkdir()
    assert _decide(tmp_path, payload)


def test_unrelated_calls_pass_and_every_agent_receives_the_rules(tmp_path):
    (tmp_path / ".planning").mkdir()
    for command in (
        "git add .planning/phases/02-slice/02-REVIEW-RECEIPT.json",
        "cat .planning/phases/02-slice/02-REVIEW-RECEIPT.json",
        "rg -n init.execute-phase .github",
        "grep -rn 'gsd_run query phase.complete' .github",
        "rg 'config-set workflow.auto_advance true' docs",
        "rg -n quick-tasks-append .github",
        "python -m pytest -q",
    ):
        assert _decide(tmp_path, _bash(command)) == "", command
    spawn = {"toolName": "task", "toolArgs": {"agent_type": "gsd-executor", "prompt": "continue from task 2"}}
    assert "Name the plan's" in _decide(tmp_path, spawn)
    skill = tmp_path / ".github" / "skills" / "aiops-delegated-policy"
    skill.mkdir(parents=True)
    shutil.copy(ROOT / ".github" / "skills" / "aiops-delegated-policy" / "SKILL.md", skill)
    context = hooks.handle("subagentStart", {"cwd": str(tmp_path), "agentName": "gsd-verifier"})["additionalContext"]
    assert "Read `.github/copilot-instructions.md`" in context


QUICK = "261230-abc"


def _quick_project(root: Path) -> Path:
    """A project with one planned quick task, everything so far already on origin/main."""
    _project(root)
    task = root / ".planning" / "quick" / f"{QUICK}-slice"
    task.mkdir(parents=True)
    (task / f"{QUICK}-PLAN.md").write_text("plan\n")
    skill = root / ".github" / "skills" / "aiops-delegated-policy"
    skill.mkdir(parents=True)
    shutil.copy(ROOT / ".github" / "skills" / "aiops-delegated-policy" / "SKILL.md", skill)
    (root / ".git" / "info" / "exclude").write_text(".github/gsd-core\n.github/skills\n")
    _git(root, "add", ".planning")
    _git(root, "commit", "-qm", f"docs({QUICK}): plan")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return task


def _commit(root: Path, message: str, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{message}\n")
    _git(root, "add", *names)
    _git(root, "commit", "-qm", message)


def _append(arguments: str = f'--quick-id "{QUICK}" --slug "slice" --task "Title"') -> dict:
    return _bash(f"gsd_run quick-tasks-append {arguments}")


def _reviewed(root: Path, task: Path, *files: str, depth: str = "standard") -> None:
    """A reviewer run over ``files``, receipted by the hooks and committed."""
    run = {"cwd": str(root), "sessionId": "s1", "agentName": "gsd-code-reviewer", "agentId": "a1"}
    hooks.handle("subagentStart", run)
    listed = "".join(f"  - {name}\n" for name in files)
    (task / f"{QUICK}-REVIEW.md").write_text(
        f"---\ndepth: {depth}\nfiles_reviewed_list:\n{listed}"
        "status: clean\nfindings:\n  critical: 0\n  warning: 0\n---\n"
    )
    hooks.handle("subagentStop", {**run, "response": f"Wrote {QUICK}-REVIEW.md"})
    _git(root, "add", ".planning/quick")
    _git(root, "commit", "-qm", f"docs({QUICK}): review")


@needs_node
def test_a_quick_task_is_listed_only_after_a_receipted_review(tmp_path):
    task = _quick_project(tmp_path)
    _commit(tmp_path, f"fix({QUICK}): code", "code.py")
    _commit(tmp_path, "fix(261230-zzz): another task", "other.py")
    _commit(tmp_path, "docs(quick-261230-zzz): another task", "another.py")
    assert f"mandatory code review is missing ({QUICK}-REVIEW.md)" in _decide(tmp_path, _append())
    _reviewed(tmp_path, task, "code.py", depth="quick")
    assert "depth standard or deep" in _decide(tmp_path, _append())
    _reviewed(tmp_path, task, "code.py")
    assert _decide(tmp_path, _append()) == ""
    assigned = f'quick_id={QUICK}\ngsd_run quick-tasks-append --quick-id "${{quick_id}}" --task "Title"'
    assert _decide(tmp_path, _bash(assigned)) == ""
    reassigned = f"q={QUICK}; q=261230-zzz; gsd_run quick-tasks-append --quick-id $q"
    assert "no literal --quick-id" in _decide(tmp_path, _bash(reassigned))


@needs_node
def test_a_stray_file_cannot_hide_unmerged_phase_code(tmp_path):
    _quick_project(tmp_path)
    _commit(tmp_path, "fix(03.7): code", "code.py")
    (tmp_path / "stray.md").write_text("note\n")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@needs_node
@pytest.mark.parametrize("change", ["renamed-to-markdown", "non-ascii-name", "runtime-prompt"])
def test_code_cannot_leave_the_review_by_its_name(tmp_path, change):
    task = _quick_project(tmp_path)
    if change == "renamed-to-markdown":
        _commit(tmp_path, "feat(261230-zzz): earlier", "code.py")
        _git(tmp_path, "mv", "code.py", "notes.md")
        _git(tmp_path, "commit", "-qm", f"refactor({QUICK}): move")
        assert "mandatory code review is missing" in _decide(tmp_path, _append())
    elif change == "runtime-prompt":
        _commit(tmp_path, f"fix({QUICK}): prompt", "src/agents/prompts/curator.md")
        assert "mandatory code review is missing" in _decide(tmp_path, _append())
    else:
        _commit(tmp_path, f"fix({QUICK}): code", "café.py")
        _reviewed(tmp_path, task)
        assert "skips 1 changed file(s): café.py" in _decide(tmp_path, _append())


@needs_node
def test_text_that_only_mentions_the_append_is_not_denied(tmp_path):
    _quick_project(tmp_path)
    _commit(tmp_path, "fix: large", "a.py", "b.py", "c.py", "d.py")
    for command in (
        'grep -rn "quick-batch complete\\|gsd_run quick-tasks-append" .github',
        "rg -n 'foo|gsd-tools quick-tasks-append' docs",
        'git commit -m "fix: gate (gsd-tools quick-tasks-append)"',
    ):
        assert _decide(tmp_path, _bash(command)) == "", command
    for command in (
        'bash -c "true; gsd-tools quick-tasks-append --task x"',
        "cat <<EOF\nit's\nEOF\ngsd_run quick-tasks-append --task 'x'",
    ):
        assert "/gsd-quick" in _decide(tmp_path, _bash(command)), command


@needs_node
def test_a_quick_task_that_changes_only_documentation_needs_no_review(tmp_path):
    _quick_project(tmp_path)
    assert _decide(tmp_path, _append()) == ""
    _commit(tmp_path, f"docs({QUICK}): notes", "docs/notes.md")
    assert _decide(tmp_path, _append()) == ""
    _commit(tmp_path, f"docs({QUICK}): policy", ".github/copilot-instructions.md")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@needs_node
def test_a_quick_task_without_files_of_its_own_cannot_pass_over_unmerged_phase_code(tmp_path):
    _quick_project(tmp_path)
    _commit(tmp_path, "fix(03.7): code", "code.py")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@needs_node
def test_the_quick_id_must_be_read_literally_from_the_append(tmp_path):
    _quick_project(tmp_path)  # nothing changed, so the task itself passes: only the arguments decide
    for arguments in (
        f"--quick-id {QUICK} --task x",
        f"--task 'a; b | c & d' --quick-id={QUICK}",
        f'--task "first\nsecond; \\"third\\"" \\\n  --quick-id {QUICK}',
    ):
        assert _decide(tmp_path, _append(arguments)) == "", arguments
    assert _decide(tmp_path, _bash(f"OUT=$(gsd_run query quick-tasks-append --quick-id {QUICK})")) == ""
    for arguments in (
        '--quick-id "${quick_id}" --task x',
        f"--task $(echo a; echo b) --quick-id {QUICK}",
        f"--task unbalanced' --quick-id {QUICK}",
        "--quick-id --task x",
        "--quick-id 261230-nodirectory --task x",
    ):
        assert "quick-task review gate" in _decide(tmp_path, _append(arguments)), arguments


@needs_node
def test_an_append_without_a_quick_id_is_limited_to_a_trivial_change(tmp_path):
    _quick_project(tmp_path)
    fast = _append('--task "Title"')
    _commit(tmp_path, "fix: three", "a.py", "b.py", "c.py")
    assert _decide(tmp_path, fast) == ""
    _commit(tmp_path, "fix: four", "d.py", "e.py", "f.py", "g.py")
    assert "/gsd-quick" in _decide(tmp_path, fast)


@needs_node
def test_only_the_reviewer_run_that_wrote_a_review_produces_a_receipt(tmp_path):
    directory = _project(tmp_path)
    (tmp_path / "code.py").write_text("x = 1\n")
    skill = tmp_path / ".github" / "skills" / "aiops-delegated-policy"
    skill.mkdir(parents=True)
    shutil.copy(ROOT / ".github" / "skills" / "aiops-delegated-policy" / "SKILL.md", skill)
    stale = directory / "02-REVIEW.md"
    stale.write_text("---\nfiles_reviewed_list:\n  - code.py\nstatus: clean\n---\n")
    run = {"cwd": str(tmp_path), "sessionId": "s1", "agentName": "gsd-code-reviewer", "agentId": "a1"}
    receipt_path = directory / "02-REVIEW-RECEIPT.json"
    hooks.handle("subagentStop", run)  # no recorded start
    hooks.handle("subagentStart", run)
    hooks.handle("subagentStop", run)  # wrote nothing
    assert not receipt_path.exists()
    hooks.handle("subagentStart", run)
    stale.write_text(stale.read_text() + "Reviewed again.\n")
    hooks.handle("subagentStop", {**run, "response": "Reviewed."})  # does not name the report
    assert not receipt_path.exists()
    hooks.handle("subagentStart", run)
    stale.write_text(stale.read_text() + "And again.\n")
    hooks.handle("subagentStop", {**run, "response": "Wrote 02-REVIEW.md"})
    receipt = json.loads(receipt_path.read_text())
    assert receipt["agent_id"] == "a1" and list(receipt["files"]) == ["code.py"]
    # A re-review of another file keeps coverage of the unchanged one.
    (tmp_path / "other.py").write_text("z = 1\n")
    hooks.handle("subagentStart", run)
    stale.write_text("---\nfiles_reviewed_list:\n  - other.py\nstatus: clean\n---\n")
    hooks.handle("subagentStop", {**run, "response": "Wrote 02-REVIEW.md"})
    assert sorted(json.loads(receipt_path.read_text())["files"]) == ["code.py", "other.py"]
    # A file edited while the reviewer ran is not certified.
    hooks.handle("subagentStart", run)
    (tmp_path / "other.py").write_text("z = 2\n")
    stale.write_text("---\nfiles_reviewed_list:\n  - other.py\nstatus: fixed\n---\n")
    hooks.handle("subagentStop", {**run, "response": "Wrote 02-REVIEW.md"})
    assert sorted(json.loads(receipt_path.read_text())["files"]) == ["code.py"]
    # A file deleted before the review and restored during it is not certified either.
    _git(tmp_path, "add", "other.py")
    _git(tmp_path, "commit", "-qm", "chore: other")
    (tmp_path / "other.py").unlink()
    hooks.handle("subagentStart", run)
    (tmp_path / "other.py").write_text("z = 2\n")
    stale.write_text("---\nfiles_reviewed_list:\n  - other.py\nstatus: clean\n---\n")
    hooks.handle("subagentStop", {**run, "response": "Wrote 02-REVIEW.md"})
    assert sorted(json.loads(receipt_path.read_text())["files"]) == ["code.py"]
