"""CI narrows a run only when a change is confined to the web app or documentation."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import ci_scope

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo(tmp_path):
    tests = tmp_path / "tests"
    (tests / "nested").mkdir(parents=True)
    (tests / "test_web_contract.py").write_text('PAGE = ROOT / "web" / "src"\n')
    (tests / "nested/test_runbook.py").write_text('TEXT = "docs/runbooks/a.md"\n')
    (tests / "test_backend.py").write_text("def test_it(): pass\n")
    (tests / "test_identifying_values_guard.py").write_text("def test_it(): pass\n")
    return tmp_path


def test_web_change_runs_the_web_job_and_the_tests_that_read_web(repo):
    tests, frontend = ci_scope.select(["web/src/app/page.tsx"], repo)
    assert tests == ["tests/test_identifying_values_guard.py", "tests/test_web_contract.py"]
    assert frontend


def test_documentation_change_skips_the_web_job(repo):
    tests, frontend = ci_scope.select(["docs/runbooks/a.md", ".planning/STATE.md"], repo)
    assert tests == ["tests/nested/test_runbook.py", "tests/test_identifying_values_guard.py"]
    assert not frontend


def test_a_script_that_reads_an_area_brings_its_tests(repo):
    (repo / "scripts").mkdir()
    (repo / "scripts/check_parity.py").write_text('RUNBOOK = ROOT / "docs" / "a.md"\n')
    (repo / "tests/test_parity.py").write_text("from scripts import check_parity\n")
    tests, _ = ci_scope.select(["docs/a.md"], repo)
    assert "tests/test_parity.py" in tests
    # The real runbook is read by a validator that only this test imports.
    real, _ = ci_scope.select(["docs/runbooks/copilot-orchestration-rollout.md"])
    assert "tests/test_specialist_manifest_packaging.py" in real


@pytest.mark.parametrize("path", ["AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md"])
def test_instruction_markdown_runs_only_the_tests_that_read_it(repo, path):
    (repo / "tests/test_policy.py").write_text('POLICY = ROOT / ".github"\n')
    tests, frontend = ci_scope.select([path], repo)
    assert tests == ["tests/test_identifying_values_guard.py", "tests/test_policy.py"]
    assert not frontend


@pytest.mark.parametrize("changed", [
    [], ["src/api/app.py"], ["web/src/a.tsx", "src/api/app.py"], [".github/workflows/ci.yml"],
    [".github/hooks/aiops-gates.json"], ["docs/build.py"], ["pyproject.toml"], ["infra/terraform/main.tf"],
])
def test_anything_else_runs_everything(repo, changed):
    assert ci_scope.select(changed, repo) == ([], True)


def test_the_repository_wide_tests_exist():
    missing = [name for name in ci_scope.REPOSITORY_WIDE_TESTS if not (ROOT / name).is_file()]
    assert not missing


@pytest.mark.parametrize("shard", [0, "dedicated"])
def test_shards_run_only_the_selected_files(tmp_path, shard):
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    script = next(
        step["run"] for step in workflow["jobs"]["backend-tests"]["steps"]
        if step.get("name") == "Run backend shard"
    )
    (tmp_path / "python").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (tmp_path / "python").chmod(0o755)
    output = subprocess.run(
        ["bash", "-e", "-c", script.replace("${{ matrix.shard }}", str(shard))],
        capture_output=True, text=True, check=True,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "CI_TEST_FILES": "tests/a.py tests/b.py"},
    ).stdout.splitlines()
    if shard == "dedicated":
        assert output == ["No backend source changed."]
    else:
        assert output[-2:] == ["tests/a.py", "tests/b.py"]


def test_a_failed_scope_step_cannot_skip_the_required_jobs():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    # A skipped job satisfies a required check, so the web job runs unless told not to.
    assert jobs["frontend"]["if"] == "${{ !cancelled() && needs.changes.outputs.frontend != 'false' }}"
    assert jobs["backend-tests"]["needs"] == "changes"
    assert jobs["backend"]["needs"] == "backend-tests"
