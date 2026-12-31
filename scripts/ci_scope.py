"""Choose what a pull request's CI run needs from the files it changed.

Reads changed paths on stdin and writes GitHub step outputs. ``tests`` lists the
backend test files to run, and is empty when the whole suite is needed.
``frontend`` says whether the web job is needed.

Only changes confined to ``web/``, ``docs/``, ``.planning/``, the root README or
agent instruction Markdown are narrowed, to the tests that name the changed area
plus the repository-wide scanners. Pushes to ``main`` do not use this and run
everything.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_AREA_REFERENCES = {
    "web": re.compile(r"""["']web["'/]|\bweb/"""),
    "docs": re.compile(r"""["']docs["'/]|\bdocs/|\.planning|README"""),
    "instructions": re.compile(r"\.github|AGENTS|CLAUDE|copilot-instructions"),
}
# These read every tracked file or hold the merge gates, so no path check may skip them.
REPOSITORY_WIDE_TESTS = (
    "tests/test_copilot_evidence_separation.py",
    "tests/test_global_namespace_placeholders.py",
    "tests/test_identifying_values_guard.py",
    "tests/test_phase_completion_gate.py",
    "tests/test_repository_hygiene.py",
    "tests/test_terraform_local_state.py",
)


def _area(path: str) -> str | None:
    if path.endswith(".py"):
        return None
    if path.startswith("web/"):
        return "web"
    if path.startswith(("docs/", ".planning/")) or path == "README.md":
        return "docs"
    # Workflows, hooks and other non-Markdown files under .github still run everything.
    if path in ("AGENTS.md", "CLAUDE.md") or (path.startswith(".github/") and path.endswith(".md")):
        return "instructions"
    return None


def _readers(root: Path, areas: set[str]) -> list[re.Pattern[str]]:
    """Names of repository scripts that read an area, so a test can reach it through them."""
    names = []
    for directory in ("scripts", "infra/scripts"):
        for script in (root / directory).glob("*"):
            if script.suffix not in {".py", ".sh"} or script.name == Path(__file__).name:
                continue
            text = script.read_text(encoding="utf-8")
            if any(_AREA_REFERENCES[area].search(text) for area in areas):
                names.append(script.stem if script.suffix == ".py" else script.name)
    return [re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])") for name in names]


def select(changed: Iterable[str], root: Path = ROOT) -> tuple[list[str], bool]:
    """Return the test files to run (empty for all) and whether to run the web job."""
    areas = {_area(path) for path in changed if path}
    if not areas or None in areas:
        return [], True
    selected = {name for name in REPOSITORY_WIDE_TESTS if (root / name).is_file()}
    patterns = [_AREA_REFERENCES[area] for area in areas] + _readers(root, areas)
    for test in root.glob("tests/**/test_*.py"):
        text = test.read_text(encoding="utf-8")
        if any(pattern.search(text) for pattern in patterns):
            selected.add(test.relative_to(root).as_posix())
    return sorted(selected), "web" in areas


def main() -> int:
    tests, frontend = select(sys.stdin.read().splitlines())
    print(f"tests={' '.join(tests)}")
    print(f"frontend={str(frontend).lower()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
