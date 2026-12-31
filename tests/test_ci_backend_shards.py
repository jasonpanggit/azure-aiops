"""Exercise the real opt-in pytest shard hooks in isolated subprocesses."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def suite(tmp_path):
    (tmp_path / "conftest.py").write_text((ROOT / "tests/conftest.py").read_text())
    (tmp_path / "test_cases.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', range(11))\n"
        "def test_case(value):\n"
        "    assert value != 7\n"
    )
    return tmp_path


def _run(suite, *args):
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", *args],
        cwd=suite, capture_output=True, text=True, timeout=30, check=False,
        env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
    )


def _cases(result):
    return [
        line for line in result.stdout.splitlines()
        if line.startswith("test_cases.py::")
    ]


def test_shards_cover_every_case_exactly_once_and_preserve_order(suite):
    baseline = _run(suite, "--collect-only")
    assert baseline.returncode == 0, baseline.stderr
    expected = _cases(baseline)
    assert len(expected) == 11
    collected = []
    for index in range(4):
        result = _run(
            suite, "--collect-only", "--ci-shard-index", str(index),
            "--ci-shard-count", "4",
        )
        assert result.returncode == 0, result.stderr
        cases = _cases(result)
        assert cases == expected[index::4]
        collected.extend(cases)
    assert sorted(collected) == sorted(expected)
    assert len(set(collected)) == len(expected)


@pytest.mark.parametrize("args", [
    ["--ci-shard-index", "0"],
    ["--ci-shard-count", "4"],
    ["--ci-shard-index", "-1", "--ci-shard-count", "4"],
    ["--ci-shard-index", "4", "--ci-shard-count", "4"],
    ["--ci-shard-index", "0", "--ci-shard-count", "0"],
])
def test_invalid_shard_settings_fail_before_tests(suite, args):
    result = _run(suite, *args)
    assert result.returncode == 4
    assert "must both be provided" in result.stderr
    assert "passed" not in result.stdout


def test_selected_failure_propagates_and_junit_is_written(suite):
    result = _run(
        suite, "--ci-shard-index", "3", "--ci-shard-count", "4",
        "--junitxml=results.xml",
    )
    assert result.returncode == 1
    assert "test_case[7]" in result.stdout
    assert (suite / "results.xml").is_file()


def test_unsharded_default_still_runs_the_whole_suite(suite):
    result = _run(suite)
    assert result.returncode == 1
    assert "1 failed, 10 passed" in result.stdout


def test_workflow_preserves_fail_closed_required_backend_gate():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs = workflow["jobs"]
    tests = jobs["backend-tests"]
    assert tests["strategy"]["matrix"]["shard"] == [*range(12), "dedicated"]
    assert tests["strategy"]["fail-fast"] is False
    command = next(step["run"] for step in tests["steps"] if step.get("name") == "Run backend shard")
    assert "--durations=30" in command and "--junitxml=" in command
    gate = jobs["backend"]
    assert gate["if"] == "always()"
    assert gate["needs"] == "backend-tests"
    assert gate["steps"][0]["env"]["SHARD_RESULT"] == "${{ needs.backend-tests.result }}"
    assert gate["steps"][0]["run"] == 'test "$SHARD_RESULT" = success'
    assert not tests.get("continue-on-error", False)


def test_matrix_entries_run_every_case_exactly_once(suite, tmp_path_factory):
    """Run the workflow's own script with a recording ``python``, then collect with what it passed."""
    with (suite / "test_cases.py").open("a") as cases:
        # More cases than shards, so that no shard is legitimately empty.
        cases.write(
            "@pytest.mark.parametrize('value', range(20))\ndef test_more(value):\n    pass\n"
            "@pytest.mark.ci_dedicated\ndef test_heavy():\n    pass\n"
        )
    tests = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["backend-tests"]
    script = next(step["run"] for step in tests["steps"] if step.get("name") == "Run backend shard")
    fake = tmp_path_factory.mktemp("fake")
    (fake / "python").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (fake / "python").chmod(0o755)
    expected = _cases(_run(suite, "--collect-only"))
    collected = {}
    for entry in tests["strategy"]["matrix"]["shard"]:
        recorded = subprocess.run(
            ["bash", "-e", "-c", script.replace("${{ matrix.shard }}", str(entry))],
            capture_output=True, text=True, check=True,
            env={**os.environ, "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"},
        ).stdout.splitlines()
        assert recorded[:2] == ["-m", "pytest"]
        selection = [arg for arg in recorded[2:] if not arg.startswith(("--junitxml", "--durations")) and arg != "-v"]
        result = _run(suite, "--collect-only", *selection)
        assert result.returncode == 0, f"{entry}: {result.stdout}{result.stderr}"
        collected[entry] = _cases(result)
    assert collected["dedicated"] == ["test_cases.py::test_heavy"]
    every = [case for cases in collected.values() for case in cases]
    assert sorted(every) == sorted(expected) and len(every) == len(set(every))


@pytest.mark.parametrize("name", [
    "tests/test_exposure_history_slim.py::test_slim_path_peak_memory_is_a_small_fraction_of_legacy",
    "tests/test_exposure_history_streaming.py::test_temporal_history_load_peak_memory_is_a_fraction_of_the_full_read",
])
def test_the_memory_tests_run_in_the_dedicated_entry(name):
    path, function = name.split("::")
    assert f"@pytest.mark.ci_dedicated\ndef {function}(" in (ROOT / path).read_text()


@pytest.mark.parametrize("status", ["success", "failure", "cancelled", "skipped"])
def test_backend_gate_only_accepts_success(status):
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    command = workflow["jobs"]["backend"]["steps"][0]["run"]
    result = subprocess.run(
        ["bash", "-c", command], env={**os.environ, "SHARD_RESULT": status},
        capture_output=True, check=False,
    )
    assert (result.returncode == 0) is (status == "success")
