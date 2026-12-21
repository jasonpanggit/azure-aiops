from __future__ import annotations

import base64
import copy
import json

import pytest

from fabric.semantic_definition_validator import validate_semantic_model_definition
from fabric.semantic_model_candidate import build_semantic_model_candidate
from fabric.semantic_model_manager import build_semantic_model_definition
from ontology_discovery.generation_resolver import (
    CompatibilityAlias,
    GenerationSelection,
)


def _candidate(metadata):
    return build_semantic_model_candidate(
        "model",
        ["gold_one", "gold_two"],
        source_name="Source",
        source_expression='AzureStorage.DataLake("https://example.test")',
        semantic_metadata=metadata,
    )


def _metadata():
    return {
        "columns": {
            "gold_one": [{"name": "id", "dataType": "string", "sourceColumn": "id"}],
            "gold_two": [{"name": "id", "dataType": "string", "sourceColumn": "id"}],
        },
        "descriptions": {"gold_one": "First table"},
        "relationships": [
            {
                "name": "one_two",
                "fromTable": "gold_one",
                "fromColumn": "id",
                "toTable": "gold_two",
                "toColumn": "id",
            }
        ],
    }


def test_candidate_binds_supplied_source_and_columns_without_mutating_metadata():
    metadata = _metadata()
    before = copy.deepcopy(metadata)
    definition = _candidate(metadata)
    model_part = next(part for part in definition["parts"] if part["path"] == "model.bim")
    model = json.loads(base64.b64decode(model_part["payload"]))["model"]
    assert metadata == before
    assert model["expressions"][0]["expression"] == 'AzureStorage.DataLake("https://example.test")'
    assert all(
        table["partitions"][0]["source"]["expressionSource"] == "Source"
        for table in model["tables"]
    )
    assert model["tables"][0]["description"] == "First table"
    assert model["relationships"] == metadata["relationships"]
    assert validate_semantic_model_definition(definition)["valid"]
    assert _candidate(metadata) == definition


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda m: m["columns"].pop("gold_two"), "invalid_collection"),
        (lambda m: m["columns"]["gold_one"][0].update(dataType="list"), "unsupported_column_type"),
        (lambda m: m["relationships"][0].update(toColumn="missing"), "invalid_relationship_reference"),
        (lambda m: m.update(hierarchies=[{"name": "H"}]), "unsupported_requested_metadata"),
    ],
)
def test_candidate_rejects_unsupported_or_incomplete_contract(change, code):
    metadata = _metadata()
    change(metadata)
    with pytest.raises(ValueError, match=code):
        _candidate(metadata)


@pytest.mark.parametrize(("name", "expression"), [("", "expression"), ("Source", "  ")])
def test_candidate_requires_explicit_source(name, expression):
    with pytest.raises(ValueError):
        build_semantic_model_candidate(
            "model", ["gold_one"], source_name=name, source_expression=expression, semantic_metadata={}
        )


def test_default_builder_remains_an_unbound_scaffold():
    definition = build_semantic_model_definition("model", ["gold_one"])
    codes = {issue["code"] for issue in validate_semantic_model_definition(definition)["issues"]}
    assert {"invalid_collection", "missing_direct_lake_binding"} <= codes


def test_candidate_preserves_generation_and_alias_checks():
    generation = GenerationSelection(
        active_generation="generations/g1",
        active_generation_uri="generations/g1",
        prior_generation=None,
        pointer_etag="etag",
        source_generation="source",
    )
    alias = CompatibilityAlias(
        logical_name="gold_one", physical_path="generations/g1/gold_one", generation_id="g1"
    )
    kwargs = {
        "source_name": "Source",
        "source_expression": '"provided source"',
        "semantic_metadata": {"columns": _metadata()["columns"]},
        "generation": generation,
        "table_aliases": {"gold_one": alias},
    }
    definition = build_semantic_model_candidate("model", ["gold_one", "gold_two"], **kwargs)
    model_part = next(part for part in definition["parts"] if part["path"] == "model.bim")
    model = json.loads(base64.b64decode(model_part["payload"]))["model"]
    assert model["annotations"] == [
        {"name": "aiops.ontologyGeneration", "value": f"{generation.compatibility_alias_version}:g1"}
    ]
    kwargs["table_aliases"] = {
        "gold_one": CompatibilityAlias("gold_one", "generations/old/gold_one", "old")
    }
    with pytest.raises(ValueError, match="not bound"):
        build_semantic_model_candidate("model", ["gold_one", "gold_two"], **kwargs)
