"""Repository hygiene: plan and state files must never be tracked, and generated output must stay ignored.

A Terraform plan file is a zip that embeds the prior state, and state stores resource attribute values in plain text,
so plan and state files must stay out of version control. This guard fails closed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

_FORBIDDEN_TRACKED = re.compile(
    r"(^|/)("
    r"tfplan"
    r"|[^/]*\.tfplan"
    r"|[^/]*\.tfstate(\.[^/]*)?"
    r"|\.terraform"
    r")(/|$)"
)

_MUST_BE_IGNORED = (
    "infra/terraform/tfplan",
    "infra/terraform/saved.tfplan",
    "infra/terraform/terraform.tfstate",
    ".test-product-run/pytest/example",
    "other-home/state/inventory-dispatch.lock",
    "registry-home/state/inventory-dispatch.lock",
    ".azure/deployments/example-plan/deployment-plan.md",
)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="module", autouse=True)
def _require_git_checkout() -> None:
    if shutil.which("git") is None or _git("rev-parse", "--is-inside-work-tree").returncode != 0:
        # CI always has a checkout; failing there keeps the guard from being silently skipped.
        if os.environ.get("CI"):
            pytest.fail("the repository hygiene guard needs a git checkout in CI")
        pytest.skip("not a git checkout")


def test_terraform_plan_and_state_files_are_not_tracked() -> None:
    tracked = _git("ls-files", "-z").stdout.split("\0")
    offenders = sorted(path for path in tracked if path and _FORBIDDEN_TRACKED.search(path))
    # Report paths only; plan and state contents must never reach test output.
    assert not offenders, f"plan or state files are tracked: {offenders}"


@pytest.mark.parametrize("path", _MUST_BE_IGNORED)
def test_plan_state_and_generated_paths_are_ignored(path: str) -> None:
    result = _git("check-ignore", "--no-index", "-q", path)
    assert result.returncode == 0, f"{path} is not covered by .gitignore"
