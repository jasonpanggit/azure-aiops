"""Explicit phase-exit check for Phase 03.8 (plan 15 review correction).

Expected-failure reporting keeps ordinary CI green while contracts are red, so a
green run proves nothing about whether the phase is *done*.  Setting
``PHASE_03_8_EXIT=1`` turns every expected failure under ``tests/phase_03_8`` into
a hard failure::

    PHASE_03_8_EXIT=1 pytest tests/phase_03_8        # must exit 0 before Phase 03.8 completes

This module proves the switch in two ways:

* in-process: the imperative helper reports an expected failure when the variable is
  unset and fails hard when it is ``1`` (any other value, including ``true``, leaves
  the default behaviour);
* end-to-end: two real red-contract files are run in a child pytest -- one reported
  through the imperative helper (missing native module) and one through a strict
  ``xfail`` mark (legacy token path) -- with the variable unset (expected failures,
  exit 0) and set (hard failures, non-zero exit).

Nothing here touches the network or a credential.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from .conftest import PHASE_EXIT_ENV, expected_failure, phase_exit_enabled

ROOT = Path(__file__).resolve().parents[2]
IMPERATIVE_FILE = "tests/phase_03_8/test_native_result.py"
STRICT_FILE = "tests/phase_03_8/test_credentials.py"
STRICT_TEST = "test_legacy_gold_grounding_client_has_no_token_parameter"


def _child(target: str, *, exit_check: str | None, extra: tuple[str, ...] = ()) -> tuple[int, dict[str, int]]:
    environment = {
        key: value for key, value in os.environ.items() if key not in {PHASE_EXIT_ENV, "PYTEST_ADDOPTS"}
    }
    source = str(ROOT / "src")
    environment["PYTHONPATH"] = os.pathsep.join(filter(None, [source, environment.get("PYTHONPATH", "")]))
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    if exit_check is not None:
        environment[PHASE_EXIT_ENV] = exit_check
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", "-p", "no:cacheprovider", target, *extra],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    summary = completed.stdout.strip().splitlines()[-1] if completed.stdout.strip() else ""
    counts = {name: int(number) for number, name in re.findall(r"(\d+) (passed|failed|xfailed|error|errors|xpassed)", summary)}
    return completed.returncode, counts


# --------------------------------------------------------------------------- #
# In-process: the helper
# --------------------------------------------------------------------------- #


def test_the_phase_exit_variable_is_off_by_default_and_only_exactly_one_enables_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(PHASE_EXIT_ENV, raising=False)
    assert phase_exit_enabled() is False
    for value in ("", "0", "true", "yes", "2"):
        monkeypatch.setenv(PHASE_EXIT_ENV, value)
        assert phase_exit_enabled() is False, value
    monkeypatch.setenv(PHASE_EXIT_ENV, "1")
    assert phase_exit_enabled() is True


def test_expected_failure_helper_reports_xfail_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PHASE_EXIT_ENV, raising=False)

    with pytest.raises(pytest.xfail.Exception, match="interface missing"):
        expected_failure("Phase 03.8 production interface missing: demo")


def test_expected_failure_helper_fails_hard_under_phase_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PHASE_EXIT_ENV, "1")

    with pytest.raises(pytest.fail.Exception, match="PHASE_03_8_EXIT=1"):
        expected_failure("Phase 03.8 production interface missing: demo")


def test_require_interface_follows_the_same_switch(fakes: object, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fakes.require_interface  # type: ignore[attr-defined]
    monkeypatch.delenv(PHASE_EXIT_ENV, raising=False)
    with pytest.raises(pytest.xfail.Exception):
        helper("fabric.native_iq_client", "NativeFabricIQClient")
    monkeypatch.setenv(PHASE_EXIT_ENV, "1")
    with pytest.raises(pytest.fail.Exception):
        helper("fabric.native_iq_client", "NativeFabricIQClient")


# --------------------------------------------------------------------------- #
# End-to-end: a child pytest over real red contracts
# --------------------------------------------------------------------------- #


def test_default_run_reports_the_imperative_red_contracts_as_expected_failures() -> None:
    code, counts = _child(IMPERATIVE_FILE, exit_check=None)

    assert code == 0, counts
    assert counts.get("xfailed", 0) >= 1
    assert counts.get("failed", 0) == 0 and counts.get("error", 0) + counts.get("errors", 0) == 0


def test_phase_exit_run_fails_the_imperative_red_contracts_hard() -> None:
    code, counts = _child(IMPERATIVE_FILE, exit_check="1")

    assert code != 0, counts
    assert counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0) >= 1
    assert counts.get("xfailed", 0) == 0


def test_default_run_reports_a_strict_xfail_contract_as_an_expected_failure() -> None:
    code, counts = _child(STRICT_FILE, exit_check=None, extra=("-k", STRICT_TEST))

    assert code == 0, counts
    assert counts.get("xfailed", 0) == 1 and counts.get("failed", 0) == 0


def test_phase_exit_run_fails_a_strict_xfail_contract_hard() -> None:
    code, counts = _child(STRICT_FILE, exit_check="1", extra=("-k", STRICT_TEST))

    assert code != 0, counts
    assert counts.get("failed", 0) == 1 and counts.get("xfailed", 0) == 0
