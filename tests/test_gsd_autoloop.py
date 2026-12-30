from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gsd_autoloop", ROOT / "scripts" / "gsd_autoloop.py")
assert SPEC is not None and SPEC.loader is not None
autoloop = importlib.util.module_from_spec(SPEC)
sys.modules["gsd_autoloop"] = autoloop
SPEC.loader.exec_module(autoloop)


def _phase(**overrides):
    phase = {
        "title": "Alpha slice",
        "goal": "Deliver alpha end to end.",
        "approved": True,
        "success_criteria": [
            {"description": "alpha works offline", "verification": "offline"},
            {"description": "alpha works live", "verification": "live", "authorization_reference": "approval record"},
        ],
    }
    phase.update(overrides)
    return phase


def _setup(root):
    planning = root / ".planning"
    (planning / "phases" / "01-foundation").mkdir(parents=True)
    (planning / "ROADMAP.md").write_text(
        "# Roadmap: Test\n\n## Phases\n\n- [ ] **Phase 1: Foundation** - first\n", encoding="utf-8"
    )
    (planning / "config.json").write_text(
        json.dumps({"workflow": autoloop.REQUIRED_WORKFLOW_FLAGS}), encoding="utf-8"
    )
    (planning / "STATE.md").write_text("---\ngsd_state_version: 1.0\nmilestone: v1.0\n---\n# State\n")
    (root / ".github").mkdir()
    (root / ".github" / "gsd-core").symlink_to(ROOT / ".github" / "gsd-core")
    plan = root / "plan.json"
    plan.write_text(json.dumps({"phases": [_phase(), _phase(title="Beta slice", goal="Deliver beta.")]}))
    return plan


def _clean_git(monkeypatch, root, *, dirty=False, fail_status=False):
    def fake_git(path, *args):
        assert path == root
        if args == ("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
            if fail_status:
                raise autoloop.LoopError("git status failed")
            return " M file" if dirty else ""
        if args == ("rev-parse", "--show-toplevel"):
            return str(root)
        if args == ("rev-parse", "--is-inside-work-tree"):
            return "true"
        return "test"

    monkeypatch.setattr(autoloop, "_git", fake_git)


@pytest.fixture
def simulated_safe_seed_for_legacy_tests(monkeypatch):
    # Exercise recovery against disposable fixture projects only, not the production guard.
    monkeypatch.setattr(autoloop, "_require_safe_seeding", lambda: None)


def test_plan_validation_rejects_incomplete_unsafe_or_unapproved_phases():
    assert autoloop.validate_plan({"phases": [_phase()]})[0]["title"] == "Alpha slice"
    for bad in (
        None,
        {"phases": []},
        {"phases": [_phase(title="")]},
        {"phases": [_phase(goal="")]},
        {"phases": [_phase(success_criteria=[])]},
        {"phases": [_phase(success_criteria=["ambiguous"])]},
        {"phases": [_phase(), _phase(title="alpha SLICE")]},
        {"phases": [_phase(approved=False)]},
        {"phases": [_phase(held=True)]},
        {"phases": [_phase(authorization={"live_mutation": True})]},
        {"phases": [_phase(title=f"p{n}") for n in range(autoloop.MAX_PHASES + 1)]},
    ):
        with pytest.raises(autoloop.LoopError):
            autoloop.validate_plan(bad)


def test_offline_and_live_verification_requirements():
    offline = _phase()
    autoloop.validate_plan({"phases": [offline]})
    # Offline-only work must not be forced to invent a live criterion that needs cloud authorization.
    autoloop.validate_plan({"phases": [_phase(success_criteria=[offline["success_criteria"][0]])]})
    assert "[offline] alpha works offline" in autoloop.context_markdown("04", offline, "test")
    live = _phase(success_criteria=[{"description": "live evidence", "verification": "live"}])
    with pytest.raises(autoloop.LoopError, match="authorization reference"):
        autoloop.validate_plan({"phases": [live]})
    live["success_criteria"][0]["authorization_reference"] = "approval record"
    autoloop.validate_plan({"phases": [live]})
    context = autoloop.context_markdown("04", live, "test")
    assert "[live; authorization reference (unverified): approval record] live evidence" in context
    assert "does not grant authorization" in context and "NOT authorized" in context
    assert "Fabric capacity resume or pause requires explicit authorization" in context
    assert "never pause the capacity" in context
    allowed = autoloop.context_markdown(
        "04", _phase(authorization={"live_mutation": True, "notes": "owner approved"}), "test"
    )
    assert "Authorization claimed - owner approved" in allowed
    assert "explicit owner approval for each scoped action" in allowed


def test_replace_goal_preserves_other_phases_and_rejects_conflicts():
    roadmap = (
        "### Phase 2: Alpha\n\n**Goal:** [To be planned]\n**Requirements**: TBD\n\n"
        "### Phase 3: Beta\n\n**Goal:** [To be planned]\n**Requirements**: TBD\n"
    )
    updated = autoloop.replace_goal(roadmap, 3, "Beta", "Ship beta.", ["REQ-9"])
    assert "### Phase 2: Alpha\n\n**Goal:** [To be planned]" in updated
    assert "**Goal:** Ship beta." in updated and "**Requirements**: REQ-9" in updated
    assert autoloop.replace_goal(updated, 3, "Beta", "Ship beta.", ["REQ-9"]) == updated
    with pytest.raises(autoloop.LoopError):
        autoloop.replace_goal(updated, 3, "Beta", "Replace existing goal", [])
    with pytest.raises(autoloop.LoopError):
        autoloop.replace_goal(roadmap, 4, "Missing", "x", [])


def test_preflight_rejects_auto_advance_and_dirty_checkout(tmp_path, monkeypatch):
    _setup(tmp_path)
    _clean_git(monkeypatch, tmp_path)
    report = autoloop.preflight(tmp_path)
    assert report["ok"], report
    assert any("Seeding and autonomous dispatch remain blocked" in warning for warning in report["warnings"])
    config = tmp_path / ".planning" / "config.json"
    config.write_text(json.dumps({"workflow": {**autoloop.REQUIRED_WORKFLOW_FLAGS, "auto_advance": True}}))
    assert any("workflow.auto_advance must be false" in problem for problem in autoloop.preflight(tmp_path)["problems"])
    _clean_git(monkeypatch, tmp_path, dirty=True)
    report = autoloop.preflight(tmp_path)
    assert not report["ok"] and report["dirty"] is True
    assert any("uncommitted" in problem for problem in report["problems"])


def test_preflight_rejects_unsupported_naming(tmp_path, monkeypatch):
    _setup(tmp_path)
    _clean_git(monkeypatch, tmp_path)
    config = tmp_path / ".planning" / "config.json"
    config.write_text(json.dumps({"workflow": autoloop.REQUIRED_WORKFLOW_FLAGS, "phase_naming": "custom"}))
    assert any("phase naming" in problem for problem in autoloop.preflight(tmp_path)["problems"])


def test_preflight_rejects_unvalidated_gsd_version(tmp_path, monkeypatch):
    _setup(tmp_path)
    _clean_git(monkeypatch, tmp_path)
    tools = tmp_path / ".github" / "gsd-core"
    tools.unlink()
    (tools / "bin").mkdir(parents=True)
    (tools / "VERSION").write_text("1.10.0")
    (tools / "bin" / "gsd-tools.cjs").write_text("")
    assert any("expected 1.24.0" in problem for problem in autoloop.preflight(tmp_path)["problems"])


def test_documented_holds_are_parsed_as_negative_evidence_only():
    state = "## Deferred Verification\n| 02 | verification_deferred_human |\n## Other\n| 03 | note |\n"
    assert autoloop._documented_holds(state) == {"2"}


def _manager_phase(number, depends_on, dependencies, *, complete=False):
    return {
        "number": number,
        "depends_on": depends_on,
        "dep_phases": dependencies,
        "context_scope": "complete",
        "implementation_complete": complete,
        "phase_complete": complete,
        "verification_status": "passed" if complete else "missing",
        "verification_stale_check_indeterminate": False,
    }


def test_held_predecessor_blocks_dependent_not_independent():
    manager = {"phases": [
        _manager_phase("1", "Nothing", [], complete=True),
        _manager_phase("2", "Phase 1", ["1"]),
        _manager_phase("3", "Nothing", []),
    ]}
    dependent = autoloop._assess_phase(manager, "2", {"1"})
    assert any("phase 1 has a recorded hold" in item for item in dependent)
    assert autoloop._assess_phase(manager, "3", {"1"}) == []


@pytest.mark.parametrize("reason", ["incomplete", "unverified", "stale"])
def test_incomplete_or_unverified_predecessor_blocks_only_dependents(reason):
    predecessor = _manager_phase("1", "Nothing", [], complete=True)
    if reason == "incomplete":
        predecessor["implementation_complete"] = False
    elif reason == "unverified":
        predecessor["verification_status"] = "human_needed"
    else:
        predecessor["verification_stale_check_indeterminate"] = True
    manager = {"phases": [predecessor, _manager_phase("2", "Phase 1", ["1"]), _manager_phase("3", "Nothing", [])]}
    assert autoloop._assess_phase(manager, "2", set())
    assert autoloop._assess_phase(manager, "3", set()) == []


def test_ambiguous_dependencies_fail_closed():
    manager = {"phases": [_manager_phase("2", "Earlier work may be needed", [])]}
    with pytest.raises(autoloop.LoopError, match="ambiguous dependencies"):
        autoloop._assess_phase(manager, "2", set())


def test_preflight_reports_missing_gates_and_fix_commands(tmp_path, monkeypatch):
    _setup(tmp_path)
    _clean_git(monkeypatch, tmp_path)
    (tmp_path / ".planning" / "config.json").write_text(
        json.dumps({"workflow": {"research": True, "code_review": False, "skip_discuss": True}})
    )
    report = autoloop.preflight(tmp_path)
    assert not report["ok"]
    assert any("workflow.code_review must be true" in problem for problem in report["problems"])
    assert any("config-set workflow.code_review true" in fix for fix in report["fixes"])
    assert any("skip_discuss" in warning for warning in report["warnings"])


def test_invalid_git_repository_and_failed_git_command_fail_closed(tmp_path, monkeypatch):
    _setup(tmp_path)
    report = autoloop.preflight(tmp_path)
    assert not report["ok"] and report["dirty"] is None
    assert any("git" in problem.lower() for problem in report["problems"])
    _clean_git(monkeypatch, tmp_path, fail_status=True)
    report = autoloop.preflight(tmp_path)
    assert not report["ok"] and report["dirty"] is None
    assert any("git status failed" in problem for problem in report["problems"])


def test_git_command_failure_is_not_interpreted_as_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 128, stdout="", stderr="failed"),
    )
    with pytest.raises(autoloop.LoopError, match="git status.*failed"):
        autoloop._git(tmp_path, "status", "--porcelain")
    def missing(*args, **kwargs):
        raise FileNotFoundError("git missing")
    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(autoloop.LoopError, match="git missing"):
        autoloop._git(tmp_path, "status", "--porcelain")


@pytest.mark.parametrize("failure", ["dirty", "git"])
def test_direct_seed_rejects_failed_preflight_before_writing(tmp_path, monkeypatch, failure, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    before = (tmp_path / ".planning" / "ROADMAP.md").read_bytes()
    _clean_git(monkeypatch, tmp_path, dirty=failure == "dirty", fail_status=failure == "git")
    with pytest.raises(autoloop.LoopError, match="preflight failed"):
        autoloop.seed(tmp_path, plan, "test")
    assert (tmp_path / ".planning" / "ROADMAP.md").read_bytes() == before
    assert not (tmp_path / ".planning" / "autoloop").exists()


def test_real_git_checkout_dirty_detection(tmp_path):
    checkout = tmp_path / "checkout"
    subprocess.run(
        ["git", "clone", "--quiet", "--shared", str(ROOT), str(checkout)],
        check=True,
    )
    assert autoloop.preflight(checkout)["dirty"] is False
    (checkout / "untracked-test-file").write_text("dirty\n")
    report = autoloop.preflight(checkout)
    assert report["dirty"] is True and not report["ok"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_seed_exact_selection_recovery_and_context_preservation(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    original_run = autoloop.run_tools
    interrupted = False

    def interrupt_after_creation(*args):
        nonlocal interrupted
        result = original_run(*args)
        if not interrupted:
            interrupted = True
            raise autoloop.LoopError("simulated interruption after phase creation")
        return result

    monkeypatch.setattr(autoloop, "run_tools", interrupt_after_creation)
    with pytest.raises(autoloop.LoopError, match="simulated interruption"):
        autoloop.seed(tmp_path, plan, "unit test")
    _clean_git(monkeypatch, tmp_path, dirty=True)
    with pytest.raises(autoloop.LoopError, match="preflight failed"):
        autoloop.seed(tmp_path, plan, "unit test")
    # Simulate the operator making an authorized clean checkpoint before recovery.
    _clean_git(monkeypatch, tmp_path)
    monkeypatch.setattr(autoloop, "run_tools", original_run)
    result = autoloop.seed(tmp_path, plan, "unit test")
    assert result["created"] == 1
    assert [entry["phase"] for entry in result["phases"]] == ["02", "03"]
    assert "autonomous_args" not in result
    roadmap = (tmp_path / ".planning" / "ROADMAP.md").read_text()
    assert "**Goal:** Deliver alpha end to end." in roadmap and "**Goal:** Deliver beta." in roadmap
    assert len(list((tmp_path / ".planning" / "phases").glob("*autoloop*"))) == 2
    repeated = autoloop.seed(tmp_path, plan, "unit test")
    assert repeated["created"] == 0 and repeated["phases"] == result["phases"]
    state = tmp_path / ".planning" / "STATE.md"
    state.write_text(state.read_text() + "\n| 02 | verification_deferred_human | pending |\n")
    assert autoloop.seed(tmp_path, plan, "unit test")["created"] == 0
    context = tmp_path / result["phases"][0]["directory"] / "02-CONTEXT.md"
    context.write_text("owner context\n")
    with pytest.raises(autoloop.LoopError, match="refusing to overwrite"):
        autoloop.seed(tmp_path, plan, "unit test")
    assert context.read_text() == "owner context\n"


def test_duplicate_existing_phase_is_rejected_without_writing(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    _clean_git(monkeypatch, tmp_path)
    roadmap = tmp_path / ".planning" / "ROADMAP.md"
    roadmap.write_text(roadmap.read_text() + "\n### Phase 4: Alpha slice\n")
    before = roadmap.read_bytes()
    with pytest.raises(autoloop.LoopError, match="existing phase conflicts"):
        autoloop.seed(tmp_path, plan, "unit test")
    assert roadmap.read_bytes() == before
    assert not (tmp_path / ".planning" / "autoloop").exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_noncontiguous_phases_select_only_approved_phases(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    original = autoloop.run_tools
    calls = 0

    def insert_unrelated(*args):
        nonlocal calls
        result = original(*args)
        calls += 1
        if calls == 1:
            original(tmp_path, "phase", "add-batch", "--descriptions", '["Unrelated phase"]')
        return result

    monkeypatch.setattr(autoloop, "run_tools", insert_unrelated)
    result = autoloop.seed(tmp_path, plan, "unit test")
    assert [entry["phase"] for entry in result["phases"]] == ["02", "04"]
    assert "autonomous_args" not in result


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_check_phase_rereads_real_gsd_dependencies_and_holds(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    roadmap = tmp_path / ".planning" / "ROADMAP.md"
    roadmap.write_text(
        roadmap.read_text()
        + "\n### Phase 1: Foundation\n\n**Goal:** Existing work.\n**Depends on:** Nothing\n**Plans:** 0 plans\n"
    )
    _clean_git(monkeypatch, tmp_path)
    result = autoloop.seed(tmp_path, plan, "unit test")
    assert [entry["phase"] for entry in result["phases"]] == ["02", "03"]
    state = tmp_path / ".planning" / "STATE.md"
    state.write_text(state.read_text() + "\n## Deferred Verification\n| 02 | verification_deferred_human |\n")
    dependent = autoloop.check_phase(tmp_path, plan, "unit test", "03")
    assert not dependent["machine_ready"]
    assert any("recorded hold" in item for item in dependent["problems"])
    text = roadmap.read_text()
    before, separator, after = text.partition("### Phase 3:")
    assert separator and "**Depends on:** Phase 2" in after
    roadmap.write_text(before + separator + after.replace("**Depends on:** Phase 2", "**Depends on:** Nothing", 1))
    independent = autoloop.check_phase(tmp_path, plan, "unit test", "03")
    assert not independent["machine_ready"] and independent["manual_checks_required"]
    assert not any("recorded hold" in item for item in independent["problems"])
    config_path = tmp_path / ".planning" / "config.json"
    config = json.loads(config_path.read_text())
    config["workflow"]["verifier"] = False
    config_path.write_text(json.dumps(config))
    with pytest.raises(autoloop.LoopError, match="workflow.verifier must be true"):
        autoloop.check_phase(tmp_path, plan, "unit test", "03")
    config["workflow"]["verifier"] = True
    config_path.write_text(json.dumps(config))
    changed = json.loads(plan.read_text())
    changed["phases"][1]["approved"] = False
    plan.write_text(json.dumps(changed))
    with pytest.raises(autoloop.LoopError, match="approved"):
        autoloop.check_phase(tmp_path, plan, "unit test", "03")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_changed_plan_does_not_duplicate_seeded_title(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    autoloop.seed(tmp_path, plan, "unit test")
    plan.write_text(json.dumps({"phases": [_phase(goal="A different goal.")]}))
    with pytest.raises(autoloop.LoopError, match="existing phase conflicts"):
        autoloop.seed(tmp_path, plan, "unit test")
    assert len(list((tmp_path / ".planning" / "phases").glob("*autoloop*"))) == 2


def test_orphaned_phase_is_preserved_and_not_duplicated(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    _clean_git(monkeypatch, tmp_path)

    def interrupt_with_orphan(root, *args):
        name = json.loads(args[-1])[0]
        marker = name.split()[0]
        orphan = root / ".planning" / "phases" / f"02-{marker}-alpha"
        orphan.mkdir()
        (orphan / ".gitkeep").write_text("")
        raise autoloop.LoopError("interrupted inside GSD")

    monkeypatch.setattr(autoloop, "run_tools", interrupt_with_orphan)
    with pytest.raises(autoloop.LoopError, match="interrupted inside GSD"):
        autoloop.seed(tmp_path, plan, "unit test")
    with pytest.raises(autoloop.LoopError, match="orphaned phase directory"):
        autoloop.seed(tmp_path, plan, "unit test")
    assert len(list((tmp_path / ".planning" / "phases").glob("*autoloop*"))) == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_existing_progress_is_never_reset(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    result = autoloop.seed(tmp_path, plan, "unit test")
    directory = tmp_path / result["phases"][0]["directory"]
    progress = directory / "02-01-PLAN.md"
    progress.write_text("existing work\n")
    with pytest.raises(autoloop.LoopError, match="existing progress"):
        autoloop.seed(tmp_path, plan, "unit test")
    assert progress.read_text() == "existing work\n"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_recorded_phase_identity_cannot_silently_change(tmp_path, monkeypatch, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    roadmap = tmp_path / ".planning" / "ROADMAP.md"
    original = roadmap.read_text()
    result = autoloop.seed(tmp_path, plan, "unit test")
    for entry in result["phases"]:
        shutil.move(tmp_path / entry["directory"], tmp_path / f"preserved-{entry['phase']}")
    roadmap.write_text(original)
    with pytest.raises(autoloop.LoopError, match="identity.*changed or disappeared"):
        autoloop.seed(tmp_path, plan, "unit test")
    assert list((tmp_path / ".planning" / "phases").glob("*autoloop*")) == []


def test_preflight_refuses_auto_advance_that_auto_approves_human_checkpoints(tmp_path, monkeypatch):
    _setup(tmp_path)
    _clean_git(monkeypatch, tmp_path)
    config = tmp_path / ".planning" / "config.json"
    config.write_text(json.dumps({"workflow": {**autoloop.REQUIRED_WORKFLOW_FLAGS, "auto_advance": True}}))
    report = autoloop.preflight(tmp_path)
    assert not report["ok"]
    assert any("auto_advance must be false" in problem for problem in report["problems"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_check_phase_refuses_unsafe_upstream_autonomous_dispatch(tmp_path, monkeypatch, capsys, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    result = autoloop.seed(tmp_path, plan, "unit test")
    config = tmp_path / ".planning" / "config.json"
    config.write_text(json.dumps({"workflow": {**autoloop.REQUIRED_WORKFLOW_FLAGS, "auto_advance": False}}))
    entry = result["phases"][0]
    row = _manager_phase(entry["phase"], "Nothing", [])
    row["name"] = entry["name"]
    monkeypatch.setattr(autoloop, "run_tools", lambda *args: json.dumps({"phases": [row]}))
    report = autoloop.check_phase(tmp_path, plan, "unit test", entry["phase"])
    assert not report["machine_ready"]
    assert any("human checkpoints" in problem for problem in report["problems"])
    assert any("independent code review" in problem for problem in report["problems"])
    monkeypatch.setattr(autoloop, "repo_root", lambda: tmp_path)
    assert autoloop.main(["check-phase", str(plan), "--source", "unit test", "--phase", entry["phase"]]) == 1
    assert json.loads(capsys.readouterr().out)["machine_ready"] is False


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
@pytest.mark.parametrize("interrupted_at", ["roadmap", "context"])
def test_check_phase_rejects_interrupted_seed_after_journaling(tmp_path, monkeypatch, interrupted_at, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    original_write = autoloop._atomic_write

    def interrupted_write(path, text, **kwargs):
        if (interrupted_at == "roadmap" and path.name == "ROADMAP.md") or (
            interrupted_at == "context" and path.name.endswith("-CONTEXT.md")
        ):
            raise autoloop.LoopError("simulated interrupted seed")
        return original_write(path, text, **kwargs)

    monkeypatch.setattr(autoloop, "_atomic_write", interrupted_write)
    with pytest.raises(autoloop.LoopError, match="simulated interrupted seed"):
        autoloop.seed(tmp_path, plan, "unit test")
    journal_path = next((tmp_path / ".planning" / "autoloop" / "seeds").glob("*.json"))
    journal = json.loads(journal_path.read_text())
    entry = next(iter(journal["entries"].values()))
    phase = entry["phase"]
    row = _manager_phase(phase, "Nothing", [])
    row["name"] = entry["name"]
    monkeypatch.setattr(autoloop, "run_tools", lambda *args: json.dumps({"phases": [row]}))
    with pytest.raises(autoloop.LoopError, match="seed incomplete"):
        autoloop.check_phase(tmp_path, plan, "unit test", phase)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
@pytest.mark.parametrize("changed", ["goal", "requirements", "context"])
def test_check_phase_rejects_changes_to_seeded_plan_artifacts(tmp_path, monkeypatch, changed, simulated_safe_seed_for_legacy_tests):
    plan = _setup(tmp_path)
    data = json.loads(plan.read_text())
    data["phases"][0]["requirements"] = ["REQ-1"]
    plan.write_text(json.dumps(data))
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    entry = autoloop.seed(tmp_path, plan, "unit test")["phases"][0]
    if changed == "context":
        context = tmp_path / entry["directory"] / f"{entry['phase']}-CONTEXT.md"
        context.write_text(context.read_text() + "changed\n")
    else:
        roadmap = tmp_path / ".planning" / "ROADMAP.md"
        content = roadmap.read_text()
        original = "Deliver alpha end to end." if changed == "goal" else "REQ-1"
        assert original in content
        roadmap.write_text(content.replace(original, "changed", 1))
    with pytest.raises(autoloop.LoopError, match="seed incomplete or changed"):
        autoloop.check_phase(tmp_path, plan, "unit test", entry["phase"])


def _commit(root: Path, message: str, *paths: str) -> None:
    subprocess.run(["git", "-C", str(root), "add", *paths], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", message],
        check=True,
    )


def _git_run(root: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True)


def _gate_phase(root: Path, *, gate: str = "blocking-human", review: str = "clean") -> Path:
    _setup(root)
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    directory = root / ".planning" / "phases" / "02.1-slice"
    directory.mkdir()
    (directory / "02.1-01-PLAN.md").write_text(f'<task type="checkpoint:human-verify" gate="{gate}">\n')
    _commit(root, "chore: initial", "plan.json")
    _commit(root, "docs(02.1): plan", ".planning")
    (root / "code.py").write_text("x = 1\n")
    _commit(root, "feat(02.1-01): code", "code.py")
    (directory / "02.1-01-SUMMARY.md").write_text(
        "---\nphase: 02.1\nstatus: complete\nkey-files:\n  modified:\n    - code.py\n---\nDone.\n"
    )
    (directory / "02.1-REVIEW.md").write_text(
        "---\nfiles_reviewed_list:\n  - code.py\n"
        f"findings:\n  critical: 0\n  warning: 0\n  info: 1\nstatus: {review}\n---\n"
    )
    if shutil.which("node"):
        autoloop.record_review(root, directory / "02.1-REVIEW.md", "agent-1")
    (directory / "02.1-VERIFICATION.md").write_text("---\nstatus: passed\n---\n")
    _commit(root, "docs(02.1): review", ".planning")
    return directory


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_gates_pass_only_with_protected_checkpoints_review_and_verification(tmp_path):
    directory = _gate_phase(tmp_path)
    (directory / "02.1-01-SUMMARY.md").unlink()
    assert autoloop.check_gates(tmp_path, "2.1", "plan")["passed"]
    (directory / "02.1-01-SUMMARY.md").write_text("Done.\n")
    # GSD reports a verification older than the summaries as stale.
    assert autoloop.check_gates(tmp_path, "2.1", "complete")["problems"] == ["phase verification status is stale"]
    (directory / "02.1-VERIFICATION.md").write_text("---\nstatus: passed\nchecked: again\n---\n")
    _commit(tmp_path, "docs(02.1): verify", ".planning")
    # Commits scoped to other work are not part of this phase.
    (tmp_path / "other.py").write_text("z = 1\n")
    _commit(tmp_path, "fix(260920-abc): quick task", "other.py")
    assert autoloop.check_gates(tmp_path, "2.1", "complete")["problems"] == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        ("auto-mode", "workflow.auto_advance must be false"),
        ("auto-chain", "workflow._auto_chain_active must be false"),
        ("hold", "recorded hold"),
        ("auto-approved", "records an auto-approved checkpoint"),
        ("no-summary", "has no summary"),
        ("halted", "summary status is halted"),
        ("unreviewed-file", "code review skips 1 changed file"),
        ("blocker", "open critical or warning findings"),
        ("no-findings", "records no critical and warning counts"),
        ("partial-counts", "records no critical and warning counts"),
        ("nested-status", "summary records a blocked result"),
        ("review-fix-commit", "code review skips 1 changed file"),
        ("uncommitted-receipt", "commit the review receipt"),
        ("hidden-receipt", "commit the review receipt"),
        ("followed-plan", "code review skips"),
        ("deletion-only", "mandatory code review is missing"),
        ("no-receipt", "no record that a gsd-code-reviewer agent produced"),
        ("edited-review", "code review was edited after the reviewer finished"),
        ("no-review", "mandatory code review is missing"),
        ("skipped-review", "code review status is skipped"),
        ("stale-review", "code review is stale"),
        ("unverified", "verification status is human_needed"),
    ],
)
def test_completion_gate_fails_closed(tmp_path, damage, expected):
    directory = _gate_phase(tmp_path, review="skipped" if damage == "skipped-review" else "clean")
    if damage in {"auto-mode", "auto-chain"}:
        flags = dict(autoloop.REQUIRED_WORKFLOW_FLAGS)
        flags["auto_advance" if damage == "auto-mode" else "_auto_chain_active"] = True
        (tmp_path / ".planning" / "config.json").write_text(json.dumps({"workflow": flags}))
    elif damage == "hold":
        with (tmp_path / ".planning" / "STATE.md").open("a") as state:
            state.write("\n## Explicit Holds\n| 02.1 | owner hold |\n")
    elif damage == "auto-approved":
        (directory / "02.1-01-SUMMARY.md").write_text("⚡ Auto-approved checkpoint\n")
    elif damage == "no-summary":
        (directory / "02.1-01-SUMMARY.md").unlink()
    elif damage == "halted":
        (directory / "02.1-01-SUMMARY.md").write_text("---\nstatus: halted\n---\n")
    elif damage == "nested-status":
        (directory / "02.1-01-SUMMARY.md").write_text(
            "---\ncoverage:\n  - id: live\n    verification:\n      - kind: live\n        status: blocked\n---\n"
        )
    elif damage == "review-fix-commit":
        (tmp_path / "fix.py").write_text("y = 1\n")
        _commit(tmp_path, "fix: review fix without a phase number", "fix.py")
    elif damage == "deletion-only":
        (directory / "02.1-REVIEW.md").unlink()
        (tmp_path / "code.py").unlink()
    elif damage == "uncommitted-receipt":
        autoloop.record_review(tmp_path, directory / "02.1-REVIEW.md", "agent-2")
    elif damage == "hidden-receipt":  # never committed, with a setting that keeps status quiet about it
        _git_run(tmp_path, "rm", "--quiet", "--cached", ".planning/phases/02.1-slice/02.1-REVIEW-RECEIPT.json")
        _git_run(tmp_path, "commit", "--quiet", "-m", "chore: drop receipt")
        _git_run(tmp_path, "config", "status.showUntrackedFiles", "no")
    elif damage == "followed-plan":  # a renumbered single plan, which log.follow reports as never added
        _git_run(tmp_path, "config", "log.follow", "true")
        for kind in ("PLAN", "SUMMARY"):
            (directory / f"02.1-01-{kind}.md").rename(directory / f"02.1-02-{kind}.md")
        _commit(tmp_path, "docs(02.1): renumber", ".planning")
        (tmp_path / "fix.py").write_text("y = 1\n")
        _commit(tmp_path, "fix(02.1): review fix", "fix.py")
    elif damage == "no-receipt":
        (directory / "02.1-REVIEW-RECEIPT.json").unlink()
    elif damage == "edited-review":
        with (directory / "02.1-REVIEW.md").open("a") as review:
            review.write("All resolved.\n")
    elif damage == "unreviewed-file":
        (tmp_path / "new.py").write_text("n = 1\n")
    elif damage in {"blocker", "no-findings", "partial-counts"}:
        review = directory / "02.1-REVIEW.md"
        old, new = {
            "blocker": ("  info: 1\n", "  info: 1\n  blocker: 1\n"),
            "no-findings": ("findings:\n  critical: 0\n  warning: 0\n  info: 1\n", ""),
            "partial-counts": ("  critical: 0\n  warning: 0\n", ""),
        }[damage]
        review.write_text(review.read_text().replace(old, new))
    elif damage == "no-review":
        (directory / "02.1-REVIEW.md").unlink()
    elif damage == "stale-review":
        (tmp_path / "code.py").write_text("x = 2\n")
    elif damage == "unverified":
        (directory / "02.1-VERIFICATION.md").write_text("---\nstatus: human_needed\n---\n")
    result = autoloop.check_gates(tmp_path, "2.1", "complete")
    assert not result["passed"]
    assert any(expected in problem for problem in result["problems"]), result["problems"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_an_unrelated_file_does_not_block_a_committed_completion_mark(tmp_path):
    _gate_phase(tmp_path)
    start = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    with (tmp_path / ".planning" / "ROADMAP.md").open("a") as roadmap:
        roadmap.write("\n- [x] **Phase 2.1: Slice**\n")
    _commit(tmp_path, "docs(02.1): complete", ".planning")
    (tmp_path / "operator-notes.txt").write_text("not this phase's work\n")
    assert autoloop.check_listed(tmp_path, start) == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_plan_gate_rejects_an_auto_approvable_checkpoint(tmp_path):
    directory = _gate_phase(tmp_path, gate="blocking")
    # A halted plan still has checkpoints to run, so its summary must not exempt it.
    (directory / "02.1-01-SUMMARY.md").write_text("---\nstatus: halted\n---\n")
    with (tmp_path / ".planning" / "ROADMAP.md").open("a") as roadmap:
        roadmap.write("\n### Phase 02.1: Slice\n\n**Execution hold:** interactive only.\n")
    result = autoloop.check_gates(tmp_path, "2.1", "plan")
    assert not result["passed"]
    assert any("can be auto-approved" in problem for problem in result["problems"])
    assert any("execution hold" in notice for notice in result["notices"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
@pytest.mark.parametrize("entry_point", ["seed", "seed_locked", "cli"])
def test_unsafe_seed_never_mutates_or_creates_discoverable_phases(tmp_path, monkeypatch, capsys, entry_point):
    plan = _setup(tmp_path)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    _clean_git(monkeypatch, tmp_path)
    planning = tmp_path / ".planning"
    state = planning / "STATE.md"
    state.write_text(state.read_text() + "\n## Explicit Holds\n| 01 | human approval pending |\n")
    (planning / "phases" / "01-foundation" / "01-CONTEXT.md").write_text("existing context\n")

    def snapshot():
        return {
            path.relative_to(planning).as_posix(): path.read_bytes()
            for path in planning.rglob("*") if path.is_file()
        }, sorted(path.relative_to(planning).as_posix() for path in planning.rglob("*") if path.is_dir())

    def discovery():
        manager = json.loads(autoloop.run_tools(tmp_path, "query", "init.manager"))
        return [(p.get("number"), p.get("name")) for p in manager.get("phases", [])]

    before_files, before_phases = snapshot(), discovery()
    if entry_point == "cli":
        monkeypatch.setattr(autoloop, "repo_root", lambda: tmp_path)
        assert autoloop.main(["seed", str(plan), "--source", "unit test"]) == 2
        assert "seed blocked" in capsys.readouterr().err
    else:
        function = autoloop.seed if entry_point == "seed" else autoloop._seed_locked
        with pytest.raises(autoloop.LoopError, match="seed blocked"):
            function(tmp_path, plan, "unit test")
    assert snapshot() == before_files
    assert discovery() == before_phases
