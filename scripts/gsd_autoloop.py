#!/usr/bin/env python3
"""Deterministic helpers for the autonomous GSD development loop.

The loop itself is driven by the ``aiops-autoloop`` skill. This script owns the
two steps that must not be left to free-form prose:

* ``preflight`` checks that the GSD installation and ``.planning/config.json``
  have the review/verify gates the loop relies on, and prints any fixes as
  ``gsd-tools config-set`` commands. It never edits configuration.
* ``seed`` turns a reviewed phase plan (JSON) into real GSD phases: it calls
  ``gsd-tools phase add-batch``, fills each phase's Goal in ROADMAP.md and writes
  a ready-for-planning ``CONTEXT.md`` so ``gsd-autonomous`` skips its discuss
  step. It prints the ``gsd-autonomous`` arguments to run next.

Nothing here talks to Azure or runs a phase.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_PHASES = 12
REQUIRED_WORKFLOW_FLAGS = {
    "research": True,
    "plan_check": True,
    "verifier": True,
    "nyquist_validation": True,
    "code_review": True,
    "auto_advance": True,
    "security_enforcement": True,
}


class LoopError(Exception):
    """A deterministic precondition or input failure."""


def repo_root(start: Path | None = None) -> Path:
    path = (start or Path.cwd()).resolve()
    for candidate in (path, *path.parents):
        if (candidate / ".planning").is_dir():
            return candidate
    raise LoopError("no .planning/ directory found; run from the project root")


def gsd_tools(root: Path) -> list[str]:
    node = shutil.which("node")
    if node is None:
        raise LoopError("node is required to run gsd-tools")
    tools = root / ".github" / "gsd-core" / "bin" / "gsd-tools.cjs"
    if not tools.is_file():
        raise LoopError(f"gsd-tools not found at {tools}")
    return [node, str(tools)]


def run_tools(root: Path, *args: str) -> str:
    completed = subprocess.run(
        [*gsd_tools(root), *args, "--project-dir", str(root)],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        raise LoopError(f"gsd-tools {' '.join(args[:2])} failed: {detail[-1] if detail else 'no output'}")
    return completed.stdout


def parse_json_output(text: str) -> Any:
    start = text.find("{")
    if start < 0:
        raise LoopError("gsd-tools returned no JSON")
    return json.loads(text[start:])


def preflight(root: Path) -> dict[str, Any]:
    problems: list[str] = []
    warnings: list[str] = []
    fixes: list[str] = []

    version_file = root / ".github" / "gsd-core" / "VERSION"
    version = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else None
    if version is None:
        problems.append("GSD is not installed (.github/gsd-core/VERSION missing)")

    config_path = root / ".planning" / "config.json"
    config: dict[str, Any] = {}
    if config_path.is_file():
        config = json.loads(config_path.read_text(encoding="utf-8"))
    else:
        problems.append(".planning/config.json is missing")
    workflow = config.get("workflow") or {}
    for flag, wanted in REQUIRED_WORKFLOW_FLAGS.items():
        if workflow.get(flag) is not wanted:
            problems.append(f"workflow.{flag} must be {str(wanted).lower()}")
            fixes.append(f"node .github/gsd-core/bin/gsd-tools.cjs config-set workflow.{flag} {str(wanted).lower()}")
    if workflow.get("skip_discuss") is True:
        warnings.append("workflow.skip_discuss is true: phases will be planned from the ROADMAP goal alone")
    if (workflow.get("human_verify_mode") or "end-of-phase") not in {"end-of-phase", "end-of-milestone"}:
        warnings.append("workflow.human_verify_mode is unusual for an unattended loop")

    for required in ("ROADMAP.md", "STATE.md"):
        if not (root / ".planning" / required).is_file():
            problems.append(f".planning/{required} is missing")

    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    dirty = bool(_git(root, "status", "--porcelain"))
    if dirty:
        warnings.append("working tree has uncommitted changes; run the loop from a clean worktree off main")

    return {
        "ok": not problems,
        "gsd_version": version,
        "branch": branch,
        "dirty": dirty,
        "problems": problems,
        "warnings": warnings,
        "fixes": fixes,
    }


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    return completed.stdout.strip() if completed.returncode == 0 else ""


def validate_plan(plan: Any) -> list[dict[str, Any]]:
    if not isinstance(plan, dict) or not isinstance(plan.get("phases"), list):
        raise LoopError("plan must be an object with a 'phases' array")
    phases = plan["phases"]
    if not 1 <= len(phases) <= MAX_PHASES:
        raise LoopError(f"plan must contain 1-{MAX_PHASES} phases (got {len(phases)})")
    titles: set[str] = set()
    for index, phase in enumerate(phases, 1):
        if not isinstance(phase, dict):
            raise LoopError(f"phase {index} must be an object")
        title = str(phase.get("title", "")).strip()
        goal = str(phase.get("goal", "")).strip()
        criteria = phase.get("success_criteria")
        if not title or len(title) > 90:
            raise LoopError(f"phase {index} needs a title of at most 90 characters")
        if title.casefold() in titles:
            raise LoopError(f"phase title '{title}' is duplicated")
        titles.add(title.casefold())
        if not goal:
            raise LoopError(f"phase '{title}' needs a goal")
        if not isinstance(criteria, list) or not criteria or not all(isinstance(c, str) and c.strip() for c in criteria):
            raise LoopError(f"phase '{title}' needs at least one non-empty success criterion")
        auth = phase.get("authorization") or {}
        if auth.get("live_mutation") and not str(auth.get("notes", "")).strip():
            raise LoopError(f"phase '{title}' allows live mutation but records no authorization notes")
    return phases


def context_markdown(number: str, phase: dict[str, Any], source: str) -> str:
    auth = phase.get("authorization") or {}
    live = bool(auth.get("live_mutation"))
    lines = [
        f"# Phase {number}: {phase['title']} - Context",
        "",
        f"**Gathered:** {datetime.now(UTC).date().isoformat()}",
        "**Status:** Ready for planning",
        f"**Source:** {source}",
        "",
        "<domain>",
        "## Phase Boundary",
        "",
        str(phase["goal"]).strip(),
        "</domain>",
        "",
        "<decisions>",
        "## Implementation Decisions",
        "",
    ]
    decisions = [str(item).strip() for item in phase.get("decisions") or [] if str(item).strip()]
    lines += [f"- {item}" for item in decisions] or ["- None locked; planner decides within the phase boundary."]
    lines += [
        "",
        "### Delivery rules (autonomous loop)",
        "",
        "- Work on a branch off `main`; every code change lands through a pull request into `main` after green CI.",
        f"- Live mutation of Azure/Fabric/Foundry: {'AUTHORIZED - ' + str(auth.get('notes', '')).strip() if live else 'NOT authorized. Read-only validation only; stop and request approval before any live change.'}",
        "- Deployments follow the repository's gated rollout skills; never skip a verification gate to make a plan pass.",
        "",
        "### Acceptance criteria",
        "",
    ]
    lines += [f"- {str(item).strip()}" for item in phase["success_criteria"]]
    lines += ["</decisions>", ""]
    return "\n".join(lines)


def replace_goal(roadmap: str, number: int, title: str, goal: str, requirements: list[str]) -> str:
    heading = re.compile(rf"(?m)^### Phase {number}: {re.escape(title)}\s*$")
    match = heading.search(roadmap)
    if match is None:
        raise LoopError(f"ROADMAP.md has no section for phase {number}: {title}")
    end = re.search(r"(?m)^### Phase ", roadmap[match.end():])
    stop = match.end() + end.start() if end else len(roadmap)
    section = roadmap[match.end():stop]
    section = section.replace("**Goal:** [To be planned]", f"**Goal:** {goal}", 1)
    if requirements:
        section = section.replace("**Requirements**: TBD", f"**Requirements**: {', '.join(requirements)}", 1)
    return roadmap[: match.end()] + section + roadmap[stop:]


def seed(root: Path, plan_path: Path, source: str) -> dict[str, Any]:
    phases = validate_plan(json.loads(plan_path.read_text(encoding="utf-8")))
    output = run_tools(
        root,
        "phase",
        "add-batch",
        "--descriptions",
        json.dumps([phase["title"].strip() for phase in phases]),
    )
    created = parse_json_output(output)["phases"]
    if len(created) != len(phases):
        raise LoopError("gsd-tools created a different number of phases than requested")

    roadmap_path = root / ".planning" / "ROADMAP.md"
    roadmap = roadmap_path.read_text(encoding="utf-8")
    seeded = []
    for phase, entry in zip(phases, created, strict=True):
        number = int(entry["phase_number"])
        roadmap = replace_goal(
            roadmap,
            number,
            entry["name"],
            str(phase["goal"]).strip(),
            [str(item) for item in phase.get("requirements") or []],
        )
        directory = root / entry["directory"]
        directory.mkdir(parents=True, exist_ok=True)
        context = directory / f"{entry['padded']}-CONTEXT.md"
        context.write_text(context_markdown(entry["padded"], phase, source), encoding="utf-8")
        seeded.append({"phase": entry["padded"], "name": entry["name"], "directory": entry["directory"]})
    roadmap_path.write_text(roadmap, encoding="utf-8")

    first, last = seeded[0]["phase"], seeded[-1]["phase"]
    args = f"--only {first}" if first == last else f"--from {first} --to {last}"
    return {"created": len(seeded), "phases": seeded, "autonomous_args": args}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("preflight", help="check the GSD installation and workflow gates")
    seed_parser = sub.add_parser("seed", help="create GSD phases from a reviewed plan JSON")
    seed_parser.add_argument("plan", type=Path)
    seed_parser.add_argument("--source", default="autonomous loop roadmap intake")
    args = parser.parse_args(argv)

    try:
        root = repo_root()
        if args.command == "preflight":
            result = preflight(root)
            print(json.dumps(result, indent=2))
            return 0 if result["ok"] else 1
        print(json.dumps(seed(root, args.plan, args.source), indent=2))
        return 0
    except (LoopError, json.JSONDecodeError, OSError) as error:
        print(f"gsd_autoloop: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
