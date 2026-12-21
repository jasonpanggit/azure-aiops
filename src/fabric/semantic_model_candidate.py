"""Opt-in offline assembly of a locally checkable semantic model candidate."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .semantic_definition_validator import validate_semantic_model_definition
from .semantic_model_manager import build_semantic_model_definition

if TYPE_CHECKING:
    from ontology_discovery.generation_resolver import (
        CompatibilityAlias,
        GenerationSelection,
    )


def build_semantic_model_candidate(
    display_name: str,
    gold_tables: list[str],
    *,
    source_name: str,
    source_expression: str,
    semantic_metadata: Mapping[str, Any],
    generation: GenerationSelection | None = None,
    table_aliases: Mapping[str, CompatibilityAlias] | None = None,
) -> dict[str, Any]:
    """Build a locally validated candidate from caller-supplied columns and source.

    Validation is structural only: it does not establish source authority,
    generation provenance, access, Fabric acceptance, or queryability. This
    function never deploys the resulting definition.
    """
    if not isinstance(source_name, str) or not source_name.strip():
        raise ValueError("source_name must be a non-empty string")
    if not isinstance(source_expression, str) or not source_expression.strip():
        raise ValueError("source_expression must be a non-empty string")
    if not isinstance(semantic_metadata, Mapping):
        raise TypeError("semantic_metadata must be a mapping")

    definition = build_semantic_model_definition(
        display_name,
        gold_tables,
        generation=generation,
        table_aliases=table_aliases,
        semantic_metadata=semantic_metadata,
    )
    part = next(part for part in definition["parts"] if part["path"] == "model.bim")
    model_bim = json.loads(base64.b64decode(part["payload"]))
    model = model_bim["model"]
    model["expressions"] = [{"name": source_name, "expression": source_expression}]
    for table in model["tables"]:
        for partition in table["partitions"]:
            partition["source"]["expressionSource"] = source_name
    payload = json.dumps(model_bim, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    part["payload"] = base64.b64encode(payload.encode("utf-8")).decode("ascii")

    report = validate_semantic_model_definition(definition, semantic_metadata=semantic_metadata)
    if not report["valid"]:
        codes = sorted({issue["code"] for issue in report["issues"]})
        raise ValueError(f"candidate failed local structural validation: {', '.join(codes)}")
    return definition
