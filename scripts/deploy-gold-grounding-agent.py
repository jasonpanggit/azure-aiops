"""Verify or explicitly configure the Terraform-managed Gold Data Agent."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import httpx
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fabric.auth import FabricAuthConfig, build_credential, validate_setup_fabric_auth
from fabric.data_agent_manager import DataAgentManager, build_data_agent_definition
from fabric.deployment_bindings import validate_setup_fabric_targets
from fabric.fabric_client import FabricClient, canonical_fabric_id
from fabric.lakehouse_manager import LakehouseManager
from fabric.schema_registry import schema_for

_AGENT_NAME = "AI Ops Data Agent"
_TABLES = ("ontology_entities", "ontology_relationships")
_ROOT_PART = "Files/Config/data_agent.json"
_DRAFT_PREFIX = "Files/Config/draft/"
_NODE_KEYS = {
    "is_selected",
    "display_name",
    "type",
    "id",
    "description",
    "children",
    "data_type",
}


def _table_columns() -> dict[str, tuple[str, ...]]:
    return {table: tuple(schema_for(table).names) for table in _TABLES}


def _instructions(lakehouse_name: str) -> str:
    return (
        "You are the read-only Gold-grounding Data Agent for AI Operations. "
        "Use only ontology_entities and ontology_relationships from the configured "
        f"{lakehouse_name} Lakehouse. Answer evidence-based operational questions "
        "and include exact entity IDs, entity types, and relationship types. "
        "Do not invent resources or relationships. Inventory and scope supplied "
        "by the caller are authoritative; never extend evidence beyond the "
        "authorized resources. Never claim that a row exists unless it is returned "
        "by a query. Never modify, insert, update, or delete data. When returning "
        "structured findings, preserve one finding per cited resource and set "
        "scope_ok only when every cited resource is within the caller-authorized "
        "scope. If required evidence is unavailable, say so. For structured "
        "findings, return one compact JSON object per line, without markdown. "
        "Each object must contain finding_id, resource_ids, citations, scope_ok, "
        "degraded, degraded_reason, and summary. resource_ids must contain full "
        "Azure Resource Manager IDs supported by the evidence. Each citation "
        "must contain gold_table, row_key, as_of, and confidence: use the cited "
        "table name, its actual row resource_id, an ISO 8601 timestamp from that "
        "row, and a number between 0 and 1. Use 0 for unknown confidence. "
        "When degraded is false, degraded_reason must be the empty string and "
        "never null. "
        "Keep summary at most 240 characters. If a valid resource ID, row, or "
        "timestamp is unavailable, report the missing evidence rather than "
        "fabricating a finding."
    )


def _part_map(definition: dict[str, Any]) -> dict[str, dict[str, Any]]:
    parts = definition.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("Gold Data Agent definition must contain parts")
    result: dict[str, dict[str, Any]] = {}
    for part in parts:
        if not isinstance(part, dict):
            raise TypeError("Gold Data Agent definition contains an invalid part")
        path, payload = part.get("path"), part.get("payload")
        if (
            not isinstance(path, str)
            or not path.strip()
            or "\\" in path
            or any(segment in {"", ".", ".."} for segment in path.split("/"))
            or path in result
            or part.get("payloadType") != "InlineBase64"
            or not isinstance(payload, str)
        ):
            raise ValueError("Gold Data Agent definition contains an invalid or duplicate part")
        try:
            base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Gold Data Agent definition contains invalid base64") from exc
        result[path] = part
    return result


def _part_json(part: dict[str, Any]) -> dict[str, Any]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate JSON property")
            value[key] = item
        return value

    try:
        value = json.loads(
            base64.b64decode(part["payload"], validate=True),
            object_pairs_hook=unique_object,
        )
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Gold Data Agent definition contains invalid JSON") from exc
    if not isinstance(value, dict):
        raise TypeError("Gold Data Agent definition JSON must be an object")
    return value


def _supported_schema(value: object, kind: str, version: str) -> bool:
    return isinstance(value, str) and value in {
        version,
        (
            "https://developer.microsoft.com/json-schemas/fabric/item/"
            f"dataAgent/definition/{kind}/{version}/schema.json"
        ),
    }


def _validate_root(parts: dict[str, dict[str, Any]]) -> None:
    root = parts.get(_ROOT_PART)
    if root is None:
        raise ValueError("Gold Data Agent definition has no root configuration")
    config = _part_json(root)
    if set(config) != {"$schema"} or not _supported_schema(
        config["$schema"], "dataAgent", "2.1.0"
    ):
        raise ValueError("Gold Data Agent definition uses an unsupported schema")


def _validate_node(
    node: Any,
    *,
    expected_type: str,
    selected: bool,
    stage: str,
) -> tuple[str, list[Any]]:
    if (
        not isinstance(node, dict)
        or node.get("type") != expected_type
        or node.get("is_selected") is not selected
        or not isinstance(node.get("display_name"), str)
        or not node["display_name"].strip()
        or set(node) - _NODE_KEYS
        or not isinstance(node.get("children"), list)
    ):
        raise ValueError(f"Gold Data Agent {stage} has an invalid {expected_type} selection")
    identifier = node.get("id")
    if identifier is not None:
        try:
            canonical_fabric_id(identifier, "Data Agent selection ID")
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Gold Data Agent {stage} has an invalid Fabric-generated selection ID"
            ) from exc
    description = node.get("description")
    if description is not None and not isinstance(description, str):
        raise ValueError(f"Gold Data Agent {stage} has invalid selection description metadata")
    if "data_type" in node and (
        expected_type != "lakehouse_tables.column"
        or not isinstance(node["data_type"], str)
        or not node["data_type"].strip()
    ):
        raise ValueError(f"Gold Data Agent {stage} has invalid column type metadata")
    return node["display_name"], node["children"]


def _verify_selection(elements: Any, *, stage: str) -> None:
    expected_columns = _table_columns()
    if not isinstance(elements, list):
        raise TypeError(f"Gold Data Agent {stage} source elements must be an array")

    schemas: list[dict[str, Any]] = []
    legacy_names: set[str] = set()
    for element in elements:
        element_type = element.get("type") if isinstance(element, dict) else None
        if element_type == "schema_grouping":
            schemas.append(element)
            continue
        name, children = _validate_node(
            element,
            expected_type="lakehouse_tables.table",
            selected=False,
            stage=stage,
        )
        if name not in _TABLES or name in legacy_names or children:
            raise ValueError(f"Gold Data Agent {stage} has an invalid legacy table reference")
        legacy_names.add(name)
    if len(schemas) != 1:
        raise ValueError(f"Gold Data Agent {stage} must contain exactly one schema grouping")

    schema_name, schema_children = _validate_node(
        schemas[0],
        expected_type="schema_grouping",
        selected=False,
        stage=stage,
    )
    if schema_name != "Schemas" or len(schema_children) != 1:
        raise ValueError(f"Gold Data Agent {stage} has an unexpected schema grouping")
    schema_name, schema_children = _validate_node(
        schema_children[0],
        expected_type="lakehouse_tables.schema",
        selected=False,
        stage=stage,
    )
    if schema_name != "dbo" or len(schema_children) != 1:
        raise ValueError(f"Gold Data Agent {stage} has an unexpected table schema")
    grouping_name, table_nodes = _validate_node(
        schema_children[0],
        expected_type="table_grouping",
        selected=False,
        stage=stage,
    )
    if grouping_name != "Tables":
        raise ValueError(f"Gold Data Agent {stage} has an unexpected table grouping")

    selected_tables: set[str] = set()
    for table_node in table_nodes:
        if not isinstance(table_node, dict) or table_node.get("type") != "lakehouse_tables.table":
            raise ValueError(f"Gold Data Agent {stage} has an invalid table grouping child")
        is_selected = table_node.get("is_selected")
        if not isinstance(is_selected, bool):
            raise TypeError(f"Gold Data Agent {stage} has an invalid table selection state")
        table_name, columns = _validate_node(
            table_node,
            expected_type="lakehouse_tables.table",
            selected=is_selected,
            stage=stage,
        )
        column_names: list[str] = []
        for column_node in columns:
            if not isinstance(column_node, dict) or column_node.get("type") != "lakehouse_tables.column":
                raise ValueError(f"Gold Data Agent {stage} has an invalid column selection")
            column_selected = column_node.get("is_selected")
            if not isinstance(column_selected, bool):
                raise TypeError(f"Gold Data Agent {stage} has an invalid column selection state")
            column_name, grandchildren = _validate_node(
                column_node,
                expected_type="lakehouse_tables.column",
                selected=column_selected,
                stage=stage,
            )
            if grandchildren:
                raise ValueError(f"Gold Data Agent {stage} column selection cannot have children")
            if column_selected:
                column_names.append(column_name)
        if is_selected:
            if table_name not in expected_columns or table_name in selected_tables:
                raise ValueError(f"Gold Data Agent {stage} selects an unexpected or duplicate table")
            if (
                len(column_names) != len(expected_columns[table_name])
                or set(column_names) != set(expected_columns[table_name])
            ):
                raise ValueError(
                    f"Gold Data Agent {stage} must select exactly the canonical columns "
                    f"for {table_name}"
                )
            selected_tables.add(table_name)
        elif column_names:
            raise ValueError(f"Gold Data Agent {stage} selects columns from an unselected table")
    if selected_tables != set(_TABLES):
        raise ValueError(f"Gold Data Agent {stage} must select exactly the ontology tables")


def _verify_stage(
    definition: dict[str, Any],
    *,
    stage: str,
    workspace_id: str,
    lakehouse_id: str,
    lakehouse_name: str,
) -> None:
    if stage not in {"draft", "published"}:
        raise ValueError("Invalid Gold Data Agent stage")
    parts = _part_map(definition)
    _validate_root(parts)
    prefix = f"Files/Config/{stage}/"
    stage_path = f"{prefix}stage_config.json"
    stage_paths = [path for path in parts if path.startswith(prefix)]
    source_paths = [path for path in stage_paths if path.endswith("/datasource.json")]
    if stage_path not in parts or len(source_paths) != 1 or len(stage_paths) != 2:
        raise ValueError(
            f"Gold Data Agent {stage} must contain exactly one reviewed datasource and no extra parts"
        )
    stage_config = _part_json(parts[stage_path])
    if set(stage_config) != {"$schema", "aiInstructions"} or not _supported_schema(
        stage_config["$schema"], "stageConfiguration", "1.0.0"
    ) or (
        stage_config.get("aiInstructions") != _instructions(lakehouse_name)
    ):
        raise ValueError(f"Gold Data Agent {stage} instructions differ from the template")
    source = _part_json(parts[source_paths[0]])
    template = build_data_agent_definition(
        lakehouse_id=lakehouse_id,
        lakehouse_workspace_id=workspace_id,
        lakehouse_display_name=lakehouse_name,
        ai_instructions=_instructions(lakehouse_name),
        table_names=_TABLES,
        table_columns=_table_columns(),
    )
    template_parts = _part_map(template)
    template_source = _part_json(next(
        part for path, part in template_parts.items() if path.endswith("/datasource.json")
    ))
    allowed_source_keys = {
        "$schema",
        "artifactId",
        "workspaceId",
        "displayName",
        "type",
        "userDescription",
        "dataSourceInstructions",
        "metadata",
        "elements",
    }
    try:
        source_workspace = canonical_fabric_id(source.get("workspaceId"), "source workspace ID")
        source_lakehouse = canonical_fabric_id(source.get("artifactId"), "source Lakehouse ID")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Gold Data Agent {stage} has invalid source IDs") from exc
    if (
        source_workspace != workspace_id
        or source_lakehouse != lakehouse_id
        or source.get("displayName") != lakehouse_name
        or source.get("type") != "lakehouse_tables"
        or source.get("dataSourceInstructions") not in (None, "")
        or source.get("metadata") is not None
        or source.get("userDescription") != template_source["userDescription"]
        or set(source) - allowed_source_keys
        or not _supported_schema(source.get("$schema"), "dataSource", "1.0.0")
    ):
        raise ValueError(f"Gold Data Agent {stage} source does not match the deployment")
    _verify_selection(source.get("elements"), stage=stage)


def _non_draft_parts(definition: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        path: dict(part)
        for path, part in _part_map(definition).items()
        if not path.startswith(_DRAFT_PREFIX)
    }


def _replace_draft(
    existing: dict[str, Any],
    *,
    workspace_id: str,
    lakehouse_id: str,
    lakehouse_name: str,
) -> dict[str, Any]:
    existing_parts = _part_map(existing)
    _validate_root(existing_parts)
    desired = build_data_agent_definition(
        lakehouse_id=lakehouse_id,
        lakehouse_workspace_id=workspace_id,
        lakehouse_display_name=lakehouse_name,
        ai_instructions=_instructions(lakehouse_name),
        table_names=_TABLES,
        table_columns=_table_columns(),
    )
    draft = [
        part for path, part in _part_map(desired).items()
        if path.startswith(_DRAFT_PREFIX)
    ]
    return {
        **existing,
        "parts": [
            part for path, part in existing_parts.items()
            if not path.startswith(_DRAFT_PREFIX)
        ] + draft,
    }


def _require_tables(client: FabricClient, workspace_id: str, lakehouse_id: str) -> None:
    path = f"/workspaces/{workspace_id}/lakehouses/{lakehouse_id}/tables"
    names: set[str] = set()
    for item in client.iter_items(path, require_same_collection=True):
        name = item.get("name") or item.get("displayName")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Lakehouse table listing contains an invalid name")
        names.add(name)
    missing = sorted(set(_TABLES) - names)
    if missing:
        raise ValueError("Required Lakehouse tables are not registered: " + ", ".join(missing))


def _run(args: argparse.Namespace) -> int:
    if not args.fabric_config.strip():
        raise ValueError("set --fabric-config or AIOPS_FABRIC_CONFIG to the deployment config")
    path = Path(args.fabric_config)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("fabric"), dict):
        raise TypeError("Fabric config must contain a fabric mapping")
    fabric = raw["fabric"]
    agent = fabric.get("gold_grounding_agent")
    if not isinstance(agent, dict):
        raise TypeError("fabric.gold_grounding_agent must be a mapping")
    auth_value = fabric.get("auth")
    if auth_value is not None and not isinstance(auth_value, dict):
        raise ValueError("fabric.auth must be a mapping")
    capacity = fabric.get("capacity")
    if capacity is not None and not isinstance(capacity, dict):
        raise ValueError("fabric.capacity must be a mapping")
    workspace_id = canonical_fabric_id(fabric.get("workspace_id"), "fabric.workspace_id")
    lakehouse_id = canonical_fabric_id(fabric.get("lakehouse_id"), "fabric.lakehouse_id")
    agent_id = canonical_fabric_id(agent.get("item_id"), "fabric.gold_grounding_agent.item_id")
    name = agent.get("display_name", _AGENT_NAME)
    if not isinstance(name, str) or name != _AGENT_NAME:
        raise ValueError(f"fabric.gold_grounding_agent.display_name must be {_AGENT_NAME!r}")
    subscription = (capacity or {}).get("subscription_id")
    if subscription is not None and subscription != "":
        subscription = canonical_fabric_id(subscription, "fabric.capacity.subscription_id")
    auth = FabricAuthConfig.from_mapping(auth_value or {})
    validate_setup_fabric_auth(auth, validate_managed_identity=True)
    validate_setup_fabric_targets(
        workspace_id,
        lakehouse_id=lakehouse_id,
        gold_grounding_agent_id=agent_id,
        subscription_id=subscription or None,
    )

    client = FabricClient(build_credential(auth))
    try:
        lakehouse = LakehouseManager(client, workspace_id).resolve(lakehouse_id=lakehouse_id)
        if not isinstance(lakehouse, dict):
            raise TypeError("Lakehouse metadata must be an object")
        try:
            resolved_id = canonical_fabric_id(lakehouse.get("id"), "Lakehouse ID")
            resolved_workspace = canonical_fabric_id(
                lakehouse.get("workspaceId"), "Lakehouse workspace ID"
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("Lakehouse metadata has invalid IDs") from exc
        lakehouse_name = lakehouse.get("displayName")
        if (
            resolved_id != lakehouse_id
            or resolved_workspace != workspace_id
            or lakehouse.get("type") != "Lakehouse"
            or not isinstance(lakehouse_name, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,122}", lakehouse_name)
        ):
            raise ValueError("Lakehouse metadata does not match the deployment")

        manager = DataAgentManager(client, workspace_id)
        item = manager.resolve(item_id=agent_id)
        if item is None or item.get("displayName") != name:
            raise ValueError("Gold Data Agent identity does not match the deployment")
        definition = manager.get_definition(agent_id)
        stage_args = {
            "workspace_id": workspace_id,
            "lakehouse_id": lakehouse_id,
            "lakehouse_name": lakehouse_name,
        }
        if args.replace_draft or args.publish:
            _require_tables(client, workspace_id, lakehouse_id)
        if args.replace_draft:
            protected = _non_draft_parts(definition)
            replacement = _replace_draft(definition, **stage_args)
            if manager.get_definition(agent_id) != definition:
                raise ValueError("Gold Data Agent changed during review; inspect it again")
            manager.update_definition(agent_id, replacement)
            definition = manager.get_definition(agent_id)
            if _non_draft_parts(definition) != protected:
                raise ValueError(
                    "Gold Data Agent non-draft parts changed after update; inspect before publishing"
                )
            _verify_stage(definition, stage="draft", **stage_args)
            print("Gold Data Agent draft updated; existing non-draft parts verified.")
        if args.publish:
            _verify_stage(definition, stage="draft", **stage_args)
            if manager.get_definition(agent_id) != definition:
                raise ValueError("Gold Data Agent changed before publishing; inspect it again")
            manager.publish(agent_id)
            definition = manager.get_definition(agent_id)
            _verify_stage(definition, stage="published", **stage_args)
            print("Gold Data Agent published and its definition verified; query acceptance remains separate.")
        elif not args.replace_draft:
            _verify_stage(definition, stage="draft", **stage_args)
            _verify_stage(definition, stage="published", **stage_args)
            print("Gold Data Agent draft and published definitions match the template.")
        return 0
    finally:
        client.http.close()


def main(argv: list[str] | None = None) -> int:
    """Verify the configured agent, or explicitly replace its draft and publish."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fabric-config", default=os.environ.get("AIOPS_FABRIC_CONFIG", ""))
    parser.add_argument(
        "--replace-draft",
        action="store_true",
        help="Replace the existing draft after review, preserving the other definition parts.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish only a draft that matches the repository template.",
    )
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (OSError, yaml.YAMLError, TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            try:
                payload = exc.response.json()
            except ValueError:
                raise exc from None
            if isinstance(payload, dict) and payload.get("errorCode") == "CapacityNotActive":
                print(
                    "error: Fabric returned CapacityNotActive; verify the capacity and "
                    "reconcile any submitted mutation before retrying",
                    file=sys.stderr,
                )
                return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main())
