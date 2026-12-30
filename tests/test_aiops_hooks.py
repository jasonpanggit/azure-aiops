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


def _reviewed(root: Path, task: Path, *files: str, depth: str = "standard", status: str = "clean") -> None:
    """A reviewer run over ``files``, receipted by the hooks and committed."""
    run = {"cwd": str(root), "sessionId": "s1", "agentName": "gsd-code-reviewer", "agentId": "a1"}
    hooks.handle("subagentStart", run)
    listed = "".join(f"  - {name}\n" for name in files)
    (task / f"{QUICK}-REVIEW.md").write_text(
        f"---\ndepth: {depth}\nfiles_reviewed_list:\n{listed}"
        f"status: {status}\nfindings:\n  critical: 0\n  warning: 0\n---\n"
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
def test_a_quoted_mention_cannot_hide_a_later_append(tmp_path):
    _quick_project(tmp_path)
    bad = "gsd_run quick-tasks-append --quick-id 261230-nodirectory --task T"
    for command in (
        f'git commit -m "docs: note (gsd-tools quick-tasks-append)" && {bad}',
        f'echo "(gsd_run quick-tasks-append" && {bad}',
        # QUICK passes here, so only matching each call separately catches the second one.
        f'echo "(gsd_run quick-tasks-append --quick-id {QUICK} " && {bad[:-1]}"T"',
        'bash -l -c "true; gsd-tools quick-tasks-append --quick-id 261230-nodirectory"',
    ):
        assert "quick-task review gate" in _decide(tmp_path, _bash(command)), command


@needs_node
def test_a_quick_task_that_changes_only_documentation_needs_no_review(tmp_path):
    _quick_project(tmp_path)
    assert _decide(tmp_path, _append()) == ""
    _commit(tmp_path, f"docs({QUICK}): notes", "docs/notes.md")
    assert _decide(tmp_path, _append()) == ""
    _commit(tmp_path, f"docs({QUICK}): policy", ".github/copilot-instructions.md")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@needs_node
@pytest.mark.parametrize("change", ["added", "edited", "section removed", "file deleted"])
def test_a_document_with_a_sensitive_heading_needs_review(tmp_path, change):
    _quick_project(tmp_path)
    document = tmp_path / "docs" / "live-validation.md"
    document.parent.mkdir()
    sensitive = "# Live validation\n\n## Role assignments\n\ntext\n"
    if change != "added":
        document.write_text(sensitive)
        _git(tmp_path, "add", "docs")
        _git(tmp_path, "commit", "-qm", "docs: base")
        _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    if change == "file deleted":
        document.unlink()
    else:
        document.write_text("# Live validation\n\nnew text\n" if change == "section removed" else sensitive + "more\n")
    _git(tmp_path, "add", "-A", "docs")
    _git(tmp_path, "commit", "-qm", f"docs({QUICK}): change")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@needs_node
def test_a_document_that_is_not_utf_8_is_reviewed_rather_than_stopping_the_gate(tmp_path):
    _quick_project(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_bytes(b"# Notes\n\x92\n")
    _git(tmp_path, "add", "docs")
    _git(tmp_path, "commit", "-qm", f"docs({QUICK}): notes")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@pytest.mark.parametrize(
    ("name", "exempt"),
    [
        ("docs/notes.md", True),
        ("README.md", True),
        ("infra/README.md", True),
        (".github/README.md", False),
        (".agents/skills/x/README.md", False),
        ("skills/operational-context-graph/SKILL.md", False),
        ("docs/pilot/SECURITY.md", False),
        ("docs/runbooks/publication-authority.md", False),
        ("CLAUDE.md", False),
        ("src/agents/prompts/curator.md", False),
        ("docs/decisions/0008-development-environment-operating-rules.md", False),
        ("docs/runbooks/publication-backend-verifier-roles.md", False),
        ("docs/SUBSCRIPTION_ONBOARDING.md", False),
        ("docs/SRE_AGENT_PATCH_EXECUTION.md", False),
        ("docs/PRODUCTION_RUNTIME_ACTIVATION.md", False),
        ("docs/runbooks/publication-backend-preparation.md", False),
    ],
)
def test_only_plain_documentation_is_exempt_from_review(name, exempt):
    assert autoloop._documentation(name) is exempt


def _record_in_state(root: Path, quick_id: str) -> None:
    """A completion row written directly, not through any gsd-tools command."""
    with (root / ".planning" / "STATE.md").open("a") as state:
        state.write(f"\n### Quick Tasks Completed\n\n| {quick_id} | task |\n")


BOUNDARIES = [
    _bash("git push origin HEAD"),
    _bash("git -C . --no-pager push"),
    _bash("if true; then gh pr create --fill; fi"),
    _bash('git -c user.name="a b" push'),
    _bash('git -C "/path with space" push'),
    _bash("git -C My\\ Repo push"),
    _bash('git -C "a\\" b" push'),
    _bash('bash -c "git -C \\"/path with space\\" push"'),
    _bash('bash -c "git -c user.name=\\"a b\\" push"'),
    _bash("git --no-pager \\\n  push origin HEAD"),
    _bash("gh -R owner/repo pr create"),
    _bash("gh pr new --fill"),
    _bash("gh pr --repo owner/repo merge 1"),
    {"toolName": "task_complete", "toolArgs": {"summary": "done"}},
    {"toolName": "create_pull_request", "toolArgs": {"title": "t"}},
]


@needs_node
def test_recorded_completion_is_checked_however_it_was_written(tmp_path):
    task = _quick_project(tmp_path)
    _commit(tmp_path, f"fix({QUICK}): code", "code.py")
    state = tmp_path / ".planning" / "STATE.md"
    before = state.read_text()
    _record_in_state(tmp_path, QUICK)
    for payload in BOUNDARIES:
        assert f"quick task {QUICK}: mandatory code review is missing" in _decide(tmp_path, payload), payload
    state.write_text(before)  # withdrawing the claim always unblocks, so a blocked run can still end
    for payload in BOUNDARIES:
        assert _decide(tmp_path, payload) == "", payload
    _record_in_state(tmp_path, QUICK)
    _git(tmp_path, "add", ".planning/STATE.md")
    _git(tmp_path, "commit", "-qm", f"docs({QUICK}): state")
    _reviewed(tmp_path, task, "code.py")
    (tmp_path / "unrelated.py").write_text("someone else's edit\n")
    for payload in BOUNDARIES:
        assert _decide(tmp_path, payload) == "", payload
    (tmp_path / "code.py").write_text("changed after review\n")
    assert "code review is stale" in _decide(tmp_path, BOUNDARIES[0])


@needs_node
@pytest.mark.parametrize("earlier_review", [None, "issues_found"])
def test_committing_only_the_row_does_not_pass_unreviewed_code(tmp_path, earlier_review):
    task = _quick_project(tmp_path)
    if earlier_review:  # a receipt for a failing review must not narrow what is checked
        _reviewed(tmp_path, task, status=earlier_review)
    (tmp_path / "code.py").write_text("x = 1\n")
    _record_in_state(tmp_path, QUICK)
    _git(tmp_path, "add", ".planning/STATE.md")
    _git(tmp_path, "commit", "-qm", f"docs({QUICK}): state")
    complete = {"toolName": "task_complete", "toolArgs": {}}
    problem = "code review status is issues_found" if earlier_review else "mandatory code review is missing"
    assert problem in _decide(tmp_path, complete)
    # An uncommitted removal does not take the committed claim out of a push.
    state = tmp_path / ".planning" / "STATE.md"
    state.write_text("# State\n")
    assert _decide(tmp_path, complete) == ""
    assert problem in _decide(tmp_path, _bash("git push"))


@needs_node
def test_without_origin_main_a_run_can_still_end_but_not_publish(tmp_path):
    _quick_project(tmp_path)
    _git(tmp_path, "update-ref", "-d", "refs/remotes/origin/main")
    assert _decide(tmp_path, {"toolName": "task_complete", "toolArgs": {}}) == ""
    assert "git fetch origin main" in _decide(tmp_path, _bash("git push"))


@needs_node
def test_a_phase_mark_edited_by_hand_is_checked_at_the_boundary(tmp_path):
    _quick_project(tmp_path)
    (tmp_path / ".planning" / "ROADMAP.md").write_text("- [x] **Phase 2: Slice**\n")
    assert "phase 2:" in _decide(tmp_path, {"toolName": "task_complete", "toolArgs": {}})


@pytest.mark.parametrize(
    ("entry", "broken"),
    [
        ("aiops_hook_launcher.py", "aiops_hooks.py"),
        ("aiops_hook_launcher.py", "gsd_autoloop.py"),
        ("aiops_hooks.py", "gsd_autoloop.py"),
    ],
)
def test_a_gate_that_cannot_run_allows_only_its_own_repair(tmp_path, entry, broken):
    scripts = tmp_path / "scripts"
    shutil.copytree(ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / broken).write_text("def broken(:\n")

    def decide(tool: str, **args: str) -> str:
        payload = {"cwd": str(tmp_path), "toolName": tool, "toolArgs": args}
        return subprocess.run(
            [sys.executable, str(scripts / entry), "preToolUse"],
            input=json.dumps(payload), capture_output=True, text=True, check=True,
        ).stdout

    assert decide("edit", path=str(scripts / broken)) == ""
    assert '"deny"' in decide("create", path=str(scripts / broken))  # it exists
    (scripts / broken).unlink()
    assert decide("create", path=str(scripts / broken)) == ""
    (scripts / broken).write_text("def broken(:\n")
    for tool, args in (
        ("bash", {"command": "git status"}),
        ("task", {"agent_type": "gsd-executor"}),
        ("edit", {"path": str(tmp_path / "other.py")}),
        ("create", {"path": str(scripts / "new.py")}),
        ("task_complete", {}),
    ):
        assert '"deny"' in decide(tool, **args), tool


@needs_node
def test_overlapping_reviewer_runs_each_get_their_receipt(tmp_path):
    task = _quick_project(tmp_path)
    other = tmp_path / ".planning" / "quick" / "261230-zzz-other"
    other.mkdir()
    _commit(tmp_path, f"fix({QUICK}): code", "code.py")
    runs = [
        {"cwd": str(tmp_path), "sessionId": "s1", "agentName": "gsd-code-reviewer", "agentId": agent}
        for agent in ("a1", "a2")
    ]
    reviews = [task / f"{QUICK}-REVIEW.md", other / "261230-zzz-REVIEW.md"]
    for run in runs:
        hooks.handle("subagentStart", run)
    for run, review in zip(runs, reviews, strict=True):
        review.write_text("---\nfiles_reviewed_list:\n  - code.py\nstatus: clean\n---\n")
        hooks.handle("subagentStop", {**run, "response": f"Wrote {review.name}"})
    for run, review in zip(runs, reviews, strict=True):
        receipt = review.with_name(review.name.replace("-REVIEW.md", "-REVIEW-RECEIPT.json"))
        assert json.loads(receipt.read_text())["agent_id"] == run["agentId"]


@needs_node
def test_quoted_text_in_a_search_or_commit_message_is_not_a_call(tmp_path):
    _quick_project(tmp_path)
    _commit(tmp_path, "fix: large", "a.py", "b.py", "c.py", "d.py")
    for command in (
        'grep -rn "quick-batch complete\\|gsd_run quick-tasks-append" .github',
        "rg -n 'foo|gsd-tools quick-tasks-append' docs",
        'git commit -m "fix: gate (gsd-tools quick-tasks-append)"',
        "git commit -m 'fix: gate\n\ngsd-tools quick-tasks-append is checked # here'",
    ):
        assert _decide(tmp_path, _bash(command)) == "", command
    call = "gsd_run quick-tasks-append --task x"
    for command in (
        # Only a plain ``git commit`` is inert: with options before it, the real subcommand can be another.
        f"git -C x\\ commit -c 'alias.z=!true; {call}' z",
        f"git -C \"a\\\" commit x\" -c 'alias.z=!true; {call}' z",
        f"rg --p''re ./x foo; {call}",
        f"git commit -m 'a\nb'\n{call}",
        f'grep "x" . ; {call}',
        f'echo a && {call}',
        f'echo "\'$x" ; {call} "\'"',
        f"rg x # it's\n{call} # '",
        f'echo "$({call})"',
        f"echo x | sh -c 'true; {call}'",
    ):
        assert "/gsd-quick" in _decide(tmp_path, _bash(command)), command


@needs_node
def test_a_quick_task_without_files_of_its_own_cannot_pass_over_unmerged_phase_code(tmp_path):
    _quick_project(tmp_path)
    _commit(tmp_path, "fix(03.7): code", "code.py")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())
    # A commit without a scope is not the task's own, so it must not end the check of the phase's code.
    _commit(tmp_path, "chore: note", "docs/notes.md")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@needs_node
def test_an_unscoped_commit_does_not_hide_the_task_s_uncommitted_code(tmp_path):
    task = _quick_project(tmp_path)
    _commit(tmp_path, "chore: unrelated", "tool.py")
    _reviewed(tmp_path, task, "tool.py")
    (tmp_path / "code.py").write_text("x = 1\n")
    _record_in_state(tmp_path, QUICK)
    _git(tmp_path, "add", ".planning/STATE.md")
    _git(tmp_path, "commit", "-qm", f"docs({QUICK}): state")
    assert f"quick task {QUICK}:" in _decide(tmp_path, {"toolName": "task_complete", "toolArgs": {}})


@needs_node
@pytest.mark.parametrize("sides", [1, 2])  # two sides make an octopus merge
def test_code_added_by_a_merge_commit_needs_review(tmp_path, sides):
    _quick_project(tmp_path)
    _merge_docs_branches(tmp_path, sides)
    _commit(tmp_path, f"fix({QUICK}): merge", "code.py")
    assert "mandatory code review is missing" in _decide(tmp_path, _append())


@needs_node
def test_an_octopus_merge_of_documentation_needs_no_review(tmp_path):
    _quick_project(tmp_path)
    _merge_docs_branches(tmp_path, 2)
    _git(tmp_path, "commit", "-qm", f"docs({QUICK}): merge")
    assert _decide(tmp_path, _append()) == ""


def _merge_docs_branches(root: Path, sides: int) -> None:
    """Start an uncommitted merge of ``sides`` documentation branches into a diverged branch."""
    for index in range(sides):
        _git(root, "checkout", "-qb", f"side{index}", "origin/main")
        _commit(root, "docs: side", f"docs/side{index}.md")
    _git(root, "checkout", "-qb", "work", "origin/main")
    _commit(root, "docs: work", "docs/work.md")
    _git(root, "merge", "-q", "--no-ff", "--no-commit", *[f"side{index}" for index in range(sides)])


@needs_node
def test_signature_output_is_not_read_as_a_file(tmp_path):
    _quick_project(tmp_path)

    def out(*args: str, text: str | None = None) -> str:
        command = ["git", "-C", str(tmp_path), *args]
        return subprocess.run(command, input=text, check=True, capture_output=True, text=True).stdout.strip()

    tree, parent = out("rev-parse", "HEAD^{tree}"), out("rev-parse", "HEAD")
    who = "t <t@example.invalid> 1 +0000"
    body = (
        f"tree {tree}\nparent {parent}\nauthor {who}\ncommitter {who}\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n\nsigned\n"
    )
    out("reset", "-q", "--hard", out("hash-object", "-t", "commit", "-w", "--stdin", text=body))
    out("update-ref", "refs/remotes/origin/main", "HEAD")
    out("config", "log.showSignature", "true")
    out("config", "gpg.program", "/bin/ls")  # fails on stderr, which git relays as signature output
    _commit(tmp_path, f"docs({QUICK}): note", "docs/note.md")
    assert _decide(tmp_path, _append()) == ""


@needs_node
def test_a_merge_setting_does_not_empty_the_trivial_change_limit(tmp_path):
    _quick_project(tmp_path)
    _git(tmp_path, "checkout", "-qb", "side")
    _commit(tmp_path, "fix: four", "a.py", "b.py", "c.py", "d.py")
    _git(tmp_path, "checkout", "-qb", "work", "origin/main")
    _git(tmp_path, "merge", "-q", "--no-ff", "side")
    _git(tmp_path, "config", "log.diffMerges", "off")
    assert "/gsd-quick" in _decide(tmp_path, _append('--task "Title"'))


@needs_node
@pytest.mark.parametrize("left_out", ["code.py", "new.py"])  # a tracked fix, and a file never added
def test_publishing_needs_the_reviewed_contents_to_be_committed(tmp_path, left_out):
    task = _quick_project(tmp_path)
    _commit(tmp_path, f"fix({QUICK}): code", "code.py")
    (tmp_path / left_out).write_text("reviewed, then left out of the commit\n")
    _reviewed(tmp_path, task, *{"code.py", left_out})
    _record_in_state(tmp_path, QUICK)
    _git(tmp_path, "add", ".planning/STATE.md")
    _git(tmp_path, "commit", "-qm", f"docs({QUICK}): state")
    assert f"commit before publishing: {left_out}" in _decide(tmp_path, _bash("git push"))
    assert _decide(tmp_path, {"toolName": "task_complete", "toolArgs": {}}) == ""
    _git(tmp_path, "add", left_out)
    _git(tmp_path, "commit", "-qm", f"fix({QUICK}): reviewed")
    assert _decide(tmp_path, _bash("git push")) == ""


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
