#!/usr/bin/env python3
"""Read a Fabric Data Agent's identity and public definition without changing it."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fabric.auth import FabricAuthConfig, build_credential, validate_setup_fabric_auth
from fabric.data_agent_manager import DataAgentManager
from fabric.deployment_bindings import validate_setup_fabric_targets
from fabric.fabric_client import FabricClient, canonical_fabric_id


def main(argv: list[str] | None = None) -> int:
    """Inspect an explicitly identified agent using the selected Fabric config."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fabric-config", default=os.environ.get("AIOPS_FABRIC_CONFIG", "")
    )
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument(
        "--item-id", help="Data Agent item UUID in the configured workspace."
    )
    selector.add_argument(
        "--name", help="Exact Data Agent display name in the configured workspace."
    )
    parser.add_argument(
        "--include-definition",
        action="store_true",
        help="Include the full encoded definition, which may contain sensitive content.",
    )
    args = parser.parse_args(argv)

    if not args.fabric_config.strip():
        print(
            "error: set --fabric-config or AIOPS_FABRIC_CONFIG to the deployment config",
            file=sys.stderr,
        )
        return 1
    config_path = Path(args.fabric_config)
    if not config_path.is_file():
        print(f"error: {config_path} not found", file=sys.stderr)
        return 1
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("fabric"), dict):
        print("error: Fabric config must contain a fabric mapping", file=sys.stderr)
        return 1
    fabric_cfg = raw["fabric"]
    auth_cfg = fabric_cfg.get("auth")
    if auth_cfg is not None and not isinstance(auth_cfg, dict):
        print("error: fabric.auth must be a mapping", file=sys.stderr)
        return 1
    try:
        workspace_id = canonical_fabric_id(
            fabric_cfg.get("workspace_id"), "fabric.workspace_id"
        )
        item_id = (
            canonical_fabric_id(args.item_id, "Data Agent item ID")
            if args.item_id is not None
            else ""
        )
        if args.name is not None and not args.name.strip():
            raise ValueError("Data Agent name must be nonempty")
    except (TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    auth = FabricAuthConfig.from_mapping(auth_cfg or {})
    try:
        validate_setup_fabric_auth(auth)
        validate_setup_fabric_targets(workspace_id)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    credential = build_credential(auth)
    client = FabricClient(credential)
    try:
        manager = DataAgentManager(client, workspace_id)
        try:
            item = manager.resolve(item_id=item_id, display_name=args.name or "")
            if item is None:
                print(
                    "error: Data Agent not found or accessible in the selected workspace",
                    file=sys.stderr,
                )
                return 1
            definition = manager.get_definition(item["id"])
        except (TypeError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        parts = []
        for part in definition["parts"]:
            content = base64.b64decode(part["payload"], validate=True)
            parts.append(
                {
                    "path": part["path"],
                    "payloadType": part["payloadType"],
                    "sizeBytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            )
        result = {
            "item": {
                key: item[key] for key in ("id", "workspaceId", "displayName", "type")
            },
            "parts": parts,
        }
        if args.include_definition:
            result["definition"] = definition
        print(json.dumps(result, indent=2))
        return 0
    finally:
        client.http.close()


if __name__ == "__main__":
    raise SystemExit(main())
