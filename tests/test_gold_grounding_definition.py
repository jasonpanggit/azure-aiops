from __future__ import annotations

import base64
import json

import pytest

from fabric.data_agent_manager import (
    build_data_agent_definition,
    hydrate_data_agent_table_selection,
)
from fabric.gold_grounding_definition import (
    EXPOSURE_AI_SENTENCES,
    EXPOSURE_FEW_SHOTS,
    EXPOSURE_GUIDANCE,
    EXPOSURE_TABLE_COLUMNS,
    GOLD_GROUNDING_FEW_SHOTS,
    GOLD_GROUNDING_INSTRUCTIONS,
    GOLD_GROUNDING_TABLES,
    PATH_FEW_SHOTS,
    PATH_GUIDANCE,
    RELATIONSHIP_GUIDANCE_FEW_SHOTS,
    RELATIONSHIP_GUIDANCE_INSTRUCTIONS,
    add_exposure_tables,
    add_path_tracing,
    add_relationship_guidance,
    build_gold_grounding_definition,
    restore_definition,
)


def _decoded_parts(definition: dict) -> dict[str, dict]:
    return {
        part["path"]: json.loads(base64.b64decode(part["payload"]))
        for part in definition["parts"]
    }


def test_gold_grounding_definition_matches_runtime_contract() -> None:
    definition = build_gold_grounding_definition(
        lakehouse_id="lakehouse-id",
        workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
    )
    parts = _decoded_parts(definition)
    stage = parts["Files/Config/draft/stage_config.json"]
    datasource_path = next(path for path in parts if path.endswith("/datasource.json"))
    fewshots_path = next(path for path in parts if path.endswith("/fewshots.json"))
    datasource = parts[datasource_path]
    fewshots = parts[fewshots_path]

    selected = tuple(
        element["display_name"]
        for element in datasource["elements"]
        if element["is_selected"]
    )
    assert selected == GOLD_GROUNDING_TABLES
    assert "inventory_resource_observations" not in selected
    assert stage["aiInstructions"] == GOLD_GROUNDING_INSTRUCTIONS
    for required_field in (
        "finding_id",
        "resource_ids",
        "citations",
        "scope_ok",
        "degraded",
        "degraded_reason",
        "summary",
    ):
        assert required_field in GOLD_GROUNDING_INSTRUCTIONS
    assert "read-only" in GOLD_GROUNDING_INSTRUCTIONS.casefold()
    assert "inventory" in GOLD_GROUNDING_INSTRUCTIONS.casefold()
    assert "line-delimited json" in GOLD_GROUNDING_INSTRUCTIONS.casefold()
    assert fewshots["fewShots"] == list(GOLD_GROUNDING_FEW_SHOTS)


def test_gold_grounding_few_shots_are_bounded_read_only_queries() -> None:
    assert 3 <= len(GOLD_GROUNDING_FEW_SHOTS) <= 5
    for example in GOLD_GROUNDING_FEW_SHOTS:
        assert example["id"]
        assert example["question"]
        query = example["query"].strip().casefold()
        assert query.startswith("select")
        assert " top (" in query
        assert not any(
            keyword in query
            for keyword in ("insert ", "update ", "delete ", "drop ", "alter ")
        )


def _live(draft_instructions: str, published_instructions: str) -> dict:
    """A published two-table agent without any data source guidance."""
    built = build_data_agent_definition(
        lakehouse_id="lakehouse-id",
        lakehouse_workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
        ai_instructions=draft_instructions,
    )
    published = build_data_agent_definition(
        lakehouse_id="lakehouse-id",
        lakehouse_workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
        ai_instructions=published_instructions,
    )
    parts = built["parts"] + [
        {**part, "path": part["path"].replace("/draft/", "/published/")}
        for part in published["parts"]
        if "/draft/" in part["path"]
    ]
    return {"definition": {"parts": parts}}


def test_relationship_guidance_changes_only_source_guidance() -> None:
    live = _live("live instructions", "live instructions")
    before = _decoded_parts(live["definition"])

    after = _decoded_parts(add_relationship_guidance(live))

    source = next(
        path for path in before if "/draft/" in path and path.endswith("/datasource.json")
    )
    fewshots = source.replace("datasource.json", "fewshots.json")
    assert set(after) - set(before) == {fewshots}
    assert [path for path in before if after[path] != before[path]] == [source]
    assert after[source] == {
        **before[source],
        "dataSourceInstructions": RELATIONSHIP_GUIDANCE_INSTRUCTIONS,
    }
    assert after[fewshots]["fewShots"] == list(RELATIONSHIP_GUIDANCE_FEW_SHOTS)


def test_relationship_guidance_refuses_an_unpublished_draft() -> None:
    with pytest.raises(ValueError, match="draft differs"):
        add_relationship_guidance(_live("edited in the portal", "live instructions"))


def test_exposure_tables_extend_only_the_guided_definition() -> None:
    ontology = [
        {"display_name": "ontology_entities", "is_selected": True, "children": []}
    ]
    ai = (
        "Use only ontology_entities and ontology_relationships from the configured "
        "operational_context_graph_v2 Lakehouse. Answer evidence-based questions."
    )
    live = add_relationship_guidance(_live(ai, ai))
    # Publish the guided draft, with Fabric's nested table tree.
    parts = [part for part in live["parts"] if "/published/" not in part["path"]]
    for part in parts:
        if part["path"].endswith("/datasource.json"):
            body = json.loads(base64.b64decode(part["payload"]))
            body["elements"] = [{"display_name": "Tables", "children": ontology}]
            part["payload"] = base64.b64encode(json.dumps(body).encode()).decode()
    parts = [p for p in parts if "/published/" not in p["path"]] + [
        {**p, "path": p["path"].replace("/draft/", "/published/")}
        for p in parts
        if "/draft/" in p["path"]
    ]
    before = _decoded_parts({"parts": parts})

    staged = add_exposure_tables({"parts": parts})
    after = _decoded_parts(staged)

    source = next(
        path for path in before if "/draft/" in path and path.endswith("/datasource.json")
    )
    tables = after[source]["elements"][0]["children"]
    assert [t["display_name"] for t in tables if t["is_selected"]] == [
        "ontology_entities",
        *EXPOSURE_TABLE_COLUMNS,
    ]
    assert EXPOSURE_GUIDANCE in after[source]["dataSourceInstructions"]
    assert "hold no exposure" not in after[source]["dataSourceInstructions"]
    assert after[source.replace("datasource.json", "fewshots.json")]["fewShots"] == [
        *RELATIONSHIP_GUIDANCE_FEW_SHOTS,
        *EXPOSURE_FEW_SHOTS,
    ]
    stage = after["Files/Config/draft/stage_config.json"]["aiInstructions"]
    assert stage == f"{EXPOSURE_AI_SENTENCES} Answer evidence-based questions."
    assert all(after[p] == before[p] for p in before if "/published/" in p)
    # The publishing run accepts its own staged draft.
    assert _decoded_parts(add_exposure_tables(staged)) == after

    # Path tracing builds only on the published exposure change.
    with pytest.raises(ValueError, match="expected state"):
        add_path_tracing({"parts": parts})
    released = [p for p in staged["parts"] if "/published/" not in p["path"]]
    released += [
        {**p, "path": p["path"].replace("/draft/", "/published/")}
        for p in released
        if "/draft/" in p["path"]
    ]
    traced = _decoded_parts(add_path_tracing({"parts": released}))
    fewshots = source.replace("datasource.json", "fewshots.json")
    assert [p for p in after if "/draft/" in p and traced[p] != after[p]] == [
        source,
        fewshots,
    ]
    assert traced[source]["dataSourceInstructions"].endswith(PATH_GUIDANCE)
    assert traced[fewshots]["fewShots"][-1:] == list(PATH_FEW_SHOTS)

    # A published earlier paragraph is replaced, not repeated.
    earlier = [p for p in add_path_tracing({"parts": released})["parts"]]
    for part in earlier:
        if part["path"].endswith("/datasource.json") and "/draft/" in part["path"]:
            body = json.loads(base64.b64decode(part["payload"]))
            body["dataSourceInstructions"] = body["dataSourceInstructions"].replace(
                "never guess a type name", "an earlier wording"
            ) + "\n\nGuidance added later."
            part["payload"] = base64.b64encode(json.dumps(body).encode()).decode()
    earlier = [p for p in earlier if "/published/" not in p["path"]]
    earlier += [
        {**p, "path": p["path"].replace("/draft/", "/published/")}
        for p in earlier
        if "/draft/" in p["path"]
    ]
    replaced = _decoded_parts(add_path_tracing({"parts": earlier}))
    assert replaced[source]["dataSourceInstructions"] == (
        f"{traced[source]['dataSourceInstructions']}\n\nGuidance added later."
    )
    assert replaced[fewshots] == traced[fewshots]


def test_staged_guidance_can_be_published_and_restored() -> None:
    saved = _live("live instructions", "live instructions")
    published = [
        part for part in saved["definition"]["parts"] if "/published/" in part["path"]
    ]
    staged = {"parts": add_relationship_guidance(saved)["parts"]}
    # Fabric returns the example file with its own "$schema" value.
    for part in staged["parts"]:
        if part["path"].endswith("/fewshots.json"):
            body = json.loads(base64.b64decode(part["payload"]))
            body["$schema"] = "https://example.invalid/fewShots/schema.json"
            part["payload"] = base64.b64encode(json.dumps(body).encode()).decode()

    # The publishing run reads the staged draft back and must accept it.
    again = add_relationship_guidance(staged)
    restored = _decoded_parts(restore_definition(staged))

    def without_schema(definition: dict) -> dict:
        return {
            path: {k: v for k, v in body.items() if k != "$schema"}
            for path, body in _decoded_parts(definition).items()
        }

    assert without_schema(again) == without_schema(staged)
    for path, body in _decoded_parts({"parts": published}).items():
        assert restored[path.replace("/published/", "/draft/")] == body
    assert not any(path.endswith("/fewshots.json") for path in restored)


def test_hydrated_definition_selects_only_requested_tables() -> None:
    definition = build_gold_grounding_definition(
        lakehouse_id="lakehouse-id",
        workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
    )
    live_definition = build_gold_grounding_definition(
        lakehouse_id="lakehouse-id",
        workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
    )
    live_parts = _decoded_parts(live_definition)
    datasource_path = next(
        path for path in live_parts if path.endswith("/datasource.json")
    )
    live_parts[datasource_path]["elements"] = [
        {
            "id": "schemas",
            "display_name": "Schemas",
            "type": "schema_grouping",
            "is_selected": False,
            "children": [
                {
                    "id": "dbo",
                    "display_name": "dbo",
                    "type": "lakehouse_tables.schema",
                    "is_selected": False,
                    "children": [
                        {
                            "id": "tables",
                            "display_name": "Tables",
                            "type": "table_grouping",
                            "is_selected": False,
                            "children": [
                                {
                                    "id": f"id-{name}",
                                    "display_name": name,
                                    "type": "lakehouse_tables.table",
                                    "is_selected": False,
                                    "children": [],
                                }
                                for name in (*GOLD_GROUNDING_TABLES, "unrelated_table")
                            ],
                        },
                    ],
                },
            ],
        },
    ]
    live_parts[datasource_path]["metadata"] = {"schemaVersion": "live-v1"}
    live_encoded = {
        "definition": {
            "parts": [
                {
                    "path": path,
                    "payload": base64.b64encode(json.dumps(payload).encode()).decode(),
                    "payloadType": "InlineBase64",
                }
                for path, payload in live_parts.items()
            ]
            + [
                {
                    "path": "Files/Config/publish_info.json",
                    "payload": base64.b64encode(
                        json.dumps(
                            {"description": "current published version"}
                        ).encode()
                    ).decode(),
                    "payloadType": "InlineBase64",
                },
                {
                    "path": "Files/Config/published/stage_config.json",
                    "payload": base64.b64encode(
                        json.dumps(
                            {"aiInstructions": "current published instructions"}
                        ).encode()
                    ).decode(),
                    "payloadType": "InlineBase64",
                },
                {
                    "path": ".platform",
                    "payload": base64.b64encode(
                        json.dumps({"metadata": {"type": "DataAgent"}}).encode()
                    ).decode(),
                    "payloadType": "InlineBase64",
                },
            ],
        },
    }

    hydrated = hydrate_data_agent_table_selection(
        definition,
        live_encoded,
        GOLD_GROUNDING_TABLES,
    )
    hydrated_parts = _decoded_parts(hydrated)
    datasource = hydrated_parts[datasource_path]

    table_nodes = datasource["elements"][0]["children"][0]["children"][0]["children"]
    selected = {node["display_name"] for node in table_nodes if node["is_selected"]}
    assert selected == set(GOLD_GROUNDING_TABLES)
    assert datasource["metadata"] == {"schemaVersion": "live-v1"}
    assert "Files/Config/publish_info.json" in hydrated_parts
    assert "Files/Config/published/stage_config.json" in hydrated_parts
    assert ".platform" in hydrated_parts
    assert (
        next(node for node in table_nodes if node["display_name"] == "unrelated_table")[
            "is_selected"
        ]
        is False
    )


def test_hydration_rejects_a_different_live_datasource_identity() -> None:
    definition = build_gold_grounding_definition(
        lakehouse_id="lakehouse-id",
        workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
    )
    live_definition = build_gold_grounding_definition(
        lakehouse_id="different-lakehouse-id",
        workspace_id="workspace-id",
        lakehouse_display_name="other_lakehouse",
    )
    live_encoded = {
        "definition": {
            "parts": [
                {
                    "path": part["path"],
                    "payload": part["payload"],
                    "payloadType": "InlineBase64",
                }
                for part in live_definition["parts"]
            ],
        },
    }

    with pytest.raises(ValueError, match="datasource artifactId does not match"):
        hydrate_data_agent_table_selection(
            definition,
            live_encoded,
            GOLD_GROUNDING_TABLES,
        )


def test_hydration_adopts_fabric_canonical_datasource_path() -> None:
    definition = build_gold_grounding_definition(
        lakehouse_id="lakehouse-id",
        workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
    )
    live_definition = build_gold_grounding_definition(
        lakehouse_id="lakehouse-id",
        workspace_id="workspace-id",
        lakehouse_display_name="operational_context_graph_v2",
    )
    for part in live_definition["parts"]:
        part["path"] = part["path"].replace(
            "/lakehouse_tables-operational_context_graph_v2/",
            "/lakehouse-tables-operational_context_graph_v2/",
        )
    live_encoded = {"definition": live_definition}

    hydrated = hydrate_data_agent_table_selection(
        definition,
        live_encoded,
        GOLD_GROUNDING_TABLES,
    )
    draft_paths = {
        part["path"]
        for part in hydrated["parts"]
        if "/Files/Config/draft/" in f"/{part['path']}"
    }

    assert (
        "Files/Config/draft/lakehouse-tables-operational_context_graph_v2/"
        "datasource.json"
    ) in draft_paths
    assert (
        "Files/Config/draft/lakehouse-tables-operational_context_graph_v2/fewshots.json"
    ) in draft_paths
