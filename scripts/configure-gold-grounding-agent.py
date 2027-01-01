#!/usr/bin/env python3
"""Stage and optionally publish the code-reviewed AI Ops Data Agent definition."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fabric.auth import FabricAuthConfig, build_credential
from fabric.data_agent_manager import (
    DataAgentManager,
    hydrate_data_agent_table_selection,
)
from fabric.fabric_client import FabricClient
from fabric.gold_grounding_definition import (
    GOLD_GROUNDING_FEW_SHOTS,
    GOLD_GROUNDING_TABLES,
    add_exposure_tables,
    add_path_tracing,
    add_relationship_guidance,
    build_gold_grounding_definition,
    published_description,
    restore_definition,
)
from fabric.lakehouse_manager import LakehouseManager

DESCRIPTION = (
    "Read-only Gold and deterministic ontology evidence for Operations Copilot. "
    "Advisory only; unified inventory remains the resource-identity authority."
)


def main() -> int:
    """Configure the existing Gold-grounding Data Agent from repository contracts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fabric-config", default="fabric.config.yaml")
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish only after the staged definition has been reviewed.",
    )
    # No default: a bare --publish must not replace the live agent.
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--full-definition",
        action="store_true",
        help="Replace the agent with the repository's full Gold definition.",
    )
    mode.add_argument(
        "--relationship-guidance",
        action="store_true",
        help="Add only the relationship guidance to the live definition.",
    )
    mode.add_argument(
        "--exposure-tables",
        action="store_true",
        help="Add the two exposure tables to the guided two-table definition.",
    )
    mode.add_argument(
        "--path-tracing",
        action="store_true",
        help="Add path guidance and one path example to the definition.",
    )
    mode.add_argument(
        "--restore",
        type=Path,
        help="Return to what was published in a --save-previous file.",
    )
    parser.add_argument(
        "--save-previous",
        type=Path,
        help="Write the live definition here before changing it (required "
        "with --relationship-guidance).",
    )
    args = parser.parse_args()
    changing_published = (
        args.relationship_guidance or args.exposure_tables or args.path_tracing
    )
    if changing_published and not args.save_previous:
        parser.error("this change requires --save-previous")
    if args.save_previous and args.save_previous.exists():
        parser.error(f"{args.save_previous} already exists; it is a revert point")

    config_path = Path(args.fabric_config)
    if not config_path.exists():
        print(f"error: {config_path} not found", file=sys.stderr)
        return 1

    raw = yaml.safe_load(config_path.read_text())
    fabric_cfg = raw.get("fabric") or {}
    workspace_id = str(fabric_cfg.get("workspace_id") or "").strip()
    lakehouse_id = str(fabric_cfg.get("lakehouse_id") or "").strip()
    lakehouse_name = str(fabric_cfg.get("lakehouse_name") or "").strip()
    agent_cfg = fabric_cfg.get("gold_grounding_agent") or {}
    item_id = str(agent_cfg.get("item_id") or "").strip()
    display_name = str(agent_cfg.get("display_name") or "AI Ops Data Agent").strip()
    if not workspace_id or not lakehouse_id:
        print(
            "error: real fabric workspace_id and lakehouse_id are required",
            file=sys.stderr,
        )
        return 1
    if not item_id:
        print(
            "error: fabric.gold_grounding_agent.item_id is required; "
            "Terraform owns the Data Agent lifecycle",
            file=sys.stderr,
        )
        return 1

    credential = build_credential(
        FabricAuthConfig.from_mapping(fabric_cfg.get("auth") or {})
    )
    client = FabricClient(credential)
    manager = DataAgentManager(client, workspace_id)
    lakehouse = LakehouseManager(client, workspace_id).resolve(
        lakehouse_id=lakehouse_id,
        lakehouse_name=lakehouse_name,
    )
    lakehouse_display_name = str(
        lakehouse.get("displayName") or lakehouse_name or "operational_context_graph"
    )
    definition = build_gold_grounding_definition(
        lakehouse_id=lakehouse_id,
        workspace_id=workspace_id,
        lakehouse_display_name=lakehouse_display_name,
    )

    item = manager.resolve(item_id=item_id)
    if item is None:
        print(
            f"error: configured Data Agent item {item_id} was not found",
            file=sys.stderr,
        )
        return 1

    agent_id = str(item["id"])
    existing_definition = manager.get_definition(agent_id)
    description = DESCRIPTION
    if args.restore:
        saved = json.loads(args.restore.read_text())
        definition = restore_definition(saved)
        description = published_description(saved)
    elif args.relationship_guidance:
        definition = add_relationship_guidance(existing_definition)
        description = published_description(existing_definition)
    elif args.exposure_tables:
        definition = add_exposure_tables(existing_definition)
        description = published_description(existing_definition)
    elif args.path_tracing:
        definition = add_path_tracing(existing_definition)
        description = published_description(existing_definition)
    else:
        definition = hydrate_data_agent_table_selection(
            definition,
            existing_definition,
            GOLD_GROUNDING_TABLES,
        )
    if args.save_previous:
        args.save_previous.write_text(json.dumps(existing_definition, indent=1))
    manager.update_definition(
        agent_id,
        definition,
        existing_definition=existing_definition,
    )
    print(f"Data Agent updated: id={agent_id} displayName={display_name}")
    if args.restore:
        print(f"Restored the draft from {args.restore}")
    elif args.relationship_guidance:
        print("Added relationship guidance; tables and instructions unchanged.")
    elif args.exposure_tables:
        print("Added the exposure tables and their guidance.")
    elif args.path_tracing:
        print("Added path guidance and one example; tables unchanged.")
    else:
        print(f"Selected tables: {', '.join(GOLD_GROUNDING_TABLES)}")
        print(f"Few-shot queries: {len(GOLD_GROUNDING_FEW_SHOTS)}")
    if args.publish:
        manager.publish(
            agent_id,
            published_description=description,
        )
        print("Published reviewed Data Agent definition.")
    else:
        print("Draft staged only; inspect the live definition before publishing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
