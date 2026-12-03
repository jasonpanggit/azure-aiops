#!/usr/bin/env python3
"""Provision (create/resolve + publish) the advisory relationship-suggestion
Fabric Data Agent, pointed at this workspace's ``operational_context_graph``
lakehouse, per the user's "relationship suggestion layer" request.

This is an operator script using the repository's standard CLI and
credential-loading style.

SCOPE (read before running -- see ``docs/fabric-data-agent-relationship-suggestions.md``
for the full write-up): this script provisions the DataAgent *item* itself --
creates it (if missing) with a staged lakehouse datasource + AI instructions,
and publishes it so its MCP/runtime query endpoint becomes reachable. It does
NOT invoke the agent or write any rows to ``relationship_suggestions`` --
that query step requires either (a) the Fabric portal's chat UI against the
published agent, or (b) the ``fabric-data-agent-sdk``'s OpenAI-compatible
client, which this repo's own ``src/fabric`` package namespace-collides with
(see ``fabric.data_agent_manager``'s module docstring) and so cannot be
exercised from this repo's own scripts/tests today.

Usage:
    .venv/bin/python scripts/deploy-relationship-suggestion-agent.py --fabric-config path

The config can instead be supplied via AIOPS_FABRIC_CONFIG.

Credentials are sourced from the environment (AZURE_CLIENT_SECRET, or
whatever fabric.yaml's auth.client_secret_env names) exactly as the rest of
this repo's Fabric tooling expects -- source web/.env.local first if needed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fabric.auth import (  # noqa: E402
    FabricAuthConfig,
    build_credential,
    validate_setup_fabric_auth,
)
from fabric.data_agent_manager import DataAgentManager, ensure_data_agent  # noqa: E402
from fabric.deployment_bindings import validate_setup_fabric_targets  # noqa: E402
from fabric.fabric_client import FabricClient, canonical_fabric_id  # noqa: E402
from fabric.lakehouse_manager import LakehouseManager  # noqa: E402


def _run() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fabric-config", default=os.environ.get("AIOPS_FABRIC_CONFIG", ""))
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Also publish the data agent's staged configuration after creating/resolving it.",
    )
    parser.add_argument(
        "--replace-existing-definition",
        action="store_true",
        help="Replace an existing agent's entire staged definition after review.",
    )
    args = parser.parse_args()

    if not args.fabric_config.strip():
        print("error: set --fabric-config or AIOPS_FABRIC_CONFIG to the deployment config", file=sys.stderr)
        return 1
    config_path = Path(args.fabric_config)
    if not config_path.exists():
        print(f"error: {config_path} not found", file=sys.stderr)
        return 1

    raw = yaml.safe_load(config_path.read_text())
    if not isinstance(raw, dict) or not isinstance(raw.get("fabric"), dict):
        print("error: Fabric config must contain a fabric mapping", file=sys.stderr)
        return 1
    fabric_cfg = raw["fabric"]
    try:
        workspace_id = canonical_fabric_id(fabric_cfg.get("workspace_id"), "fabric.workspace_id")
        lakehouse_id = canonical_fabric_id(fabric_cfg.get("lakehouse_id"), "fabric.lakehouse_id")
    except (TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    lakehouse_name = str(fabric_cfg.get("lakehouse_name") or "")

    agent_cfg = fabric_cfg.get("relationship_suggestion_agent", {})
    if not isinstance(agent_cfg, dict):
        print("error: relationship_suggestion_agent must be a mapping", file=sys.stderr)
        return 1
    display_name = agent_cfg.get("display_name", "relationship_suggestion_agent")
    item_id = agent_cfg.get("item_id", "")
    if not isinstance(display_name, str) or not display_name.strip():
        print("error: relationship_suggestion_agent.display_name must be a nonempty string", file=sys.stderr)
        return 1
    if not isinstance(item_id, str):
        print("error: relationship_suggestion_agent.item_id must be a string", file=sys.stderr)
        return 1
    if item_id:
        try:
            item_id = canonical_fabric_id(item_id, "relationship_suggestion_agent.item_id")
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    raw_auth = fabric_cfg.get("auth")
    if raw_auth is not None and not isinstance(raw_auth, dict):
        print("error: fabric.auth must be a mapping", file=sys.stderr)
        return 1
    auth_cfg = FabricAuthConfig.from_mapping(raw_auth or {})
    try:
        validate_setup_fabric_auth(auth_cfg)
        validate_setup_fabric_targets(workspace_id, lakehouse_id=lakehouse_id)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    credential = build_credential(auth_cfg)
    client = FabricClient(credential)

    # Resolve the lakehouse item so we can pass its live displayName through
    # (mirrors LakehouseManager's existing resolve-by-id usage elsewhere).
    lakehouse_manager = LakehouseManager(client, workspace_id)
    lakehouse_item = lakehouse_manager.resolve(lakehouse_id=lakehouse_id, lakehouse_name=lakehouse_name)
    if not isinstance(lakehouse_item, dict):
        print("error: Lakehouse metadata must be an object", file=sys.stderr)
        return 1
    try:
        resolved_lakehouse = canonical_fabric_id(lakehouse_item.get("id"), "Lakehouse ID")
        resolved_workspace = canonical_fabric_id(lakehouse_item.get("workspaceId"), "Lakehouse workspace ID")
    except (TypeError, ValueError) as exc:
        print(f"error: invalid Lakehouse metadata: {exc}", file=sys.stderr)
        return 1
    lakehouse_display_name = lakehouse_item.get("displayName")
    if (
        resolved_lakehouse != lakehouse_id
        or resolved_workspace != workspace_id
        or lakehouse_item.get("type") != "Lakehouse"
        or not isinstance(lakehouse_display_name, str)
        or not lakehouse_display_name.strip()
    ):
        print("error: Lakehouse metadata does not match the deployment config", file=sys.stderr)
        return 1

    manager = DataAgentManager(client, workspace_id)
    print(f"Resolving/creating data agent '{display_name}' in workspace {workspace_id} ...")
    result = ensure_data_agent(
        manager,
        display_name=display_name,
        lakehouse_id=lakehouse_id,
        lakehouse_workspace_id=workspace_id,
        lakehouse_display_name=lakehouse_display_name,
        item_id=item_id,
        replace_existing_definition=args.replace_existing_definition,
    )
    agent_id = str(result["id"])
    print(f"Data agent {result['action']}: id={agent_id} displayName={result.get('displayName')}")

    if args.publish:
        if result["action"] == "resolved":
            print(
                "error: existing Data Agent was left unchanged; review its staged definition "
                "and opt in to replacement before publishing",
                file=sys.stderr,
            )
            return 1
        print("Publishing data agent staged configuration ...")
        published = manager.publish(agent_id)
        print(f"Publish complete: {published.get('id', agent_id)}")
        mcp_url = (
            f"https://api.fabric.microsoft.com/v1/mcp/workspaces/{workspace_id}"
            f"/dataagents/{agent_id}/agent"
        )
        print(f"MCP query endpoint (per Microsoft Learn's Data Agent SDK doc): {mcp_url}")

    print(
        "Set fabric.relationship_suggestion_agent.item_id: "
        f'"{agent_id}" in {config_path} to reuse this item on future runs.'
    )
    print(
        "NOTE: this script provisions the item only. Invoking the agent to "
        "actually generate suggestions currently requires the Fabric portal's "
        "chat UI or the fabric-data-agent-sdk's OpenAI-compatible client "
        "(which this repo cannot import due to a namespace collision -- see "
        "docs/fabric-data-agent-relationship-suggestions.md)."
    )
    return 0


def main() -> int:
    """Run the helper and explain Fabric's inactive-capacity error."""
    try:
        return _run()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
        try:
            payload = exc.response.json()
        except ValueError:
            raise exc from None
        if not isinstance(payload, dict) or payload.get("errorCode") != "CapacityNotActive":
            raise
        print(
            "error: Fabric returned CapacityNotActive; verify the selected workspace's "
            "capacity is active and reconcile any submitted mutation before retrying",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
