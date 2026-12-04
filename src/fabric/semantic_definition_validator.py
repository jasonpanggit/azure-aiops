"""Conservative local checks; structural validity is not Fabric acceptance."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from typing import Any

_PARTS = frozenset({"model.bim", "definition.pbism", ".platform"})
_DATA_TYPES = frozenset({"string", "int64", "double", "decimal", "boolean", "dateTime"})


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def inspect_semantic_model_definition(
    definition: object,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return sanitized structural issues and decoded parts without mutation."""
    issues: list[dict[str, str]] = []
    decoded: dict[str, Any] = {}

    def issue(code: str, path: str) -> None:
        issues.append({"code": code, "path": path})

    def objects(value: object, path: str, *, required: bool = False) -> list[dict]:
        if not isinstance(value, list) or (required and not value):
            issue("invalid_collection", path)
            return []
        result = []
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                issue("invalid_object", f"{path}[{index}]")
            else:
                result.append(item)
        return result

    def named(values: list[dict], path: str) -> dict[str, dict]:
        names = {}
        seen = set()
        for index, item in enumerate(values):
            name = item.get("name")
            if not _text(name):
                issue("missing_name", f"{path}[{index}].name")
            elif name.casefold() in seen:
                issue("duplicate_name", f"{path}[{index}].name")
            else:
                seen.add(name.casefold())
                names[name] = item
        return names

    if not isinstance(definition, Mapping):
        issue("invalid_definition", "$")
        parts = []
    else:
        parts = objects(definition.get("parts"), "$.parts", required=True)
    seen_paths = set()
    for index, part in enumerate(parts):
        path = f"$.parts[{index}]"
        name = part.get("path")
        if not isinstance(name, str) or name not in _PARTS:
            issue("unsupported_part", path)
            continue
        if name in seen_paths:
            issue("duplicate_part", path)
            continue
        seen_paths.add(name)
        if part.get("payloadType") != "InlineBase64":
            issue("unsupported_payload_type", path)
            continue
        try:
            payload = part.get("payload")
            if not isinstance(payload, str):
                raise TypeError
            value = json.loads(base64.b64decode(payload, validate=True).decode("utf-8"))
            if not isinstance(value, dict):
                raise TypeError
        except (ValueError, TypeError, UnicodeError, binascii.Error):
            issue("invalid_part_payload", path)
            continue
        decoded[name] = value
    if seen_paths != _PARTS:
        issue("missing_required_parts", "$.parts")
    model = decoded.get("model.bim", {}).get("model")
    if not isinstance(model, dict):
        issue("missing_model", "$.model")
        model = {}
    for feature in ("measures", "hierarchies", "roles"):
        if model.get(feature):
            issue("unsupported_model_metadata", f"$.model.{feature}")
    expressions = named(
        objects(model.get("expressions", []), "$.model.expressions"),
        "$.model.expressions",
    )
    for index, expression in enumerate(expressions.values()):
        content = expression.get("expression")
        if not (
            _text(content)
            or (
                isinstance(content, list) and content and all(_text(v) for v in content)
            )
        ):
            issue("empty_expression", f"$.model.expressions[{index}]")
    tables = objects(model.get("tables"), "$.model.tables", required=True)
    table_names = named(tables, "$.model.tables")
    columns_by_table: dict[str, dict[str, dict]] = {}
    for index, table in enumerate(tables):
        path = f"$.model.tables[{index}]"
        for feature in ("measures", "hierarchies"):
            if table.get(feature):
                issue("unsupported_table_metadata", f"{path}.{feature}")
        columns = objects(table.get("columns"), f"{path}.columns", required=True)
        names = named(columns, f"{path}.columns")
        if _text(table.get("name")):
            columns_by_table[table["name"]] = names
        for column_index, column in enumerate(columns):
            column_path = f"{path}.columns[{column_index}]"
            if (
                not isinstance(column.get("dataType"), str)
                or column["dataType"] not in _DATA_TYPES
            ):
                issue("unsupported_column_type", f"{column_path}.dataType")
            if not _text(column.get("sourceColumn")):
                issue("missing_source_column", f"{column_path}.sourceColumn")
            if column.get("type", "data") != "data" or column.get("expression"):
                issue("unsupported_calculated_column", column_path)
        partitions = objects(
            table.get("partitions"), f"{path}.partitions", required=True
        )
        named(partitions, f"{path}.partitions")
        for partition_index, partition in enumerate(partitions):
            partition_path = f"{path}.partitions[{partition_index}]"
            source = partition.get("source")
            source = source if isinstance(source, dict) else {}
            if (
                partition.get("mode") != "directLake"
                or source.get("type") != "entity"
                or not _text(source.get("entityName"))
            ):
                issue("unsupported_partition", partition_path)
            binding = source.get("expressionSource")
            if not isinstance(binding, str) or binding not in expressions:
                issue("missing_direct_lake_binding", partition_path)
    relationships = objects(model.get("relationships", []), "$.model.relationships")
    named(relationships, "$.model.relationships")
    for index, relationship in enumerate(relationships):
        path = f"$.model.relationships[{index}]"
        for end in ("from", "to"):
            table = relationship.get(f"{end}Table")
            column = relationship.get(f"{end}Column")
            if (
                not isinstance(table, str)
                or table not in table_names
                or not isinstance(column, str)
                or column not in columns_by_table.get(table, {})
            ):
                issue("invalid_relationship_reference", f"{path}.{end}")
    report = {
        "valid": not issues,
        "validation_scope": "supported-local-structure",
        "issues": sorted(issues, key=lambda item: (item["path"], item["code"])),
    }
    return report, decoded


def validate_semantic_model_definition(
    definition: object, *, semantic_metadata: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Validate the supported Direct Lake subset, never querying Fabric.

    Measures, hierarchies and security roles require a fuller model authoring
    path and are deliberately unsupported here, including table-owned forms.
    """
    report, _ = inspect_semantic_model_definition(definition)
    if semantic_metadata is not None:
        issues = report["issues"]
        for feature in ("hierarchies", "measures", "roles"):
            if semantic_metadata.get(feature):
                issues.append(
                    {
                        "code": "unsupported_requested_metadata",
                        "path": f"$.metadata.{feature}",
                    }
                )
        report["issues"] = sorted(issues, key=lambda item: (item["path"], item["code"]))
        report["valid"] = not issues
    return report
