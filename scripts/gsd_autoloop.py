#!/usr/bin/env python3
"""Deterministic helpers for the autonomous GSD development loop.

The loop itself is driven by the ``aiops-autoloop`` skill. This script owns the
two steps that must not be left to free-form prose:

* ``preflight`` checks that the GSD installation and ``.planning/config.json``
  have the review/verify gates the loop relies on, and prints any fixes as
  ``gsd-tools config-set`` commands. It never edits configuration.
* ``seed`` is blocked before mutation until the upstream execution gates can
  enforce human approval and independent review.
* ``check-gates`` verifies, for one phase, that checkpoints cannot be
  auto-approved before execution (``--stage plan``) and that mandatory review
  and verification passed before completion is declared (``--stage complete``);
  with ``--quick`` it verifies the independent review of one quick task.

Nothing here talks to Azure or runs a phase.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_PHASES = 12
SUPPORTED_GSD_VERSION = "1.24.0"
REQUIRED_WORKFLOW_FLAGS = {
    "research": True,
    "plan_check": True,
    "verifier": True,
    "nyquist_validation": True,
    "code_review": True,
    "auto_advance": False,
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


def _configuration_checks(root: Path) -> tuple[list[str], list[str], list[str]]:
    problems: list[str] = []
    warnings: list[str] = []
    fixes: list[str] = []

    config_path = root / ".planning" / "config.json"
    config: dict[str, Any] = {}
    if config_path.is_file():
        config = json.loads(config_path.read_text(encoding="utf-8"))
    else:
        problems.append(".planning/config.json is missing")
    if config.get("phase_naming", "sequential") != "sequential" or config.get("phase_id_convention") == "bracket":
        problems.append("only sequential, non-bracket phase naming is supported")
    if os.environ.get("GSD_WORKSTREAM") or config.get("active_workstream"):
        problems.append("workstream-scoped seeding is not supported")
    workflow = config.get("workflow") or {}
    for flag, wanted in REQUIRED_WORKFLOW_FLAGS.items():
        if workflow.get(flag) is not wanted:
            problems.append(f"workflow.{flag} must be {str(wanted).lower()}")
            fixes.append(f"node .github/gsd-core/bin/gsd-tools.cjs config-set workflow.{flag} {str(wanted).lower()}")
    # Set by --auto/--chain; GSD auto-approves checkpoints while it is on. Absent means off.
    if workflow.get("_auto_chain_active"):
        problems.append("workflow._auto_chain_active must be false")
        fixes.append("node .github/gsd-core/bin/gsd-tools.cjs config-set workflow._auto_chain_active false")
    if workflow.get("skip_discuss") is True:
        warnings.append("workflow.skip_discuss is true: phases will be planned from the ROADMAP goal alone")
    if (workflow.get("human_verify_mode") or "end-of-phase") not in {"end-of-phase", "end-of-milestone"}:
        warnings.append("workflow.human_verify_mode is unusual for an unattended loop")
    return problems, warnings, fixes


def preflight(root: Path) -> dict[str, Any]:
    problems, warnings, fixes = _configuration_checks(root)
    warnings.append("Seeding and autonomous dispatch remain blocked pending enforced human and review gates")

    version_file = root / ".github" / "gsd-core" / "VERSION"
    version = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else None
    if version is None:
        problems.append("GSD is not installed (.github/gsd-core/VERSION missing)")
    elif version != SUPPORTED_GSD_VERSION:
        problems.append(f"OpenGSD {version} is not validated; expected {SUPPORTED_GSD_VERSION}")
    try:
        gsd_tools(root)
    except LoopError as error:
        problems.append(str(error))

    for required in ("ROADMAP.md", "STATE.md"):
        if not (root / ".planning" / required).is_file():
            problems.append(f".planning/{required} is missing")

    branch = None
    dirty = None
    try:
        if _git(root, "rev-parse", "--is-inside-work-tree") != "true":
            raise LoopError("not a Git working tree")
        git_root = Path(_git(root, "rev-parse", "--show-toplevel")).resolve()
        if git_root != root.resolve():
            raise LoopError("planning root is not the Git working-tree root")
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        dirty = bool(_git(root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"))
        if dirty:
            problems.append("working tree has uncommitted changes; use a clean checkout")
    except LoopError as error:
        problems.append(str(error))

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
    try:
        # quotePath off: a quoted non-ASCII name matches no file and would escape review.
        # showSignature off: signature text on stdout would be read as file names.
        # follow off: with one plan file it can lose the commit that added the plan.
        options = ("-c", "core.quotePath=false", "-c", "log.showSignature=false", "-c", "log.follow=false")
        completed = subprocess.run(
            ["git", "-C", str(root), *options, *args], capture_output=True, text=True, check=False
        )
    except OSError as error:
        raise LoopError(f"git {' '.join(args)} failed: {error}") from error
    if completed.returncode:
        raise LoopError(f"git {' '.join(args)} failed: {completed.stderr.strip() or 'no error details'}")
    return completed.stdout.strip()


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
        title = phase.get("title")
        goal = phase.get("goal")
        criteria = phase.get("success_criteria")
        if not _single_line(title) or len(title.strip()) > 90:
            raise LoopError(f"phase {index} needs a title of at most 90 characters")
        title = title.strip()
        if phase.get("approved") is not True or phase.get("held", False) is not False:
            raise LoopError(f"phase '{title}' must be approved and not held")
        if title.casefold() in titles:
            raise LoopError(f"phase title '{title}' is duplicated")
        titles.add(title.casefold())
        if not _single_line(goal):
            raise LoopError(f"phase '{title}' needs a goal")
        for field in ("requirements", "decisions"):
            values = phase.get(field, [])
            if not isinstance(values, list) or not all(_single_line(value) for value in values):
                raise LoopError(f"phase '{title}' has invalid {field}")
        if not isinstance(criteria, list) or not criteria:
            raise LoopError(f"phase '{title}' needs at least one success criterion")
        for criterion in criteria:
            if (
                not isinstance(criterion, dict)
                or not _single_line(criterion.get("description"))
                or criterion.get("verification") not in {"offline", "live"}
            ):
                raise LoopError(f"phase '{title}' needs explicit offline or live criteria")
            if criterion["verification"] == "live" and not (
                _single_line(criterion.get("authorization_reference"))
            ):
                raise LoopError(f"phase '{title}' live verification needs an authorization reference")
        auth = phase.get("authorization") or {}
        if not isinstance(auth, dict) or not isinstance(auth.get("live_mutation", False), bool):
            raise LoopError(f"phase '{title}' has invalid authorization")
        if auth.get("live_mutation") and not (
            _single_line(auth.get("notes"))
        ):
            raise LoopError(f"phase '{title}' allows live mutation but records no authorization notes")
    return phases


def _single_line(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\n" not in value and "\r" not in value


def context_markdown(number: str, phase: dict[str, Any], source: str, gathered: str | None = None) -> str:
    auth = phase.get("authorization") or {}
    live = bool(auth.get("live_mutation"))
    lines = [
        f"# Phase {number}: {phase['title']} - Context",
        "",
        f"**Gathered:** {gathered or datetime.now(UTC).date().isoformat()}",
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
        f"- Live mutation of Azure/Fabric/Foundry/Entra: {'Authorization claimed - ' + str(auth.get('notes', '')).strip() if live else 'NOT authorized.'}",
        "- A plan or generated context does not grant authorization. Independently verify explicit owner approval for each scoped action before any live mutation.",
        "- Live verification requires separately verified, scoped authorization; references in this context are claims, not approval.",
        "- Fabric capacity resume or pause requires explicit authorization for that action; report an authorized resume and never pause the capacity.",
        "- Deployments follow the repository's gated rollout skills; never skip a verification gate to make a plan pass.",
        "",
        "### Acceptance criteria",
        "",
    ]
    for item in phase["success_criteria"]:
        suffix = (
            f"; authorization reference (unverified): {item['authorization_reference']}"
            if item["verification"] == "live" else ""
        )
        lines.append(f"- [{item['verification']}{suffix}] {item['description'].strip()}")
    lines += ["</decisions>", ""]
    return "\n".join(lines)


def replace_goal(roadmap: str, number: int, title: str, goal: str, requirements: list[str]) -> str:
    heading = re.compile(rf"(?m)^### Phase {number}: {re.escape(title)}[ \t]*$")
    match = heading.search(roadmap)
    if match is None:
        raise LoopError(f"ROADMAP.md has no section for phase {number}: {title}")
    end = re.search(r"(?m)^### Phase ", roadmap[match.end():])
    stop = match.end() + end.start() if end else len(roadmap)
    section = roadmap[match.end():stop]
    for label, desired in (
        ("**Goal:**", goal),
        ("**Requirements**:", ", ".join(requirements) if requirements else "TBD"),
    ):
        pattern = re.compile(rf"(?m)^{re.escape(label)}[ \t]*(.*)$")
        matches = list(pattern.finditer(section))
        if len(matches) != 1:
            raise LoopError(f"phase {number} has missing or duplicate {label}")
        old = matches[0].group(1).strip()
        if old not in {desired, "[To be planned]" if label == "**Goal:**" else "TBD"}:
            raise LoopError(f"phase {number} has a conflicting {label}; refusing to overwrite")
        section = pattern.sub(lambda _, text=f"{label} {desired}": text, section, count=1)
    return roadmap[: match.end()] + section + roadmap[stop:]


def _atomic_write(path: Path, text: str, *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".autoloop-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if exclusive:
            os.link(temporary, path)
        else:
            if path.exists():
                os.chmod(temporary, path.stat().st_mode & 0o777)
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _lock(path: Path, root: Path):
    try:
        body = json.dumps({"pid": os.getpid(), "cwd": str(root), "acquired": datetime.now(UTC).isoformat()})
        _atomic_write(path, body, exclusive=True)
    except FileExistsError as error:
        raise LoopError(f"lock already exists: {path}; inspect it before retrying") from error
    identity = path.stat()
    try:
        yield
    finally:
        if path.exists():
            current = path.stat()
            if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                path.unlink()


def _phase_id(number: str) -> str:
    if not re.fullmatch(r"\d+(?:\.\d+)*", number):
        raise LoopError(f"unsupported phase identity: {number}")
    return ".".join(str(int(part)) for part in number.split("."))


def _is_phase(number: Any, wanted: str) -> bool:
    if not isinstance(number, str):
        return False
    try:
        return _phase_id(number) == wanted
    except LoopError:
        return False


def _documented_holds(state: str) -> set[str]:
    held: set[str] = set()
    section = False
    for line in state.splitlines():
        if line.startswith("## "):
            section = line.strip().lower() in {"## deferred verification", "## needs human", "## explicit holds"}
        elif section:
            match = re.match(r"^\|\s*(?:Phase\s+)?\**(\d+(?:\.\d+)*)\**\s*\|", line, re.IGNORECASE)
            if match:
                held.add(_phase_id(match.group(1)))
    return held


def _dependencies(phase: dict[str, Any]) -> list[str]:
    prose = phase.get("depends_on")
    if not isinstance(prose, str) or not prose.strip():
        raise LoopError(f"phase {phase.get('number')} has unspecified dependencies")
    if prose.strip().lower() in {"nothing", "none"}:
        expected = []
    else:
        token = r"\d+(?:\.\d+)*"
        pattern = rf"Phases?\s+{token}(?:\s*(?:,|and|&)\s*(?:Phase\s+)?{token})*"
        if not re.fullmatch(pattern, prose.strip(), flags=re.IGNORECASE):
            raise LoopError(f"phase {phase.get('number')} has ambiguous dependencies: {prose}")
        expected = [_phase_id(token) for token in re.findall(token, prose)]
    reported = phase.get("dep_phases", [])
    if not isinstance(reported, list) or not all(isinstance(item, str) for item in reported):
        raise LoopError(f"phase {phase.get('number')} has unreadable dependencies")
    actual = [_phase_id(item) for item in reported]
    if set(expected) != set(actual):
        raise LoopError(f"phase {phase.get('number')} dependency analysis is inconsistent")
    return actual


def _assess_phase(manager: dict[str, Any], phase_id: str, held: set[str]) -> list[str]:
    phases = manager.get("phases")
    if not isinstance(phases, list):
        raise LoopError("OpenGSD returned no phase list")
    by_id: dict[str, dict[str, Any]] = {}
    for phase in phases:
        if not isinstance(phase, dict) or not isinstance(phase.get("number"), str):
            raise LoopError("OpenGSD returned an invalid phase")
        try:
            number = _phase_id(phase["number"])
        except LoopError:
            continue
        if number in by_id:
            raise LoopError(f"OpenGSD returned duplicate phase {number}")
        by_id[number] = phase
    target = _phase_id(phase_id)
    if target not in by_id:
        raise LoopError(f"phase {target} is absent from OpenGSD's current milestone")
    problems: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(number: str, *, predecessor: bool) -> None:
        if number in visiting:
            raise LoopError(f"dependency cycle at phase {number}")
        if number in visited:
            return
        if number not in by_id:
            raise LoopError(f"dependency phase {number} is missing")
        phase = by_id[number]
        if number in held:
            problems.append(f"phase {number} has a recorded hold")
        if phase.get("context_scope") != "complete":
            problems.append(f"phase {number} state is not fully readable")
        if predecessor:
            if (
                phase.get("implementation_complete") is not True
                or phase.get("phase_complete") is not True
                or phase.get("verification_status") != "passed"
                or phase.get("verification_stale_check_indeterminate") is not False
            ):
                problems.append(f"predecessor phase {number} is incomplete or unverified")
        elif (
            phase.get("phase_complete") is not False
            or phase.get("implementation_complete") is not False
            or phase.get("verification_status") != "missing"
        ):
            problems.append(f"phase {number} requires completion or verification review")
        visiting.add(number)
        for dependency in _dependencies(phase):
            visit(dependency, predecessor=True)
        visiting.remove(number)
        visited.add(number)

    visit(target, predecessor=False)
    return problems


def _find_phase(root: Path, roadmap: str, name: str, marker: str) -> dict[str, Any] | None:
    matches = re.findall(rf"(?m)^### Phase ([0-9]+): {re.escape(name)}[ \t]*$", roadmap)
    directories = [
        path for path in (root / ".planning" / "phases").glob(f"*-{marker}*")
        if path.is_dir()
    ]
    if not matches:
        if directories:
            raise LoopError(f"orphaned phase directory for {marker}; reconcile it before retrying")
        return None
    if len(matches) != 1:
        raise LoopError(f"duplicate roadmap entries for {marker}")
    number = int(matches[0])
    matching = [path for path in directories if re.match(rf"^0*{number}-", path.name)]
    if len(matching) != 1 or len(directories) != 1:
        raise LoopError(f"ambiguous phase directory for {marker}; reconcile it before retrying")
    directory = matching[0].relative_to(root).as_posix()
    return {"phase": str(number).zfill(2), "name": name, "directory": directory}


def _require_safe_seeding() -> None:
    raise LoopError(
        "seed blocked: upstream autonomous execution cannot enforce human checkpoint approval "
        "and independent code review"
    )


def seed(root: Path, plan_path: Path, source: str) -> dict[str, Any]:
    _require_safe_seeding()
    report = preflight(root)
    if not report["ok"]:
        raise LoopError("preflight failed: " + "; ".join(report["problems"]))
    if not _single_line(source):
        raise LoopError("source must be a non-empty single line")
    with _lock(root / ".planning" / ".aiops-autoloop.lock", root):
        return _seed_locked(root, plan_path, source)


def _seed_locked(root: Path, plan_path: Path, source: str) -> dict[str, Any]:
    _require_safe_seeding()
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    phases = validate_plan(plan)
    plan_id = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    roadmap_path = root / ".planning" / "ROADMAP.md"
    journal_path = root / ".planning" / "autoloop" / "seeds" / f"{plan_id}.json"
    if journal_path.exists():
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        if journal.get("plan_id") != plan_id or journal.get("source") != source:
            raise LoopError("seed journal does not match the plan and source")
    else:
        roadmap = roadmap_path.read_text(encoding="utf-8")
        headings = re.findall(r"(?m)^### Phase [0-9]+: (.+?)[ \t]*$", roadmap)
        headings += re.findall(r"(?m)^\s*-\s*\[[ xX]\]\s*\*\*Phase [0-9]+: (.+?)\*\*", roadmap)
        existing = {
            re.sub(r"^autoloop-[0-9a-f]{12}-[0-9]{2} ", "", heading, flags=re.IGNORECASE).casefold()
            for heading in headings
        }
        for index, phase in enumerate(phases, 1):
            marker = f"autoloop-{plan_id[:12]}-{index:02}"
            if phase["title"].strip().casefold() in existing or marker in roadmap.casefold():
                raise LoopError(f"existing phase conflicts with '{phase['title']}'")
            if list((root / ".planning" / "phases").glob(f"*-{marker}*")):
                raise LoopError(f"existing phase directory conflicts with {marker}")
        journal = {
            "plan_id": plan_id, "source": source, "gathered": datetime.now(UTC).date().isoformat(), "entries": {}
        }
        with _lock(root / ".planning" / ".lock", root):
            _atomic_write(journal_path, json.dumps(journal, indent=2) + "\n", exclusive=True)

    seeded = []
    created = 0
    for index, phase in enumerate(phases, 1):
        marker = f"autoloop-{plan_id[:12]}-{index:02}"
        name = f"{marker} {phase['title'].strip()}"
        roadmap = roadmap_path.read_text(encoding="utf-8")
        entry = _find_phase(root, roadmap, name, marker)
        recorded = journal["entries"].get(marker)
        if recorded is not None and entry != recorded:
            raise LoopError(f"recorded identity for {marker} changed or disappeared; reconcile it before retrying")
        if entry is None:
            run_tools(root, "phase", "add-batch", "--descriptions", json.dumps([name]))
            created += 1
            roadmap = roadmap_path.read_text(encoding="utf-8")
            entry = _find_phase(root, roadmap, name, marker)
            if entry is None:
                raise LoopError(f"phase creation did not produce {marker}; inspect before retrying")
        with _lock(root / ".planning" / ".lock", root):
            roadmap = roadmap_path.read_text(encoding="utf-8")
            entry = _find_phase(root, roadmap, name, marker)
            if entry is None:
                raise LoopError(f"phase {marker} disappeared; refusing to recreate it")
            if recorded is not None and entry != recorded:
                raise LoopError(f"recorded identity for {marker} changed; refusing to alter it")
            if recorded is None:
                journal["entries"][marker] = entry
                _atomic_write(journal_path, json.dumps(journal, indent=2) + "\n")
            number = int(entry["phase"])
            directory = root / entry["directory"]
            context = directory / f"{entry['phase']}-CONTEXT.md"
            expected = context_markdown(entry["phase"], phase, source, journal["gathered"])
            if context.exists() and context.read_text(encoding="utf-8") != expected:
                raise LoopError(f"existing context {context} differs; refusing to overwrite")
            progress = [p for p in directory.iterdir() if p.name not in {".gitkeep", context.name}]
            if progress:
                raise LoopError(f"phase {entry['phase']} has existing progress; refusing to alter it")
            updated = replace_goal(roadmap, number, name, phase["goal"].strip(), phase.get("requirements") or [])
            if updated != roadmap:
                _atomic_write(roadmap_path, updated)
            if not context.exists():
                _atomic_write(context, expected, exclusive=True)
        seeded.append(entry)

    return {"created": created, "phases": seeded}


def check_phase(root: Path, plan_path: Path, source: str, number: str) -> dict[str, Any]:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    phases = validate_plan(plan)
    plan_id = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    journal_path = root / ".planning" / "autoloop" / "seeds" / f"{plan_id}.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    if journal.get("plan_id") != plan_id or journal.get("source") != source:
        raise LoopError("seed journal does not match the plan and source")
    wanted = _phase_id(number)
    entries = journal.get("entries")
    if not isinstance(entries, dict):
        raise LoopError("seed journal has no phase identities")
    matches = [
        (index, phase, entries.get(f"autoloop-{plan_id[:12]}-{index:02}"))
        for index, phase in enumerate(phases, 1)
    ]
    matches = [item for item in matches if isinstance(item[2], dict) and _phase_id(item[2]["phase"]) == wanted]
    if len(matches) != 1:
        raise LoopError(f"phase {number} is not a unique phase in this reviewed plan")
    index, phase, recorded = matches[0]
    marker = f"autoloop-{plan_id[:12]}-{index:02}"
    name = f"{marker} {phase['title'].strip()}"
    roadmap = (root / ".planning" / "ROADMAP.md").read_text(encoding="utf-8")
    if _find_phase(root, roadmap, name, marker) != recorded:
        raise LoopError(f"phase {number} no longer matches its recorded identity")
    try:
        expected_roadmap = replace_goal(
            roadmap, int(recorded["phase"]), name, phase["goal"].strip(), phase.get("requirements") or []
        )
    except LoopError as error:
        raise LoopError(f"seed incomplete or changed for phase {number}: {error}") from error
    if expected_roadmap != roadmap:
        raise LoopError(f"seed incomplete or changed for phase {number}: roadmap does not match the plan")
    gathered = journal.get("gathered")
    if not isinstance(gathered, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", gathered):
        raise LoopError(f"seed incomplete or changed for phase {number}: invalid journal date")
    context = root / recorded["directory"] / f"{recorded['phase']}-CONTEXT.md"
    expected_context = context_markdown(recorded["phase"], phase, source, gathered)
    if not context.is_file() or context.read_text(encoding="utf-8") != expected_context:
        raise LoopError(f"seed incomplete or changed for phase {number}: context is missing or differs")
    if (root / ".github" / "gsd-core" / "VERSION").read_text(encoding="utf-8").strip() != SUPPORTED_GSD_VERSION:
        raise LoopError(f"OpenGSD {SUPPORTED_GSD_VERSION} is required")
    config_problems, _, _ = _configuration_checks(root)
    if config_problems:
        raise LoopError("configuration changed or is invalid: " + "; ".join(config_problems))
    manager = json.loads(run_tools(root, "query", "init.manager"))
    phase_rows = [
        p for p in manager.get("phases", [])
        if isinstance(p, dict) and _is_phase(p.get("number"), wanted)
    ]
    if len(phase_rows) != 1 or phase_rows[0].get("name") != name:
        raise LoopError(f"OpenGSD does not confirm phase {number}'s identity")
    state = (root / ".planning" / "STATE.md").read_text(encoding="utf-8")
    problems = _assess_phase(manager, wanted, _documented_holds(state))
    problems.extend([
        "OpenGSD autonomous mode can auto-approve human checkpoints; dispatch is blocked.",
        "OpenGSD autonomous mode can advance without independent code review; dispatch is blocked.",
    ])
    return {
        "phase": recorded["phase"], "machine_ready": not problems, "problems": problems,
        "manual_checks_required": [
            "Verify current owner approval and explicit holds from authoritative sources.",
            "Verify independent predecessor evidence and live-mutation authorization where applicable.",
        ],
    }


def _query(root: Path, *args: str) -> dict[str, Any]:
    result = json.loads(run_tools(root, *args))
    if not isinstance(result, dict):
        raise LoopError(f"gsd-tools {' '.join(args[:2])} returned no object")
    return result


def _checkpoint_problems(plans: list[Path]) -> list[str]:
    problems = []
    for plan in plans:
        for tag in re.findall(r"<task\b[^>]*>", plan.read_text(encoding="utf-8")):
            if "checkpoint:" in tag and 'gate="blocking-human"' not in tag:
                problems.append(f'{plan.name}: checkpoint without gate="blocking-human" can be auto-approved')
    return problems


UNFINISHED_STATUS = re.compile(
    r"(?:^[ \t-]*|[{,][ \t]*)status:[ \t]*[\"']?(blocked|halted|partial|failed|incomplete|deferred|paused)\b",
    re.MULTILINE,
)


def _summary_problem(meta: dict[str, Any] | None, text: str) -> str | None:
    """A summary marks a plan done unless it is absent or records that something did not finish."""
    if meta is None:
        return "has no summary"
    top = str(meta.get("status") or "complete")
    if not top.startswith("complete"):
        return f"summary status is {top}"
    # Read the raw frontmatter: the GSD parser flattens nested entries such as per-check statuses into strings.
    nested = UNFINISHED_STATUS.search(text.partition("---")[2].partition("\n---")[0])
    return f"summary records a {nested.group(1)} result" if nested else None


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# Commit scopes that name a phase ("03.7", "03.7-12") or a quick task ("260920-cvi").
WORK_SCOPE = re.compile(r"^[a-z]+\((\d{6}-[a-z0-9]+|\d+(?:\.\d+)*)(?:-[^)]*)?\)")
# Quick tasks also see "(quick-260920-cvi)", which the phase gate treats as unscoped.
QUICK_WORK_SCOPE = re.compile(r"^[a-z]+\((?:quick-(?=\d{6}-))?(\d{6}-[a-z0-9]+|\d+(?:\.\d+)*)(?:-[^)]*)?\)")
QUICK_ID = re.compile(r"\d{6}-[a-z0-9]+")


def _changes(
    root: Path,
    revisions: str | None,
    counts: Callable[[str], bool],
    pattern: re.Pattern[str] = WORK_SCOPE,
    *,
    worktree: bool = True,
    unscoped: bool = True,
) -> set[str]:
    """Files changed by the commits in ``revisions``, plus uncommitted and untracked files when ``worktree``.

    A scoped commit counts when ``counts`` accepts its scope. An unscoped commit counts while it is
    not yet on ``origin/main``, unless ``unscoped`` is off.
    """
    names: set[str] = set()
    if revisions:
        try:
            _git(root, "rev-parse", "--verify", "--quiet", "origin/main")
            unmerged: set[str] | None = set(_git(root, "rev-list", "origin/main..HEAD").split())
        except LoopError:
            unmerged = None
        log = ("log", "--no-renames", "--format=%x01%H %s", "--name-only")
        # A merge commit counts for what it changed beyond the automatic merge. Git cannot remerge an
        # octopus, so those count everything they brought in.
        history = _git(root, *log, "--max-parents=2", "--diff-merges=remerge", revisions) + _git(
            root, *log, "--min-parents=3", "--diff-merges=first-parent", revisions
        )
        for commit in history.split("\x01")[1:]:
            header, *files = commit.splitlines()
            sha, _, subject = header.partition(" ")
            scope = pattern.match(subject)
            if scope:
                if not counts(scope.group(1)):
                    continue
            elif not unscoped or (unmerged is not None and sha not in unmerged):
                continue
            names.update(files)
    if worktree:
        names.update(_git(root, "diff", "--no-renames", "--name-only", "HEAD").splitlines())
        names.update(_git(root, "ls-files", "--others", "--exclude-standard").splitlines())
    return names


def _phase_changes(root: Path, plans: list[Path], phase_id: str, *, worktree: bool = True) -> set[str]:
    """Files the phase changed since its first plan commit, including unscoped branch work and uncommitted changes.

    Commits scoped to the phase always count. Unscoped commits count while they are not yet on
    ``origin/main``: merged unrelated work was reviewed with its own change and is not this phase's.
    """
    added = _git(
        root, "log", "--diff-filter=A", "--format=%H", "--reverse", "--", *[str(p.relative_to(root)) for p in plans]
    ).splitlines()
    revisions = None
    if added:
        parents = _git(root, "rev-list", "--parents", "-n", "1", added[0]).split()[1:]
        revisions = f"{parents[0]}..HEAD" if parents else "HEAD"
    def counts(scope: str) -> bool:
        return "-" not in scope and _phase_id(scope) == phase_id

    return _changes(root, revisions, counts, worktree=worktree)


def _reviewable(names: Iterable[str]) -> set[str]:
    """The files a gsd-code-reviewer reviews: its exclusions, since it cannot receipt what it never reviews."""
    return {
        name for name in names
        if not name.startswith((".planning/", "dist/", "build/"))
        and name not in {"ROADMAP.md", "STATE.md"}
        and not name.endswith(("-SUMMARY.md", "-VERIFICATION.md", "-PLAN.md", ".min.js", ".bundle.js", ".DS_Store"))
        and Path(name).name not in {"package-lock.json", "yarn.lock", "Gemfile.lock", "poetry.lock", "uv.lock"}
    }


def _changed_sources(
    root: Path, phase_id: str, plans: list[Path], summaries: list[dict[str, Any]], *, worktree: bool = True
) -> set[str]:
    """Reviewable files changed or deleted by the phase: from summaries and from history."""
    names = _phase_changes(root, plans, phase_id, worktree=worktree)
    for meta in summaries:
        key_files = meta.get("key-files") or meta.get("key_files")
        if isinstance(key_files, dict):
            for values in key_files.values():
                names.update(str(value) for value in (values if isinstance(values, list) else []))
    return _reviewable(names)


def _receipt_path(review: Path) -> Path:
    return review.with_name(review.name.replace("-REVIEW.md", "-REVIEW-RECEIPT.json"))


def _blobs(root: Path, names: list[str]) -> list[str]:
    return _git(root, "hash-object", "--", *names).splitlines() if names else []


def record_review(root: Path, review: Path, agent_id: str, unchanged: set[str] | None = None) -> Path:
    """Bind a finished reviewer invocation to the exact review and file contents. Called by the runtime hook.

    ``unchanged`` limits coverage to files that were not edited while the reviewer ran.
    """
    meta = _query(root, "frontmatter", "get", str(review.relative_to(root)))
    listed = meta.get("files_reviewed_list")
    files = [str(name) for name in listed if (root / str(name)).is_file()] if isinstance(listed, list) else []
    if unchanged is not None:
        files = [name for name in files if name in unchanged]
    path = _receipt_path(review)
    # A re-review may cover only what changed; keep earlier coverage of files that are still identical.
    previous = json.loads(path.read_text(encoding="utf-8")).get("files", {}) if path.is_file() else {}
    present = [name for name in previous if (root / name).is_file()]
    kept = {name: blob for name, blob in zip(present, _blobs(root, present), strict=True) if previous[name] == blob}
    receipt = {
        "reviewer": "gsd-code-reviewer",
        "agent_id": agent_id,
        "review": _blobs(root, [str(review.relative_to(root))])[0],
        "files": {**kept, **dict(zip(files, _blobs(root, files), strict=True))},
    }
    path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return path


def _receipt_problems(root: Path, review: Path, changed_sources: set[str]) -> list[str]:
    path = _receipt_path(review)
    if not path.is_file():
        return ["no record that a gsd-code-reviewer agent produced this review"]
    receipt = json.loads(path.read_text(encoding="utf-8"))
    reviewed = receipt.get("files") or {}
    problems = []
    # Compare with HEAD: `git status` stays silent about an untracked receipt under some settings.
    name = path.relative_to(root).as_posix()
    try:
        committed = _git(root, "rev-parse", f"HEAD:{name}")
    except LoopError:
        committed = None
    if committed != _blobs(root, [name])[0]:
        problems.append("commit the review receipt with the review, so CI can check it")
    if receipt.get("review") != _blobs(root, [str(review.relative_to(root))])[0]:
        problems.append("code review was edited after the reviewer finished")
    unreviewed = sorted(changed_sources - set(reviewed))
    if unreviewed:
        problems.append(f"code review skips {len(unreviewed)} changed file(s): {', '.join(unreviewed[:5])}")
    present = [name for name in reviewed if (root / name).is_file()]
    stale = [name for name, blob in zip(present, _blobs(root, present), strict=True) if reviewed[name] != blob]
    if stale or len(present) != len(reviewed):
        problems.append("code review is stale: reviewed files changed after it")
    return problems


def _review_problems(root: Path, review: Path, changed_sources: set[str]) -> list[str]:
    if not review.is_file():
        return [f"mandatory code review is missing ({review.name})"]
    meta = _query(root, "frontmatter", "get", str(review.relative_to(root)))
    problems = []
    if meta.get("status") not in {"clean", "fixed"}:
        problems.append(f"code review status is {meta.get('status') or 'unreadable'}")
    findings = meta.get("findings")
    if not isinstance(findings, dict) or "warning" not in findings or not {"critical", "blocker"} & set(findings):
        problems.append("code review records no critical and warning counts")
    elif any(str(count) != "0" for key, count in findings.items() if key not in {"info", "total"}):
        problems.append("code review has open critical or warning findings")
    return [*problems, *_receipt_problems(root, review, changed_sources)]


def _roadmap_notices(root: Path, wanted: str) -> list[str]:
    roadmap = (root / ".planning" / "ROADMAP.md").read_text(encoding="utf-8")
    for section in re.split(r"(?m)^(?=### )", roadmap):
        heading = re.match(r"### Phase (\d+(?:\.\d+)*):", section)
        if heading and _phase_id(heading.group(1)) == wanted and "**Execution hold" in section:
            return ["ROADMAP records an execution hold for this phase: read it and stay within it"]
    return []


def check_gates(root: Path, number: str, stage: str, *, committed: bool = False) -> dict[str, Any]:
    """``committed`` says the completion mark is already committed; a reviewed claim is then judged on commits."""
    wanted = _phase_id(number)
    directories = [
        path for path in (root / ".planning" / "phases").iterdir()
        if path.is_dir() and _is_phase(path.name.split("-", 1)[0], wanted)
    ]
    if len(directories) != 1:
        raise LoopError(f"phase {number} does not have exactly one phase directory")
    directory = directories[0]
    prefix = directory.name.split("-", 1)[0]
    problems, _, _ = _configuration_checks(root)
    if wanted in _documented_holds((root / ".planning" / "STATE.md").read_text(encoding="utf-8")):
        problems.append(f"phase {wanted} has a recorded hold")
    plans = sorted(directory.glob(f"{prefix}-*-PLAN.md"))
    if not plans:
        problems.append("phase has no plans")
    summaries: dict[Path, tuple[dict[str, Any] | None, str]] = {}
    for plan in plans:
        summary = plan.with_name(plan.name.replace("-PLAN.md", "-SUMMARY.md"))
        summaries[plan] = (
            (_query(root, "frontmatter", "get", str(summary.relative_to(root))), summary.read_text(encoding="utf-8"))
            if summary.is_file()
            else (None, "")
        )
    if stage == "plan":
        problems.extend(_checkpoint_problems([plan for plan in plans if _summary_problem(*summaries[plan])]))
    else:
        for plan, (meta, text) in summaries.items():
            problem = _summary_problem(meta, text)
            if problem:
                problems.append(f"{plan.name}: {problem}")
            if "Auto-approved checkpoint" in text or "Auto-selected:" in text:
                problems.append(f"{plan.name}: summary records an auto-approved checkpoint")
        review = directory / f"{prefix}-REVIEW.md"
        changed = _changed_sources(
            root, wanted, plans, [meta for meta, _ in summaries.values() if meta is not None],
            worktree=not (committed and _receipt_path(review).is_file()),
        )
        # GSD runs no reviewer when nothing reviewable changed. A deletion still needs a review, though a deleted
        # file cannot be listed in it.
        if changed:
            present = {name for name in changed if (root / name).is_file()}
            problems.extend(_review_problems(root, review, present))
        status = _query(root, "query", "verification.status", str(directory.relative_to(root))).get("status")
        if status != "passed":
            problems.append(f"phase verification status is {status or 'unreadable'}")
    return {
        "phase": wanted, "stage": stage, "passed": not problems, "problems": problems,
        "notices": _roadmap_notices(root, wanted),
    }


COMPLETED_PHASE = re.compile(r"^\s*[-*+]\s*\[[xX]\]\s*(?:\*\*|__)?\s*Phase\s+(\d+(?:\.\d+)*)\b", re.MULTILINE)
# Fast-path rows carry an ordinal instead of a quick id and are not matched.
QUICK_ROW = re.compile(r"^\|\s*(\d{6}-[a-z0-9]+)\s*\|")
# Documents that instruct agents or govern security, access or delivery are reviewed like code.
SENSITIVE_DOCUMENT = re.compile(
    r"secur|threat|rbac|auth|identity|permission|secret|access|polic|govern|approv|instruction|workflow"
    r"|role|grant|credential|consent|rule|onboarding|runbook|rollout|activation|execution"
    r"|agents\.md|claude\.md|skill\.md",
    re.IGNORECASE,
)


def listed_quick_tasks(state: str) -> set[str]:
    """Quick ids in the rows of STATE.md's "Quick Tasks Completed" sections."""
    listed: set[str] = set()
    section = False
    for line in state.splitlines():
        if line.startswith("#"):
            section = line.lstrip("#").strip().lower().startswith("quick tasks completed")
        elif section and (row := QUICK_ROW.match(line)):
            listed.add(row.group(1))
    return listed


def newly_completed(before: str, after: str) -> list[str]:
    """Phase numbers checked off in ``after`` but not in ``before``."""
    return sorted(set(COMPLETED_PHASE.findall(after)) - set(COMPLETED_PHASE.findall(before)))


def _plain(root: Path, name: str) -> bool:
    """Whether a change to this file needs no independent review: plain documentation by path and headings.

    The committed and ``origin/main`` headings count too, so removing a section or the file does not exempt it.
    """
    if not _documentation(name):
        return False
    path = root / name
    texts = [path.read_text(encoding="utf-8", errors="replace")] if path.is_file() else []
    for revision in ("HEAD", "origin/main"):
        try:
            texts.append(_git(root, "show", f"{revision}:{name}"))
        except LoopError:
            pass  # not in that revision
        except UnicodeDecodeError:
            return False  # its headings cannot be read, so review it
    return not any(
        line.lstrip().startswith("#") and SENSITIVE_DOCUMENT.search(line) for text in texts for line in text.splitlines()
    )


def _documentation(name: str) -> bool:
    """Whether the path is that of plain documentation."""
    path = Path(name)
    if not name.endswith(".md") or SENSITIVE_DOCUMENT.search(name):
        return False
    if any(part.startswith(".") or part.casefold() in {"agents", "skills", "decisions"} for part in path.parts[:-1]):
        return False
    return path.parts[0] == "docs" or path.name == "README.md"


def _unpublished(root: Path, quick_ids: list[str], phases: list[str]) -> list[str]:
    """Claimed records' reviews and reviewed files that differ from HEAD: a push would publish something else."""
    receipts = [
        receipt
        for item in quick_ids
        for receipt in (root / ".planning" / "quick").glob(f"{item}-*/{item}-REVIEW-RECEIPT.json")
    ]
    wanted = {_phase_id(item) for item in phases}
    receipts += [
        receipt
        for receipt in (root / ".planning" / "phases").glob("*/*-REVIEW-RECEIPT.json")
        if any(_is_phase(receipt.parent.name.split("-", 1)[0], item) for item in wanted)
    ]
    reviewed: set[str] = set()
    for receipt in receipts:
        reviewed.update(json.loads(receipt.read_text(encoding="utf-8")).get("files") or {})
        reviewed.add(receipt.with_name(receipt.name.replace("-RECEIPT.json", ".md")).relative_to(root).as_posix())
    dirty = set(_git(root, "diff", "--no-renames", "--name-only", "HEAD").splitlines())
    dirty.update(_git(root, "ls-files", "--others", "--exclude-standard").splitlines())
    return sorted(dirty & reviewed)


def check_listed(root: Path, start: str, *, publishing: bool = False) -> list[str]:
    """Gate problems for each quick task and phase recorded as complete since ``start``.

    It reads the files, so it holds however they were written. A push publishes commits, so when
    ``publishing`` a record still in ``HEAD`` counts even if the working tree no longer has it.
    """

    def show(revision: str, path: str) -> str:
        try:
            return _git(root, "show", f"{revision}:{path}")
        except LoopError:
            return ""  # not there yet, so everything in it is new

    def claims(path: str, records: Callable[[str], Iterable[str]]) -> tuple[list[str], set[str]]:
        file = root / path
        claimed = set(records(file.read_text(encoding="utf-8") if file.is_file() else ""))
        committed = set(records(show("HEAD", path)))
        if publishing:
            claimed |= committed
        return sorted(claimed - set(records(show(start, path)))), committed

    quick_ids, committed_ids = claims(".planning/STATE.md", listed_quick_tasks)
    phases, committed_phases = claims(".planning/ROADMAP.md", COMPLETED_PHASE.findall)
    checks = [
        (f"quick task {item}", lambda item=item: check_quick(root, item, committed=item in committed_ids))
        for item in quick_ids
    ]
    checks += [
        (
            f"phase {item}",
            lambda item=item: check_gates(root, item, "complete", committed=item in committed_phases),
        )
        for item in phases
    ]
    problems = []
    for label, check in checks:
        try:
            found = check()["problems"]
        except (LoopError, OSError, ValueError) as error:
            found = [str(error)]
        problems.extend(f"{label}: {problem}" for problem in found)
    if publishing:
        try:
            left = _unpublished(root, quick_ids, phases)
        except (LoopError, OSError, ValueError) as error:
            problems.append(str(error))
        else:
            if left:
                problems.append(f"commit before publishing: {', '.join(left[:5])}")
    return problems


def check_quick(root: Path, quick_id: str, *, committed: bool = False) -> dict[str, Any]:
    """The independent-review gate for one quick task.

    ``committed`` says its row is already committed. A receipted task is then judged on commits, so later
    uncommitted files are not taken for its own; without a receipt the working tree always counts.
    """
    if not QUICK_ID.fullmatch(quick_id):
        raise LoopError(f"unsupported quick task identity: {quick_id}")
    directories = [path for path in (root / ".planning" / "quick").glob(f"{quick_id}-*") if path.is_dir()]
    if len(directories) != 1:
        raise LoopError(f"quick task {quick_id} does not have exactly one task directory")
    # git log puts a blank line between each subject and its files, hence the empty name to drop.
    def own(scope: str) -> bool:
        return scope == quick_id

    # Only a receipted task with a commit scoped to it, with something to review, is judged on commits alone.
    work = _reviewable(_changes(root, "HEAD", own, QUICK_WORK_SCOPE, worktree=False, unscoped=False)) - {""}
    reviewed = (directories[0] / f"{quick_id}-REVIEW-RECEIPT.json").is_file()
    worktree = not (committed and reviewed and any(not _plain(root, name) for name in work))
    changed = _reviewable(_changes(root, "HEAD", own, QUICK_WORK_SCOPE, worktree=worktree)) - {""}
    if not work:
        # No commit names this task: unmerged phase commits must not pass unreviewed under its name.
        try:
            _git(root, "rev-parse", "--verify", "--quiet", "origin/main")
            revisions = "origin/main..HEAD"
        except LoopError:
            revisions = "HEAD"
        fallback = _changes(root, revisions, lambda scope: "-" not in scope, QUICK_WORK_SCOPE, worktree=worktree)
        changed |= _reviewable(fallback) - {""}
    problems: list[str] = []
    if not all(_plain(root, name) for name in changed):
        present = {name for name in changed if (root / name).is_file()}
        review = directories[0] / f"{quick_id}-REVIEW.md"
        problems = _review_problems(root, review, present)
        if review.is_file():
            depth = _query(root, "frontmatter", "get", str(review.relative_to(root))).get("depth")
            if depth not in {"standard", "deep"}:
                problems.append("quick-task code review must be depth standard or deep")
    return {"quick": quick_id, "passed": not problems, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("preflight", help="check the GSD installation and workflow gates")
    seed_parser = sub.add_parser("seed", help="blocked: upstream execution gates do not enforce required protections")
    seed_parser.add_argument("plan", type=Path)
    seed_parser.add_argument("--source", default="autonomous loop roadmap intake")
    check_parser = sub.add_parser("check-phase", help="recheck a phase immediately before execution")
    check_parser.add_argument("plan", type=Path)
    check_parser.add_argument("--source", default="autonomous loop roadmap intake")
    check_parser.add_argument("--phase", required=True)
    gates = sub.add_parser("check-gates", help="check the gates for one phase, or the review of one quick task")
    target = gates.add_mutually_exclusive_group(required=True)
    target.add_argument("--phase")
    target.add_argument("--quick", help="quick task id")
    gates.add_argument("--stage", choices=("plan", "complete"), help="required with --phase")
    args = parser.parse_args(argv)
    if args.command == "check-gates" and args.phase is not None and args.stage is None:
        gates.error("--stage is required with --phase")

    try:
        root = repo_root()
        if args.command == "preflight":
            result = preflight(root)
            print(json.dumps(result, indent=2))
            return 0 if result["ok"] else 1
        if args.command == "check-phase":
            result = check_phase(root, args.plan, args.source, args.phase)
            print(json.dumps(result, indent=2))
            return 0 if result["machine_ready"] else 1
        if args.command == "check-gates":
            if args.quick is not None:
                result = check_quick(root, args.quick)
            else:
                result = check_gates(root, args.phase, args.stage)
            print(json.dumps(result, indent=2))
            return 0 if result["passed"] else 1
        print(json.dumps(seed(root, args.plan, args.source), indent=2))
        return 0
    except (LoopError, json.JSONDecodeError, OSError) as error:
        print(f"gsd_autoloop: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
