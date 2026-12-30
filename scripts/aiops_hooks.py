#!/usr/bin/env python3
"""Copilot runtime hooks that enforce the phase gates (registered in .github/hooks/aiops-gates.json).

``preToolUse`` denies starting a GSD phase execution or completing a phase unless
the matching gate in ``gsd_autoloop.py`` passes, denies listing a quick task as
completed unless its independent review passes, denies pushing, opening a pull
request or ``task_complete`` while the files record unpassed work as complete,
denies switching GSD auto mode on
and denies writing review receipts. ``subagentStart`` gives every custom agent the
project rules. ``subagentStop`` records that a ``gsd-code-reviewer`` agent ran and
what it reviewed.

Unrelated tool calls produce no output. A gate that cannot be evaluated denies; if
the gate itself fails to run, only an edit that repairs its two scripts is allowed.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import gsd_autoloop
except Exception:  # noqa: BLE001 - every gate then fails, which leaves only the repair edit (see _repair_only)
    gsd_autoloop = None

AUTO_CONFIG = re.compile(r"\"(?:auto_advance|_auto_chain_active)\"\s*:\s*true\b")
RECEIPT = "REVIEW-RECEIPT"
RECEIPT_WRITE = re.compile(r"(?:>|\btee\b|\b(?:cp|mv|sed|python3?|node|perl|truncate)\b)[^\n;|&]*REVIEW-RECEIPT")
PHASE_PATH = re.compile(r"\.planning/phases/(\d+(?:\.\d+)*)-")
REVIEW_FILE = re.compile(r"\.planning/(?:phases/[^/]+/\d+(?:\.\d+)*|quick/[^/]+/\d{6}-[a-z0-9]+)-REVIEW\.md$")
# A gsd-tools invocation in command position, so that searching for these strings is not an attempt to run them.
GSD_CALL = (
    r"(?:^|[\n;&|({]|\$\()\s*"
    r"(?:node\s+\S*gsd-tools(?:\.cjs)?|(?:node\s+)?[\"']?\$\{?GSD_TOOLS\}?|\S*gsd_run|gsd-tools)[\"']?\s+(?:query\s+)?"
)
EXECUTE = re.compile(GSD_CALL + r"init[ .]execute-phase\b([^\n;|&]*)")
COMPLETE = re.compile(GSD_CALL + r"phase[ .]complete\b([^\n;|&]*)")
# The arguments are captured in a lookahead, so one match cannot swallow a later call. Quoted strings and escapes are
# skipped whole, so a separator inside --task cannot hide a later --quick-id.
APPEND = re.compile(GSD_CALL + r"quick-tasks-append\b(?=((?:\"(?:\\[\s\S]|[^\"\\])*\"|'[^']*'|\\[\s\S]|[^\n;|&\"'\\])*))")
AUTO_MODE = re.compile(GSD_CALL + r"config-set\s+workflow\.(?:auto_advance|_auto_chain_active)\s+[\"']?true\b")
# Where completed work is claimed or published. The files are checked there, however they were written.
BOUNDARY_TOOLS = {"task_complete", "create_pull_request"}
# One shell argument, possibly quoted.
ARGUMENT = r"""(?:\\.|"(?:\\.|[^"\\])*"|'[^']*'|[^\s"';&|\\])+"""
PUBLISH = re.compile(
    r"\bgit(?:\s+(?:(?:-[Cc]|--git-dir|--work-tree|--namespace)\s+" + ARGUMENT + r"|-{1,2}\w[\w-]*(?:=" + ARGUMENT
    + r")?))*\s+push\b|\bgh(?:\s+(?:-R|--repo)(?:\s+|=)" + ARGUMENT + r")?\s+pr(?:\s+(?:-R|--repo)(?:\s+|=)" + ARGUMENT
    + r")?\s+(?:create|new|merge)\b"
)
INERT = re.compile(r"\s*(?:grep|rg|echo|git[ \t]+commit)[ \t]")
# Quoted spans that expand nothing, and escaped characters.
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\$`])*\"|\\.")
RERUN_REVIEW = "If a reviewer ran and left no receipt, run a new one (at most three attempts); never write the receipt."


def _phase_argument(rest: str, command: str) -> str | None:
    """The phase number a gsd-tools call names, following a shell variable assigned in the same command."""
    for token in rest.replace(")", " ").split():
        token = token.strip("\"'")
        variable = re.fullmatch(r"\$\{?([A-Za-z_]+)\}?", token)
        if variable:
            assigned = re.search(rf"\b{variable.group(1)}=[\"']?(\d+(?:\.\d+)*)", command)
            if assigned:
                return assigned.group(1)
        if re.fullmatch(r"\d+(?:\.\d+)*", token):
            return token
    return None


def _gate(root: Path, phase: str | None, stage: str) -> str | None:
    if phase is None:
        return f"Run this with the literal phase number so the {stage} gate can check it."
    try:
        result = gsd_autoloop.check_gates(root, phase, stage)
    except Exception as error:  # noqa: BLE001 - an unevaluated gate must deny
        return f"The {stage} gate for phase {phase} could not be evaluated: {error}"
    if result["passed"]:
        return None
    problems = "; ".join(result["problems"][:8])
    return f"The {stage} gate for phase {phase} fails: {problems}. Resolve these; do not work around the gate."


def _quick_ids(arguments: str, command: str) -> list[str]:
    """The quick ids a quick-tasks-append call names; one that cannot be read literally is empty."""
    tokens = shlex.split(arguments.replace("\\\n", ""))
    ids = []
    for index, token in enumerate(tokens):
        flag, equals, value = token.partition("=")
        if flag != "--quick-id":
            continue
        if not equals:
            value = tokens[index + 1] if index + 1 < len(tokens) else ""
        value = value.rstrip(")")
        variable = re.fullmatch(r"\$\{?([A-Za-z_]\w*)\}?", value)
        if variable:
            # Every assignment must agree, or the hook could check a different task than the shell appends.
            assigned = set(re.findall(rf"\b{variable.group(1)}=[\"']?([^\s\"';&|)]*)", command))
            value = assigned.pop() if len(assigned) == 1 else ""
        ids.append(value if gsd_autoloop.QUICK_ID.fullmatch(value) else "")
    return ids


def _quick_gate(root: Path, arguments: str, command: str) -> str | None:
    """Deny listing a quick task as completed unless its independent review passes."""
    advice = (
        "Run a gsd-code-reviewer agent that writes <quick_id>-REVIEW.md in the task directory, "
        f"commit it with its receipt, then append. {RERUN_REVIEW}"
    )
    try:
        if "--quick-id" not in command:
            # fast.md's rule: without a quick task, and so without a review, only a trivial change.
            # Name the merge format: with -m, the log.diffMerges setting decides it and can empty the list.
            names = gsd_autoloop._git(
                root, "log", "-1", "--first-parent", "--diff-merges=first-parent", "--format=", "--name-only", "HEAD"
            ).splitlines()
            if len(gsd_autoloop._reviewable(filter(None, names))) <= 3:
                return None
            return "HEAD changes more than 3 reviewable files: use /gsd-quick, which can be independently reviewed."
        ids = _quick_ids(arguments, command)
        if not ids or not all(ids):
            problems = ["no literal --quick-id can be read from the command; pass the id itself"]
        else:
            problems = [item for quick_id in ids for item in gsd_autoloop.check_quick(root, quick_id)["problems"]]
    except Exception as error:  # noqa: BLE001 - an unevaluated gate must deny
        return f"The quick-task review gate could not be evaluated: {error}. {advice}"
    return f"The quick-task review gate fails: {'; '.join(problems[:8])}. {advice}" if problems else None


def _listed_gate(root: Path, *, publishing: bool) -> str | None:
    """Deny publishing or completing while the files claim unfinished work as complete."""
    try:
        try:
            start = gsd_autoloop._git(root, "merge-base", "origin/main", "HEAD")
        except gsd_autoloop.LoopError:
            if publishing:
                return (
                    "Publishing needs origin/main to compare completion records: run `git fetch origin main` "
                    "(add --unshallow for a shallow clone)."
                )
            start = "HEAD"  # no baseline: judge uncommitted records, so a run can still end; CI judges the rest
        problems = gsd_autoloop.check_listed(root, start, publishing=publishing)
    except Exception as error:  # noqa: BLE001 - an unevaluated gate must deny
        return f"The completion boundary gate could not be evaluated: {error}"
    if not problems:
        return None
    commit_hint = " Commit the removal before pushing." if publishing else ""
    return (
        f"Work recorded as complete has not passed its gate: {'; '.join(problems[:8])}. Obtain the missing review or "
        f"verification. {RERUN_REVIEW} If that is not possible, remove the row or phase mark and report the blocker."
        f"{commit_hint}"
    )


def _inert(command: str) -> bool:
    """A single search, echo or commit whose quoted text cannot run. Anything less clear is not inert."""
    if not INERT.match(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    # rg runs the program these options name.
    if any(word.startswith(("--pre", "--hostname-bin")) for word in words):
        return False
    # Newlines and comments count only outside quotes, where they could start or hide another command.
    return not re.search(r"[\n#;&|<>()`$'\"{}]", QUOTED.sub(" ", command))


def deny_reason(root: Path, tool: str, args: dict[str, Any]) -> str | None:
    if tool in BOUNDARY_TOOLS:
        return _listed_gate(root, publishing=tool == "create_pull_request")
    if tool in {"bash", "powershell"}:
        command = str(args.get("command", ""))
        if RECEIPT_WRITE.search(command):
            return "Review receipts are written only by the runtime when a gsd-code-reviewer agent finishes."
        if tool == "bash" and _inert(command):
            return None
        if AUTO_MODE.search(command):
            return "GSD auto mode approves human checkpoints itself and stays off in this repository."
        joined = command.replace("\\\n", " ")
        # Read escaped quotes both ways: a push nested in a quoted shell command spells its quotes as \".
        if PUBLISH.search(joined) or PUBLISH.search(joined.replace('\\"', '"')):
            reason = _listed_gate(root, publishing=True)
            if reason:
                return reason
        for pattern, stage in ((EXECUTE, "plan"), (COMPLETE, "complete")):
            for match in pattern.finditer(command):
                reason = _gate(root, _phase_argument(match.group(1), command), stage)
                if reason:
                    return reason
        for match in APPEND.finditer(command):
            reason = _quick_gate(root, match.group(1), command)
            if reason:
                return reason
    elif tool in {"edit", "create", "str_replace_editor"}:
        path = str(args.get("path", ""))
        written = f"{args.get('new_str', '')}{args.get('file_text', '')}"
        if RECEIPT in Path(path).name:
            return "Review receipts are written only by the runtime when a gsd-code-reviewer agent finishes."
        if path.endswith(".planning/config.json") and AUTO_CONFIG.search(written):
            return "GSD auto mode approves human checkpoints itself and stays off in this repository."
    elif tool == "task" and args.get("agent_type") == "gsd-executor":
        prompt = str(args.get("prompt", ""))
        match = PHASE_PATH.search(prompt)
        if match:
            return _gate(root, match.group(1), "plan")
        if ".planning/quick/" not in prompt:
            # A continuation must name its phase, so that recovery cannot skip the gate.
            return "Name the plan's .planning/phases/ or .planning/quick/ directory in the executor prompt."
    return None


def _policy(root: Path) -> str:
    skill = root / ".github" / "skills" / "aiops-delegated-policy" / "SKILL.md"
    return skill.read_text(encoding="utf-8").split("\n---\n", 1)[-1].strip()


def _reviews(root: Path) -> dict[str, str]:
    names = [
        str(path.relative_to(root))
        for pattern in (".planning/phases/*/*-REVIEW.md", ".planning/quick/*/*-REVIEW.md")
        for path in root.glob(pattern)
        if REVIEW_FILE.search(path.relative_to(root).as_posix())
    ]
    return dict(zip(names, gsd_autoloop._blobs(root, names), strict=True))


def _snapshot(root: Path, session_id: str, agent_id: str) -> Path:
    # One per reviewer run, so overlapping reviewers cannot erase each other's start.
    name = f"aiops-reviews-{re.sub(r'[^A-Za-z0-9-]', '', f'{session_id}-{agent_id}')}.json"
    return root / gsd_autoloop._git(root, "rev-parse", "--git-path", name)


def _state(root: Path) -> dict[str, Any]:
    """The commit and uncommitted file contents when a reviewer starts, plus the existing reviews."""
    dirty = gsd_autoloop._git(root, "diff", "--name-only", "HEAD").splitlines()
    dirty += gsd_autoloop._git(root, "ls-files", "--others", "--exclude-standard").splitlines()
    present = [name for name in dirty if (root / name).is_file()]
    return {
        "head": gsd_autoloop._git(root, "rev-parse", "HEAD"),
        # A deleted file has no contents, so it never counts as unchanged if it reappears during the review.
        "dirty": dict.fromkeys(dirty) | dict(zip(present, gsd_autoloop._blobs(root, present), strict=True)),
        "reviews": _reviews(root),
    }


def _unchanged(root: Path, start: dict[str, Any]) -> set[str]:
    """Files whose contents are what they were when the reviewer started."""
    listing = gsd_autoloop._git(root, "ls-tree", "-r", start["head"]).splitlines()
    before = {line.split("\t", 1)[1]: line.split()[2] for line in listing}
    before.update(start["dirty"])
    present = [name for name in before if (root / name).is_file()]
    return {name for name, blob in zip(present, gsd_autoloop._blobs(root, present), strict=True) if before[name] == blob}


def _record_reviews(root: Path, session_id: str, agent_id: str, response: str) -> None:
    """Receipt only reviews this reviewer run wrote: changed since it started and named in its reply."""
    snapshot = _snapshot(root, session_id, agent_id)
    if not snapshot.is_file():
        return
    start = json.loads(snapshot.read_text(encoding="utf-8"))
    snapshot.unlink()
    for name, blob in _reviews(root).items():
        if start["reviews"].get(name) != blob and Path(name).name in response:
            gsd_autoloop.record_review(root, root / name, agent_id, _unchanged(root, start))


def handle(event: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    root = gsd_autoloop.repo_root(Path(payload.get("cwd") or "."))
    reviewer = payload.get("agentName") == "gsd-code-reviewer"
    if event == "preToolUse":
        args = payload.get("toolArgs")
        if isinstance(args, str):
            args = json.loads(args)
        reason = deny_reason(root, str(payload.get("toolName", "")), args if isinstance(args, dict) else {})
        return {"permissionDecision": "deny", "permissionDecisionReason": reason} if reason else None
    if event == "subagentStart":
        if reviewer:
            snapshot = _snapshot(root, str(payload.get("sessionId", "")), str(payload.get("agentId", "")))
            snapshot.write_text(json.dumps(_state(root)), encoding="utf-8")
        return {"additionalContext": _policy(root)}
    if event == "subagentStop" and reviewer:
        _record_reviews(
            root, str(payload.get("sessionId", "")), str(payload.get("agentId", "")), str(payload.get("response", ""))
        )
    return None


def main(argv: list[str]) -> int:
    import aiops_hook_launcher  # the launcher owns the repair-only rule, so it also covers this entry point

    return aiops_hook_launcher.run(argv, lambda: handle)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
