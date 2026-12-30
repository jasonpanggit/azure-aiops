"""Run the gate hook; if it cannot run, deny everything except the edit that repairs it.

Kept small and free of project imports, so that it still works when ``aiops_hooks.py``
or ``gsd_autoloop.py`` is broken.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
REPAIRABLE = ("aiops_hooks.py", "gsd_autoloop.py")


def repair_only(payload: dict[str, Any], error: BaseException) -> dict[str, str] | None:
    """Allow only an edit of a gate script, or the creation of a missing one, and deny everything else."""
    args = payload.get("toolArgs")
    try:
        args = json.loads(args) if isinstance(args, str) else args
    except ValueError:
        args = None
    path = str(args.get("path", "")) if isinstance(args, dict) else ""
    if path and Path(path).resolve() in {SCRIPTS / name for name in REPAIRABLE}:
        tool = payload.get("toolName")
        if tool in {"edit", "str_replace_editor"} or (tool == "create" and not Path(path).exists()):
            return None
    reason = (
        f"The gate hook failed ({type(error).__name__}: {error}). Until it runs again, only an edit that repairs "
        "scripts/aiops_hooks.py or scripts/gsd_autoloop.py is allowed."
    )
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


def run(argv: list[str], load: Callable[[], Callable[[str, dict[str, Any]], dict[str, Any] | None]]) -> int:
    payload = json.load(sys.stdin)
    try:
        output = load()(argv[0], payload)
    except (Exception, SystemExit) as error:
        if argv[0] != "preToolUse":
            raise
        output = repair_only(payload, error)
    if output:
        print(json.dumps(output))
    return 0


def _load() -> Callable[[str, dict[str, Any]], dict[str, Any] | None]:
    sys.path.insert(0, str(SCRIPTS))
    import aiops_hooks

    return aiops_hooks.handle


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:], _load))
