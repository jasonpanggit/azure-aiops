from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.assert_expected_pytest_failures import ExpectedPytestFailure

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/assert_expected_pytest_failures.py"
REASON = "WAVE0_RED: example not implemented"


def _run_gate(tmp_path: Path, source: str, *nodes: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "test_sample.py").write_text(source)
    command = [sys.executable, str(SCRIPT)]
    for node in nodes:
        command.extend(["--case", f"test_sample.py::{node}::{REASON}"])
    return subprocess.run(
        command,
        cwd=tmp_path,
        env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_case_parser_preserves_class_and_parameter_node():
    case = ExpectedPytestFailure.parse("tests/test_x.py::TestX::test_y[a]::reason")
    assert case.node == "tests/test_x.py::TestX::test_y[a]"
    assert case.reason == "reason"
    with pytest.raises(ValueError):
        ExpectedPytestFailure.parse("tests/test_x.py::")


def test_gate_accepts_exact_failures_in_separate_pytest_runs(tmp_path):
    source = f"""
import pytest
REASON = {REASON!r}
def test_one():
    pytest.fail(REASON)
def test_two():
    assert False, REASON
"""
    result = _run_gate(tmp_path, source, "test_one", "test_two")
    assert result.returncode == 0, result.stderr
    assert "Verified 2 expected pytest failure(s)" in result.stdout


@pytest.mark.parametrize(
    "source,node",
    [
        ("def test_one():\n    pass\n", "test_one"),
        ("def test_one():\n    assert False, 'wrong reason'\n", "test_one"),
        (f"def test_one():\n    print({REASON!r})\n    assert False\n", "test_one"),
        (
            (
                f"import pytest\nREASON = {REASON!r}\n"
                "def test_one():\n    print(REASON)\n    pytest.fail(REASON)\n"
            ),
            "test_one",
        ),
        (
            (
                f"import pytest\n@pytest.fixture\ndef broken():\n    pytest.fail({REASON!r})\n"
                "def test_one(broken):\n    pass\n"
            ),
            "test_one",
        ),
        ("def test_other():\n    pass\n", "test_missing"),
        ("def test_one(:\n    pass\n", "test_one"),
    ],
)
def test_gate_rejects_success_wrong_reason_and_pytest_errors(tmp_path, source, node):
    result = _run_gate(tmp_path, source, node)
    assert result.returncode == 1
    assert "expected one test failure" in result.stderr


def test_gate_checks_every_case_even_after_a_failure(tmp_path):
    source = f"""
import pytest
from pathlib import Path
REASON = {REASON!r}
def test_one():
    pass
def test_two():
    Path("second-case-ran").write_text("yes")
    pytest.fail(REASON)
"""
    result = _run_gate(tmp_path, source, "test_one", "test_two")
    assert result.returncode == 1
    assert "test_one" in result.stderr
    assert "test_two" not in result.stderr
    assert (tmp_path / "second-case-ran").read_text() == "yes"
