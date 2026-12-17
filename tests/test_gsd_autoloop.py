from __future__ import annotations

import importlib.util
import json
import shutil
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
        "success_criteria": ["alpha works live"],
    }
    phase.update(overrides)
    return phase


def test_plan_validation_rejects_incomplete_or_unsafe_phases():
    validate = autoloop.validate_plan
    assert validate({"phases": [_phase()]})[0]["title"] == "Alpha slice"
    for bad in (
        None,
        {"phases": []},
        {"phases": [_phase(title="")]},
        {"phases": [_phase(goal="")]},
        {"phases": [_phase(success_criteria=[])]},
        {"phases": [_phase(success_criteria=[" "])]},
        {"phases": [_phase(), _phase(title="alpha SLICE")]},
        {"phases": [_phase(authorization={"live_mutation": True})]},
        {"phases": [_phase(title=f"p{n}") for n in range(autoloop.MAX_PHASES + 1)]},
    ):
        with pytest.raises(autoloop.LoopError):
            validate(bad)


def test_context_defaults_to_no_live_mutation_and_records_authorization():
    plain = autoloop.context_markdown("04", _phase(), "test")
    assert "**Status:** Ready for planning" in plain
    assert "NOT authorized" in plain
    assert "- alpha works live" in plain
    allowed = autoloop.context_markdown(
        "04", _phase(authorization={"live_mutation": True, "notes": "owner approved 2026-12-17"}), "test"
    )
    assert "AUTHORIZED - owner approved 2026-12-17" in allowed


def test_replace_goal_only_touches_its_own_phase():
    roadmap = (
        "### Phase 2: Alpha\n\n**Goal:** [To be planned]\n**Requirements**: TBD\n\n"
        "### Phase 3: Beta\n\n**Goal:** [To be planned]\n**Requirements**: TBD\n"
    )
    updated = autoloop.replace_goal(roadmap, 3, "Beta", "Ship beta.", ["REQ-9"])
    assert "### Phase 2: Alpha\n\n**Goal:** [To be planned]" in updated
    assert "**Goal:** Ship beta." in updated and "**Requirements**: REQ-9" in updated
    with pytest.raises(autoloop.LoopError):
        autoloop.replace_goal(roadmap, 4, "Missing", "x", [])


def test_preflight_reports_missing_gates_and_fix_commands(tmp_path):
    planning = tmp_path / ".planning"
    planning.mkdir()
    (planning / "ROADMAP.md").write_text("# Roadmap\n", encoding="utf-8")
    (planning / "STATE.md").write_text("# State\n", encoding="utf-8")
    (planning / "config.json").write_text(
        json.dumps({"workflow": {"research": True, "code_review": False, "skip_discuss": True}}), encoding="utf-8"
    )
    report = autoloop.preflight(tmp_path)
    assert report["ok"] is False
    assert any("workflow.code_review must be true" in problem for problem in report["problems"])
    assert any("config-set workflow.code_review true" in fix for fix in report["fixes"])
    assert any("skip_discuss" in warning for warning in report["warnings"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for gsd-tools")
def test_seed_creates_phases_goals_and_context_that_skips_discuss(tmp_path):
    planning = tmp_path / ".planning"
    (planning / "phases" / "01-foundation").mkdir(parents=True)
    (planning / "ROADMAP.md").write_text(
        "# Roadmap: Test\n\n## Phases\n\n- [ ] **Phase 1: Foundation** - first\n", encoding="utf-8"
    )
    (planning / "config.json").write_text("{}", encoding="utf-8")
    (planning / "STATE.md").write_text("---\ngsd_state_version: 1.0\nmilestone: v1.0\n---\n# State\n", encoding="utf-8")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "gsd-core").symlink_to(ROOT / ".github" / "gsd-core")
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "phases": [
                    _phase(requirements=["REQ-1"], decisions=["use the read port"]),
                    _phase(title="Beta slice", goal="Deliver beta."),
                ]
            }
        ),
        encoding="utf-8",
    )

    result = autoloop.seed(tmp_path, plan, "unit test")

    assert result["created"] == 2
    assert result["autonomous_args"] == "--from 02 --to 03"
    roadmap = (planning / "ROADMAP.md").read_text(encoding="utf-8")
    assert "**Goal:** Deliver alpha end to end." in roadmap and "**Goal:** Deliver beta." in roadmap
    assert "[To be planned]" not in roadmap and "**Requirements**: REQ-1" in roadmap
    context = (tmp_path / result["phases"][0]["directory"] / "02-CONTEXT.md").read_text(encoding="utf-8")
    assert "use the read port" in context and "Ready for planning" in context
