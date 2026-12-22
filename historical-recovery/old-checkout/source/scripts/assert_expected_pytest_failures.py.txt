"""Verify that selected pytest cases fail for their specified contract reasons."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class ExpectedPytestFailure:
    """A pytest node and the exact failure reason it must emit."""

    node: str
    reason: str

    @classmethod
    def parse(cls, value: str) -> ExpectedPytestFailure:
        """Parse a NODE::REASON argument without splitting the pytest node ID."""
        node, separator, reason = value.rpartition("::")
        if not separator or "::" not in node or not node.strip() or not reason.strip():
            raise ValueError(f"Expected NODE::REASON, got {value!r}")
        return cls(node=node, reason=reason)


def assert_expected_pytest_failures(cases: Sequence[ExpectedPytestFailure]) -> None:
    """Run each case separately and reject anything except its intended failure."""
    if not cases:
        raise ValueError("At least one expected failure is required")

    failures: list[str] = []
    for case in cases:
        env = os.environ.copy()
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-vv",
                "--tb=short",
                "-r",
                "N",
                case.node,
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        output = result.stdout + result.stderr
        expected_failure = re.search(
            rf"(?m)^E\s+(?:Failed|AssertionError): {re.escape(case.reason)}\s*$",
            output,
        )
        selected_node = re.search(
            rf"(?m)^{re.escape(case.node)} FAILED(?:\s|$)", output
        )
        one_failed = re.search(
            r"(?m)^=+ 1 failed(?:, \d+ warnings?)? in \S+ =+$", output
        )
        if (
            result.returncode != 1
            or output.count(case.reason) != 1
            or expected_failure is None
            or selected_node is None
            or one_failed is None
            or re.search(r"\bERROR\b", output)
        ):
            failures.append(
                f"{case.node}: expected one test failure with the specified reason "
                f"(interpreter {sys.executable}, pytest exit {result.returncode})\n{output}"
            )

    if failures:
        raise AssertionError("\n".join(failures))


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line expected-failure gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", required=True, metavar="NODE::REASON")
    args = parser.parse_args(argv)
    try:
        cases = [ExpectedPytestFailure.parse(value) for value in args.case]
        assert_expected_pytest_failures(cases)
    except (ValueError, AssertionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Verified {len(cases)} expected pytest failure(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
