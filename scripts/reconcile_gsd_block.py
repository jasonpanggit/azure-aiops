#!/usr/bin/env python3
"""Detect and restore drift in the GSD installer-managed instruction block.

Every GSD install or update rewrites the block between the installer markers in
``AGENTS.md`` and ``.github/copilot-instructions.md`` from the installer's own
template. The approved block is committed in ``.github/gsd-managed-block.md``.

Without ``--apply`` this only reports. ``--apply`` restores the approved block
where the current block is exactly the known installer block, and writes nothing
at all if any file differs in another way.

Exit status: 0 approved, 1 installer block restorable, 2 unexpected difference.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

OPEN = "<!-- GSD Configuration \u2014 managed by gsd-core installer -->"
CLOSE = "<!-- /GSD Configuration -->"
BASELINE = ".github/gsd-managed-block.md"
TARGETS = ("AGENTS.md", ".github/copilot-instructions.md")
# SHA-256 of the block written by the installer versions this repository has reviewed.
# A new GSD version with a different template is reported, never overwritten.
INSTALLER_BLOCKS = {"5dd1f06ce4726c2d25636f57a557809635dee777763009008479a8326a7b9c19": "gsd-core 1.24.0"}


def _read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def _block(text: str) -> tuple[str | None, str]:
    """Return the managed block, or None and the reason it cannot be identified."""
    # Only whole lines are markers: the policy text also quotes them inline.
    opens, closes = (
        [match.start() for match in re.finditer(rf"^{re.escape(marker)}(?=\r?$)", text, re.MULTILINE)]
        for marker in (OPEN, CLOSE)
    )
    if len(opens) != 1 or len(closes) != 1:
        return None, f"expected one opening and one closing marker line, found {len(opens)} and {len(closes)}"
    if closes[0] < opens[0]:
        return None, "closing marker comes before the opening marker"
    return text[opens[0] : closes[0] + len(CLOSE)], ""


def assess(root: Path) -> dict[str, tuple[str, str]]:
    """Map each instruction file to ``(state, detail)``."""
    approved, reason = _block(_read(root / BASELINE))
    if approved is None:
        raise ValueError(f"{BASELINE}: {reason}")
    results: dict[str, tuple[str, str]] = {}
    for name in TARGETS:
        path = root / name
        if not path.is_file():
            results[name] = ("unexpected", "file is missing")
            continue
        text = _read(path)
        block, reason = _block(text)
        if block is None:
            results[name] = ("unexpected", reason)
        elif text.count("\n## Continuation and approval policy\n") != 1:
            results[name] = ("unexpected", "expected one 'Continuation and approval policy' section")
        elif block == approved:
            results[name] = ("approved", "")
        else:
            version = INSTALLER_BLOCKS.get(hashlib.sha256(block.encode()).hexdigest())
            results[name] = (
                ("installer", f"block restored by {version}")
                if version
                else ("unexpected", "managed block differs from both the approved and known installer blocks")
            )
    claude = root / "CLAUDE.md"
    if not claude.is_file() or "@.github/copilot-instructions.md" not in _read(claude).splitlines():
        results["CLAUDE.md"] = ("unexpected", "import of .github/copilot-instructions.md is missing")
    return results


def restore(root: Path, names: list[str]) -> None:
    approved, _ = _block(_read(root / BASELINE))
    for name in names:
        path = root / name
        text = _read(path)
        current, _ = _block(text)
        assert approved is not None and current is not None
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(text.replace(current, approved, 1))


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="restore the approved block over the installer block")
    args = parser.parse_args(argv)
    root = root or Path(__file__).resolve().parents[1]
    try:
        results = assess(root)
    except (OSError, ValueError) as error:
        print(f"reconcile_gsd_block: {error}", file=sys.stderr)
        return 2
    drift = {name: result for name, result in results.items() if result[0] != "approved"}
    for name, (state, detail) in drift.items():
        print(f"{state.upper()} {name}: {detail}")
    if not drift:
        return 0
    if any(state == "unexpected" for state, _ in drift.values()):
        print("Nothing changed. Review the difference and reconcile it by hand with the owner.")
        return 2
    if not args.apply:
        print("Run with --apply to restore the approved block.")
        return 1
    restore(root, list(drift))
    print(f"Restored the approved block in: {', '.join(drift)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
