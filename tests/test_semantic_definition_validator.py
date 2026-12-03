from __future__ import annotations

import base64
import copy
import json

import pytest

from fabric.semantic_definition_validator import validate_semantic_model_definition
from fabric.semantic_model_manager import build_semantic_model_definition


def complete_definition(tables=("gold_patch_risk",)):
    definition = build_semantic_model_definition("model", list(tables))
    part = next(part for part in definition["parts"] if part["path"] == "model.bim")
    model = json.loads(base64.b64decode(part["payload"]))["model"]
    model["expressions"] = [
        {
            "name": "OneLake",
            "expression": 'AzureStorage.DataLake("https://example.test")',
        }
    ]
    for table in model["tables"]:
        table["columns"] = [{"name": "id", "dataType": "string", "sourceColumn": "id"}]
        table["partitions"][0]["source"]["expressionSource"] = "OneLake"
    set_model(definition, model)
    return definition


def set_model(definition, model):
    part = next(part for part in definition["parts"] if part["path"] == "model.bim")
    part["payload"] = base64.b64encode(json.dumps({"model": model}).encode()).decode()


def model_of(definition):
    part = next(part for part in definition["parts"] if part["path"] == "model.bim")
    return json.loads(base64.b64decode(part["payload"]))["model"]


def test_supported_structure_is_valid_without_mutating_input():
    definition = complete_definition()
    before = copy.deepcopy(definition)
    assert validate_semantic_model_definition(definition)["valid"]
    assert definition == before


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda m: m.update(tables=[]), "invalid_collection"),
        (lambda m: m["tables"].append(copy.deepcopy(m["tables"][0])), "duplicate_name"),
        (lambda m: m["tables"][0].update(columns=[]), "invalid_collection"),
        (
            lambda m: m["tables"][0]["columns"][0].pop("sourceColumn"),
            "missing_source_column",
        ),
        (
            lambda m: m["tables"][0]["columns"][0].update(dataType=[]),
            "unsupported_column_type",
        ),
        (lambda m: m.update(expressions=[]), "missing_direct_lake_binding"),
        (lambda m: m["expressions"][0].update(expression=""), "empty_expression"),
        (
            lambda m: m.update(roles=[{"name": "hierarchy"}]),
            "unsupported_model_metadata",
        ),
        (
            lambda m: m.update(measures=[{"name": "count"}]),
            "unsupported_model_metadata",
        ),
        (lambda m: m.update(hierarchies=[{}]), "unsupported_model_metadata"),
        (lambda m: m["tables"][0].update(measures=[{}]), "unsupported_table_metadata"),
        (
            lambda m: m["tables"][0].update(hierarchies=[{}]),
            "unsupported_table_metadata",
        ),
        (
            lambda m: m.update(
                relationships=[{"name": "bad", "from": "gold_patch_risk"}]
            ),
            "invalid_relationship_reference",
        ),
    ],
)
def test_invalid_structure_has_stable_sanitized_issues(change, code):
    definition = complete_definition()
    model = model_of(definition)
    change(model)
    set_model(definition, model)
    report = validate_semantic_model_definition(definition)
    assert not report["valid"]
    assert code in {issue["code"] for issue in report["issues"]}
    assert "https://" not in json.dumps(report)


@pytest.mark.parametrize("payload", ["!", "e30=", "W10=", "////"])
def test_bad_payload_and_missing_model_are_blocked(payload):
    definition = complete_definition()
    definition["parts"][0]["payload"] = payload
    assert not validate_semantic_model_definition(definition)["valid"]


def test_duplicate_and_missing_parts_are_blocked():
    definition = complete_definition()
    definition["parts"][-1] = definition["parts"][0]
    codes = {
        issue["code"]
        for issue in validate_semantic_model_definition(definition)["issues"]
    }
    assert {"duplicate_part", "missing_required_parts"} <= codes


def test_actual_scaffold_fails_binding_and_columns():
    report = validate_semantic_model_definition(
        build_semantic_model_definition("model", ["gold_patch_risk"])
    )
    assert not report["valid"]
    assert {"missing_direct_lake_binding", "invalid_collection"} <= {
        issue["code"] for issue in report["issues"]
    }


def test_requested_unsupported_metadata_is_not_silently_ignored():
    report = validate_semantic_model_definition(
        complete_definition(), semantic_metadata={"hierarchies": [{"name": "H"}]}
    )
    assert not report["valid"]
    assert report["issues"][0]["code"] == "unsupported_requested_metadata"


def test_relationships_resolve_columns():
    definition = complete_definition(("gold_one", "gold_two"))
    model = model_of(definition)
    model["relationships"] = [
        {
            "name": "one_two",
            "fromTable": "gold_one",
            "fromColumn": "id",
            "toTable": "gold_two",
            "toColumn": "id",
        }
    ]
    set_model(definition, model)
    assert validate_semantic_model_definition(definition)["valid"]
    model["relationships"][0]["toColumn"] = "missing"
    set_model(definition, model)
    assert not validate_semantic_model_definition(definition)["valid"]
