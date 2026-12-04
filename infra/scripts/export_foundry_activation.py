#!/usr/bin/env python3
"""Export the running API's pinned Foundry activation as Terraform variables.

Migration helper for ``foundry_specialist_activation_target = "preserve"``: it
carries the exact provider versions already serving production across a
release that has not yet republished the specialists. Nothing is invented; an
incomplete or unpinned mapping is refused rather than exported.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "src" / "operations" / "specialists.v1.json"
DEFAULT_OUTPUT = REPO_ROOT / "infra" / "terraform" / "foundry-preserved-activation.auto.tfvars.json"
VALIDATED_SOURCES = frozenset({"validated_promotion", "validated_rollback"})
ENV_QUERY = "properties.template.containers[0].env"


class ExportError(ValueError):
    """The running revision does not expose a complete pinned activation."""


def manifest_specialist_ids(path: Path = MANIFEST) -> list[str]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    return sorted(str(item["id"]) for item in manifest["specialists"])


def _environment(entries: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    values: dict[str, str] = {}
    for entry in entries:
        name = entry.get("name")
        if isinstance(name, str) and isinstance(entry.get("value"), str):
            values[name] = entry["value"]
    return values


def build_preserved_activation(
    entries: Iterable[Mapping[str, Any]], specialist_ids: Iterable[str]
) -> dict[str, Any]:
    env = _environment(entries)
    source = env.get("AIOPS_SPECIALIST_ACTIVATION_SOURCE", "")
    if source not in VALIDATED_SOURCES:
        raise ExportError("The running API is not serving a validated specialist mapping.")
    try:
        raw = json.loads(env.get("FOUNDRY_SPECIALISTS_JSON", ""))
    except json.JSONDecodeError as exc:
        raise ExportError("FOUNDRY_SPECIALISTS_JSON is missing or invalid.") from exc
    expected = sorted(specialist_ids)
    if not isinstance(raw, dict) or sorted(raw) != expected:
        raise ExportError("The running mapping does not cover exactly the manifest specialists.")
    specialists: dict[str, dict[str, str]] = {}
    for specialist_id, item in raw.items():
        if not isinstance(item, dict):
            raise ExportError(f"Specialist {specialist_id} has an invalid mapping.")
        name, version, item_source = (str(item.get(key) or "") for key in ("name", "version", "source"))
        if not name or not version or item_source not in VALIDATED_SOURCES:
            raise ExportError(f"Specialist {specialist_id} is not pinned to a validated version.")
        specialists[specialist_id] = {"name": name, "version": version, "source": item_source}
    coordinator_name = env.get("FOUNDRY_AGENT_NAME", "")
    coordinator_version = env.get("FOUNDRY_AGENT_VERSION", "")
    if not coordinator_name or not coordinator_version:
        raise ExportError("The coordinator is not pinned to a provider version.")
    return {
        "foundry_specialist_activation_target": "preserve",
        "foundry_preserved_activation": {
            "activation_source": source,
            "coordinator": {
                "name": coordinator_name,
                "version": coordinator_version,
                "source": "coordinator_pinned",
            },
            "specialists": specialists,
        },
    }


def _read_environment(resource_group: str, app_name: str) -> list[dict[str, Any]]:
    result = subprocess.run(
        [
            "az", "containerapp", "show", "--resource-group", resource_group,
            "--name", app_name, "--query", ENV_QUERY, "--output", "json",
        ],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--app-name", required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    try:
        payload = build_preserved_activation(
            _read_environment(args.resource_group, args.app_name), manifest_specialist_ids()
        )
    except (ExportError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        print(f"export_foundry_activation: {exc}", file=sys.stderr)
        return 1
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.output} ({len(payload['foundry_preserved_activation']['specialists'])} specialists)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
