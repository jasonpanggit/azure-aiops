"""Decision-aware OBO branch expectations for Phase 03.8 (plan 15 review correction).

The two OBO branches (``API`` and ``GATEWAY``) are mutually exclusive and exactly
one is selected by Plan 02.  What is *true* about the repository therefore depends
on a recorded decision, not on a fixed Wave 0 snapshot.

Decision artifact (single well-known path, absent until Plan 02 records it)::

    .planning/eval/fabric-iq/obo/decision.v1.json

    {
      "schema_version": "fabric-iq-obo-decision.v1",
      "status": "APPROVED_API" | "APPROVED_GATEWAY",
      "selected_branch": "API" | "GATEWAY",
      "branches": {
        "gateway": {"files": [<file baseline>, ...]},   # exactly the GATEWAY ownership paths
        "api":     {"files": [<file baseline>, ...]}    # exactly the API ownership paths
      },
      "shared_files": ["src/api/dependencies.py", ...]   # subset of the SHARED ownership paths
    }

    <file baseline> = {"path": "...", "baseline": "EXISTING", "sha256": "<64 hex>"}
                    | {"path": "...", "baseline": "ABSENT"}

This is deliberately the same shape as the validator's ``fabric-iq-obo-design.v1``
body (``branches.<name>.files[].baseline`` with ``sha256``), so Plan 02 can mirror
its signed approval into it.  Differences, on purpose:

* baselines are computed from the *selected paths' own bytes or presence* only.  An
  ``ABSENT`` path is proven by it not existing; the validator's optional
  ``parent_manifest_sha256`` is accepted but never asserted here, because a
  parent-directory digest is invalidated by unrelated sibling files;
* the test files themselves (``tests/phase_03_8/test_*_obo.py``) are ``EXISTING``
  by presence only and are never hashed -- they are the guards, and editing them is
  not a branch change.

Expectations per state (``branch_findings``):

``NONE`` (Wave 0 reality)
    The EXISTING API-side file (``src/api/fabric_iq_auth.py``) is present, the
    branch-dedicated files (``src/api/fabric_iq_delegation.py`` and the two gateway
    files) are absent.  Any dedicated file present without a recorded decision is a
    finding ("implemented without a decision").
``API`` selected
    API files may change or appear.  Gateway dedicated files must stay absent.
``GATEWAY`` selected
    Gateway files may appear (all or none).  The API-side EXISTING file must keep
    the recorded sha256 and the API delegation file must stay absent.

In every state a hybrid (gateway files plus the API delegation file) and a partial
gateway set are findings.  Nothing here reads anything but the given ``root``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

DECISION_REL = ".planning/eval/fabric-iq/obo/decision.v1.json"
SCHEMA_VERSION = "fabric-iq-obo-decision.v1"
Selected = Literal["NONE", "API", "GATEWAY"]
_SHA256 = re.compile(r"[0-9a-f]{64}")
_STATUS = {"APPROVED_API": "API", "APPROVED_GATEWAY": "GATEWAY"}


class DecisionError(ValueError):
    """The decision artifact exists but is not a valid decision (fail closed)."""


@dataclass(frozen=True)
class FileBaseline:
    path: str
    baseline: Literal["EXISTING", "ABSENT"]
    sha256: str | None


@dataclass(frozen=True)
class Decision:
    selected: Literal["API", "GATEWAY"]
    api: Mapping[str, FileBaseline]
    gateway: Mapping[str, FileBaseline]

    def baseline(self, rel: str) -> FileBaseline:
        return {**self.api, **self.gateway}[rel]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(
    section: object, expected: Sequence[str], test_paths: frozenset[str], label: str
) -> dict[str, FileBaseline]:
    if not isinstance(section, dict) or not isinstance(section.get("files"), list):
        raise DecisionError(f"{label}: files missing")
    result: dict[str, FileBaseline] = {}
    for item in section["files"]:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise DecisionError(f"{label}: malformed file entry")
        path, baseline = item["path"], item.get("baseline")
        if path in result:
            raise DecisionError(f"{label}: duplicate path {path}")
        if baseline == "EXISTING":
            digest = item.get("sha256")
            if path in test_paths:
                digest = None  # presence only; test files are never hashed
            elif not isinstance(digest, str) or not _SHA256.fullmatch(digest):
                raise DecisionError(f"{label}: EXISTING {path} needs a sha256")
        elif baseline == "ABSENT":
            digest = None
            if "sha256" in item:
                raise DecisionError(f"{label}: ABSENT {path} must not carry a sha256")
        else:
            raise DecisionError(f"{label}: baseline of {path} must be EXISTING or ABSENT")
        result[path] = FileBaseline(path, baseline, digest)
    if set(result) != set(expected):
        raise DecisionError(f"{label}: paths are not exactly the ownership registry")
    return result


def load_decision(root: Path, ownership: Mapping[str, Sequence[str]]) -> Decision | None:
    """Return the recorded decision, ``None`` if none exists, raise if it is invalid."""

    path = root / DECISION_REL
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DecisionError("decision artifact is not valid JSON") from exc
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
        raise DecisionError("decision schema_version mismatch")
    selected = document.get("selected_branch")
    if selected not in {"API", "GATEWAY"} or _STATUS.get(document.get("status", "")) != selected:
        raise DecisionError("status and selected_branch disagree")
    shared = document.get("shared_files", [])
    if not isinstance(shared, list) or not set(shared) <= set(ownership["SHARED"]):
        raise DecisionError("shared_files must be a subset of the SHARED ownership paths")
    branches = document.get("branches")
    if not isinstance(branches, dict):
        raise DecisionError("branches missing")
    tests = frozenset(rel for rel in (*ownership["API"], *ownership["GATEWAY"]) if rel.startswith("tests/"))
    return Decision(
        selected=selected,
        api=_files(branches.get("api"), ownership["API"], tests, "api"),
        gateway=_files(branches.get("gateway"), ownership["GATEWAY"], tests, "gateway"),
    )


def selected_state(decision: Decision | None) -> Selected:
    return "NONE" if decision is None else decision.selected


def branch_paths(ownership: Mapping[str, Sequence[str]]) -> tuple[tuple[str, ...], str, str]:
    """Return (gateway production paths, API EXISTING path, API dedicated path)."""

    gateway = tuple(rel for rel in ownership["GATEWAY"] if not rel.startswith("tests/"))
    api_auth, api_delegation = (rel for rel in ownership["API"] if not rel.startswith("tests/"))
    return gateway, api_auth, api_delegation


def gateway_findings(
    root: Path, ownership: Mapping[str, Sequence[str]], decision: Decision | None
) -> list[str]:
    """Findings about the GATEWAY side given the recorded decision state."""

    gateway, _auth, api_delegation = branch_paths(ownership)
    present = [rel for rel in gateway if (root / rel).exists()]
    state = selected_state(decision)
    findings: list[str] = []
    if present not in ([], list(gateway)):
        findings.append(f"partial gateway branch: {present}")
    if present and (root / api_delegation).exists():
        findings.append("hybrid: gateway files and the API delegation file are both present")
    if state == "NONE" and present:
        findings.append(f"gateway files present without a recorded decision: {present}")
    if state == "API" and present:
        findings.append(f"gateway files present although the API branch is selected: {present}")
    if state == "GATEWAY" and (root / api_delegation).exists():
        # The API-side non-selected paths keep their recorded baseline.
        findings.append("API delegation file present although the gateway branch is selected")
    return findings


def api_findings(
    root: Path, ownership: Mapping[str, Sequence[str]], decision: Decision | None
) -> list[str]:
    """Findings about the API side given the recorded decision state."""

    gateway, api_auth, api_delegation = branch_paths(ownership)
    state = selected_state(decision)
    findings: list[str] = []
    auth = root / api_auth
    if not auth.is_file():
        findings.append(f"EXISTING API baseline file is missing: {api_auth}")
    if any((root / rel).exists() for rel in gateway) and (root / api_delegation).exists():
        findings.append("hybrid: gateway files and the API delegation file are both present")
    if state == "NONE" and (root / api_delegation).exists():
        findings.append("API delegation file present without a recorded decision")
    if state == "API" and any((root / rel).exists() for rel in gateway):
        findings.append("gateway files present although the API branch is selected")
    if state == "GATEWAY" and decision is not None and auth.is_file():
        recorded = decision.baseline(api_auth)
        if recorded.baseline != "EXISTING" or recorded.sha256 is None:
            findings.append("decision does not record an EXISTING sha256 for the non-selected API file")
        elif sha256_file(auth) != recorded.sha256:
            findings.append(f"non-selected EXISTING file changed from its recorded baseline: {api_auth}")
    return findings


def write_decision(
    root: Path,
    ownership: Mapping[str, Sequence[str]],
    selected: Literal["API", "GATEWAY"],
    *,
    api_auth_sha256: str | None = None,
) -> Path:
    """Write a valid decision artifact (used by tests that simulate Plan 02)."""

    _, api_auth, _ = branch_paths(ownership)

    def entry(rel: str, *, existing: bool, digest: str | None = None) -> dict[str, Any]:
        if not existing:
            return {"path": rel, "baseline": "ABSENT"}
        item: dict[str, Any] = {"path": rel, "baseline": "EXISTING"}
        if digest is not None:
            item["sha256"] = digest
        return item

    api_files = [
        entry(
            rel,
            existing=(rel == api_auth or rel.startswith("tests/")),
            digest=api_auth_sha256 if rel == api_auth else None,
        )
        for rel in ownership["API"]
    ]
    gateway_files = [entry(rel, existing=rel.startswith("tests/")) for rel in ownership["GATEWAY"]]
    document = {
        "schema_version": SCHEMA_VERSION,
        "status": f"APPROVED_{selected}",
        "selected_branch": selected,
        "branches": {"gateway": {"files": gateway_files}, "api": {"files": api_files}},
        "shared_files": [],
    }
    path = root / DECISION_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def build_repo(
    root: Path,
    ownership: Mapping[str, Sequence[str]],
    *,
    api_auth: bytes = b"# existing api auth\n",
    api_delegation: bool = False,
    gateway: bool = False,
) -> None:
    """Create a minimal synthetic repository in ``root`` (Wave 0 shape by default)."""

    gateway_paths, auth, delegation = branch_paths(ownership)
    (root / auth).parent.mkdir(parents=True, exist_ok=True)
    (root / auth).write_bytes(api_auth)
    if api_delegation:
        (root / delegation).write_text("# delegation\n", encoding="utf-8")
    if gateway:
        for rel in gateway_paths:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("<policies><inbound/></policies>", encoding="utf-8")
