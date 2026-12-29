"""Every validator command written in a Phase 03.8 plan must parse against the schema registry.

Known-invalid commands are recorded in ``plan_command_baseline.json`` and may only shrink: a new
invalid command fails, an edited or duplicated one fails until the baseline is updated in review,
and a baseline entry that has been fixed or removed must be deleted. Plans hashed by the 13.1
verifier (those with a SUMMARY) are not edited casually, which is why a baseline exists instead of
a bulk rewrite.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from scripts import validate_native_fabric_live as v

ROOT = Path(__file__).resolve().parents[2]
PHASE = ROOT / ".planning" / "phases" / "03.8-native-fabric-iq-adoption"
REGISTRY = json.loads((ROOT / "evals" / "phase_03_8" / "live-validator-schemas.v1.json").read_text())
BASELINE_PATH = Path(__file__).with_name("plan_command_baseline.json")
INVOCATION = re.compile(r"validate_native_fabric_live\.py\s+([^\s`]+)((?:(?!&&|\||;)[^`\n])*)")
VERB_SHAPED = re.compile(r"[A-Za-z][A-Za-z_-]*")


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in re.split(r"[>)<]", text)[0].split():
        raw = raw.strip("'\"")
        if raw.startswith("--") and "=" in raw:
            tokens.extend(raw.split("=", 1))
        else:
            tokens.append(raw)
    return tokens


def _errors(verb: str, tokens: list[str]) -> list[str]:
    spec = REGISTRY["verbs"][verb]
    flags: dict[str, str] = spec["flags"]
    seen: set[str] = set()
    errors: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("--"):
            if token not in flags:
                errors.append(f"unknown {token}")
            else:
                seen.add(token)
                if flags[token] != "switch":
                    index += 1
                    if index >= len(tokens) or tokens[index].startswith("--"):
                        errors.append(f"no value {token}")
                        index -= 1
                    elif flags[token].startswith("enum:") and tokens[index] not in flags[token][5:].split("|"):
                        errors.append(f"bad enum {token} {tokens[index]}")
        else:
            errors.append(f"stray argument {token}")
        index += 1
    errors += [f"missing {flag}" for flag in spec["required"] if flag not in seen]
    errors += [f"missing {flag}" for flag in spec["mandatory_switches"] if flag not in seen]
    if not errors:
        try:
            v.build_parser(verb, spec).parse_args(tokens)
        except v._UsageError:
            errors.append("unparseable arguments (value or enum rejected by the validator parser)")
    return sorted(set(errors))


def _invalid_commands() -> Counter[str]:
    found: Counter[str] = Counter()
    for plan in sorted(PHASE.glob("03.8-*-PLAN.md")):
        text = re.sub(r"\\\n\s*", " ", plan.read_text())
        for match in INVOCATION.finditer(text):
            verb = match.group(1)
            tokens = _tokens(match.group(2))
            if verb not in REGISTRY["verbs"]:
                if not VERB_SHAPED.fullmatch(verb):
                    continue  # a path or file list that mentions the script, not an invocation
                errors = [f"unknown verb {verb}"]
            else:
                errors = _errors(verb, tokens)
            if errors:
                identity = hashlib.sha256(" ".join([verb, *tokens]).encode()).hexdigest()[:8]
                found[f"{plan.name}|{verb}|{'; '.join(errors)}|{identity}"] += 1
    return found


def _baseline() -> Counter[str]:
    return Counter(json.loads(BASELINE_PATH.read_text()))


def test_no_new_invalid_plan_commands() -> None:
    new = _invalid_commands() - _baseline()
    assert not new, "plan commands that do not parse against the registry:\n" + "\n".join(sorted(new.elements()))


def test_baseline_only_lists_commands_that_are_still_invalid() -> None:
    stale = _baseline() - _invalid_commands()
    assert not stale, "fixed or edited commands still in the baseline; update it:\n" + "\n".join(sorted(stale.elements()))


def test_the_parser_flags_the_common_plan_mistakes() -> None:
    errors = _errors("stage-start", _tokens("--stage canary3"))
    assert "bad enum --stage canary3" in errors and "missing --image" in errors
    assert "no value --stage" in _errors("stage-start", _tokens("--stage --image x"))
    assert "stray argument shadow" in _errors("stage-start", _tokens("--stage shadow shadow"))
    assert not [e for e in _errors("stage-start", _tokens("--stage=shadow")) if e.startswith(("unknown", "stray", "no value", "bad enum"))]
