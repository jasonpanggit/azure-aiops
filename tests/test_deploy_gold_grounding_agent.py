from __future__ import annotations

import base64
import copy
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
import yaml

from fabric.fabric_client import FabricClient

_WORKSPACE = "11111111-1111-4111-8111-111111111111"
_LAKEHOUSE = "22222222-2222-4222-8222-222222222222"
_AGENT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_OTHER = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _part(path, value):
    return {
        "path": path,
        "payloadType": "InlineBase64",
        "payload": base64.b64encode(json.dumps(value).encode()).decode(),
    }


def _datasource_value(definition, stage="draft"):
    part = next(
        part
        for part in definition["parts"]
        if part["path"].startswith(f"Files/Config/{stage}/")
        and part["path"].endswith("/datasource.json")
    )
    return json.loads(base64.b64decode(part["payload"]))


def _find_node(nodes, node_type, name):
    for node in nodes:
        if node.get("type") == node_type and node.get("display_name") == name:
            return node
        found = _find_node(node.get("children", []), node_type, name)
        if found is not None:
            return found
    return None


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/deploy-gold-grounding-agent.py"
    spec = importlib.util.spec_from_file_location("deploy_gold_grounding_agent", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = tmp_path / "fabric.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "fabric": {
                    "workspace_id": _WORKSPACE,
                    "lakehouse_id": _LAKEHOUSE,
                    "auth": {"mode": "managed_identity"},
                    "gold_grounding_agent": {
                        "item_id": _AGENT,
                        "display_name": "AI Ops Data Agent",
                    },
                }
            }
        )
    )
    definition = module.build_data_agent_definition(
        lakehouse_id=_LAKEHOUSE,
        lakehouse_workspace_id=_WORKSPACE,
        lakehouse_display_name="graph",
        ai_instructions=module._instructions("graph"),
        table_columns=module._table_columns(),
    )
    definition["parts"] += [
        {**part, "path": part["path"].replace("/draft/", "/published/")}
        for part in definition["parts"]
        if "/draft/" in part["path"]
    ]
    definition["parts"] += [
        _part("Files/Config/publish_info.json", {"description": "live"}),
        _part(".platform", {"logicalId": "preserve"}),
    ]
    state = {
        "config": config,
        "definition": definition,
        "original": copy.deepcopy(definition),
        "requests": [],
        "updates": [],
        "publishes": 0,
        "definition_reads": 0,
        "credentials": 0,
        "change_on_second_read": False,
        "change_non_draft_after_update": False,
        "change_non_draft_metadata_after_update": False,
        "change_published_after_publish": False,
        "tables": ["ontology_entities", "ontology_relationships"],
        "item": {
            "id": _AGENT,
            "displayName": "AI Ops Data Agent",
            "type": "DataAgent",
            "workspaceId": _WORKSPACE,
        },
        "lakehouse": {
            "id": _LAKEHOUSE,
            "displayName": "graph",
            "type": "Lakehouse",
            "workspaceId": _WORKSPACE,
        },
    }

    class _Credential:
        def get_token(self, *_scopes):
            return type("Token", (), {"token": "test-token"})()

    def credential(_config):
        state["credentials"] += 1
        return _Credential()

    def handler(request):
        state["requests"].append((request.method, request.url.path))
        path = request.url.path
        if request.method == "GET" and path.endswith(f"/lakehouses/{_LAKEHOUSE}"):
            return httpx.Response(200, request=request, json=state["lakehouse"])
        if request.method == "GET" and path.endswith(f"/items/{_AGENT}"):
            return httpx.Response(200, request=request, json=state["item"])
        if request.method == "GET" and path.endswith(f"/lakehouses/{_LAKEHOUSE}/tables"):
            return httpx.Response(
                200, request=request, json={"data": [{"name": name} for name in state["tables"]]}
            )
        if request.method == "POST" and path.endswith(f"/dataAgents/{_AGENT}/getDefinition"):
            state["definition_reads"] += 1
            definition = copy.deepcopy(state["definition"])
            if state["change_on_second_read"] and state["definition_reads"] == 2:
                definition["parts"].append(_part("Files/Config/concurrent.json", {}))
            return httpx.Response(200, request=request, json={"definition": definition})
        if request.method == "POST" and path.endswith(f"/items/{_AGENT}/updateDefinition"):
            definition = json.loads(request.content)["definition"]
            state["updates"].append(copy.deepcopy(definition))
            state["definition"] = copy.deepcopy(definition)
            if state["change_non_draft_after_update"]:
                state["definition"]["parts"].append(_part("Files/Config/changed.json", {}))
            if state["change_non_draft_metadata_after_update"]:
                state["definition"]["parts"][0]["unreviewedMetadata"] = {"changed": True}
            return httpx.Response(200, request=request, json={})
        if request.method == "POST" and path.endswith(f"/dataAgents/{_AGENT}/staging/publish"):
            state["publishes"] += 1
            parts = state["definition"]["parts"]
            state["definition"]["parts"] = [
                part for part in parts if "/published/" not in part["path"]
            ] + [
                {**part, "path": part["path"].replace("/draft/", "/published/")}
                for part in parts
                if "/draft/" in part["path"]
            ]
            if state["change_published_after_publish"]:
                state["definition"]["parts"].append(
                    _part("Files/Config/published/unreviewed/fewshots.json", {})
                )
            return httpx.Response(200, request=request, json={})
        raise AssertionError(f"Unexpected Fabric request: {request.method} {path}")

    def client(credentials):
        return FabricClient(
            credentials,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=lambda _delay: None,
        )

    for key in (
        "AZURE_TENANT_ID",
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_CLIENT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "AIOPS_FABRIC_CONFIG",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(module, "build_credential", credential)
    monkeypatch.setattr(module, "FabricClient", client)

    def run(*arguments):
        return module.main(["--fabric-config", str(config), *arguments])

    return module, run, state


def test_default_verifies_both_stages_without_writing(deployment, capsys):
    _, run, state = deployment
    assert run() == 0
    assert state["definition"] == state["original"]
    assert state["updates"] == []
    assert state["publishes"] == 0
    assert not any(path.endswith("/tables") for _, path in state["requests"])
    assert "draft and published" in capsys.readouterr().out


def test_definition_selects_canonical_columns_in_nested_schema_tree(deployment):
    module, _, state = deployment
    elements = _datasource_value(state["definition"])["elements"]
    schema_group = elements[0]
    assert schema_group["type"] == "schema_grouping"
    assert schema_group["is_selected"] is False
    tables_group = schema_group["children"][0]["children"][0]
    assert tables_group["type"] == "table_grouping"
    selected_tables = {
        table["display_name"]: tuple(column["display_name"] for column in table["children"])
        for table in tables_group["children"]
        if table["is_selected"]
    }
    assert selected_tables == module._table_columns()
    assert all(
        column["type"] == "lakehouse_tables.column" and column["is_selected"]
        for table in tables_group["children"]
        for column in table["children"]
    )


@pytest.mark.parametrize("selection_change", ["remove_column", "add_column", "extra_table"])
def test_noncanonical_nested_selection_blocks_publication(deployment, selection_change):
    _, run, state = deployment
    source = _datasource_value(state["definition"])
    tables_group = source["elements"][0]["children"][0]["children"][0]
    entity_table = _find_node(
        source["elements"], "lakehouse_tables.table", "ontology_entities"
    )
    if selection_change == "remove_column":
        entity_table["children"].pop()
    elif selection_change == "add_column":
        entity_table["children"].append(
            {
                "is_selected": True,
                "display_name": "unreviewed_column",
                "type": "lakehouse_tables.column",
                "children": [],
            }
        )
    else:
        tables_group["children"].append(
            {
                "is_selected": True,
                "display_name": "unreviewed_table",
                "type": "lakehouse_tables.table",
                "children": [],
            }
        )
    for index, part in enumerate(state["definition"]["parts"]):
        if part["path"].endswith("/datasource.json") and "/draft/" in part["path"]:
            state["definition"]["parts"][index] = _part(part["path"], source)
            break
    assert run("--publish") == 1
    assert state["updates"] == []
    assert state["publishes"] == 0


def test_verified_draft_can_be_published_only_with_opt_in(deployment):
    _, run, state = deployment
    assert run("--publish") == 0
    assert state["updates"] == []
    assert state["publishes"] == 1


def test_replacement_preserves_non_draft_parts_then_verifies_publication(deployment):
    module, run, state = deployment
    state["definition"]["parts"] = [
        _part(part["path"], {"old": True})
        if part["path"].endswith("/stage_config.json") and "/draft/" in part["path"]
        else part
        for part in state["definition"]["parts"]
    ]
    before = module._non_draft_parts(state["definition"])
    assert run("--replace-draft", "--publish") == 0
    assert len(state["updates"]) == 1
    assert module._non_draft_parts(state["updates"][0]) == before
    assert state["publishes"] == 1
    module._verify_stage(
        state["definition"],
        stage="published",
        workspace_id=_WORKSPACE,
        lakehouse_id=_LAKEHOUSE,
        lakehouse_name="graph",
    )


@pytest.mark.parametrize("flag", [[], ["--publish"]])
def test_unreviewed_draft_is_never_replaced_or_published(deployment, capsys, flag):
    _, run, state = deployment
    state["definition"]["parts"].append(
        _part("Files/Config/draft/source/fewshots.json", {"fewShots": []})
    )
    assert run(*flag) == 1
    assert state["updates"] == []
    assert state["publishes"] == 0
    assert "extra parts" in capsys.readouterr().err


def test_missing_source_table_blocks_all_mutations(deployment, capsys):
    _, run, state = deployment
    state["tables"] = ["ontology_entities"]
    assert run("--replace-draft", "--publish") == 1
    assert state["updates"] == []
    assert state["publishes"] == 0
    assert "ontology_relationships" in capsys.readouterr().err


def test_conflicting_agent_binding_fails_before_authentication(deployment, monkeypatch, capsys):
    _, run, state = deployment
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _OTHER)
    assert run("--replace-draft", "--publish") == 1
    assert state["credentials"] == 0
    assert state["requests"] == []
    assert "FABRIC_GOLD_GROUNDING_AGENT_ID" in capsys.readouterr().err


@pytest.mark.parametrize("target", ["workspace", "lakehouse", "agent"])
def test_mismatched_metadata_blocks_mutation(deployment, target):
    _, run, state = deployment
    if target == "workspace":
        state["lakehouse"]["workspaceId"] = _OTHER
    elif target == "lakehouse":
        state["lakehouse"]["id"] = _OTHER
    else:
        state["item"]["displayName"] = "relationship_suggestion_agent"
    assert run("--replace-draft", "--publish") == 1
    assert state["updates"] == []
    assert state["publishes"] == 0


def test_changed_definition_blocks_replacement(deployment, capsys):
    _, run, state = deployment
    state["change_on_second_read"] = True
    assert run("--replace-draft", "--publish") == 1
    assert state["updates"] == []
    assert state["publishes"] == 0
    assert "changed during review" in capsys.readouterr().err


def test_changed_non_draft_parts_block_publication(deployment, capsys):
    _, run, state = deployment
    state["change_non_draft_after_update"] = True
    assert run("--replace-draft", "--publish") == 1
    assert len(state["updates"]) == 1
    assert state["publishes"] == 0
    assert "non-draft parts changed" in capsys.readouterr().err


def test_changed_non_draft_part_metadata_blocks_publication(deployment, capsys):
    _, run, state = deployment
    state["change_non_draft_metadata_after_update"] = True
    assert run("--replace-draft", "--publish") == 1
    assert len(state["updates"]) == 1
    assert state["publishes"] == 0
    assert "non-draft parts changed" in capsys.readouterr().err


def test_service_normalized_definition_is_accepted(deployment):
    _, run, state = deployment
    prefix = "https://developer.microsoft.com/json-schemas/fabric/item/dataAgent/definition"
    for index, part in enumerate(state["definition"]["parts"]):
        path = part["path"]
        if path.endswith("/data_agent.json"):
            value = {"$schema": f"{prefix}/dataAgent/2.1.0/schema.json"}
        elif path.endswith("/stage_config.json"):
            value = json.loads(base64.b64decode(part["payload"]))
            value["$schema"] = f"{prefix}/stageConfiguration/1.0.0/schema.json"
        elif path.endswith("/datasource.json"):
            value = json.loads(base64.b64decode(part["payload"]))
            value["$schema"] = f"{prefix}/dataSource/1.0.0/schema.json"
            value["metadata"] = None
            value["dataSourceInstructions"] = None
            for table_name in ("ontology_entities", "ontology_relationships"):
                value["elements"].insert(
                    0,
                    {
                        "is_selected": False,
                        "display_name": table_name,
                        "type": "lakehouse_tables.table",
                        "id": None,
                        "description": "",
                        "children": [],
                    },
                )

            def normalize(nodes):
                for node in nodes:
                    node.update(id=_AGENT, description=None)
                    if node["type"] == "lakehouse_tables.column":
                        node["data_type"] = "string"
                    normalize(node["children"])

            normalize(value["elements"])
        else:
            continue
        state["definition"]["parts"][index] = _part(path, value)

    assert run() == 0
    assert state["updates"] == []
    assert state["publishes"] == 0


@pytest.mark.parametrize(
    "location,change",
    [
        ("root", {"$schema": "https://untrusted.example/dataAgent/2.1.0/schema.json"}),
        ("root", {"extra": True}),
        ("stage", {"$schema": "2.0.0"}),
        ("stage", {"$schema": []}),
        ("source", {"$schema": "2.0.0"}),
        ("source", {"metadata": {"connection": "unreviewed"}}),
        ("source", {"customQuery": "unreviewed"}),
        ("source", {"userDescription": "unreviewed"}),
        ("element", {"children": [{"is_selected": True}]}),
        ("element", {"id": "unreviewed"}),
        ("element", {"description": []}),
        ("element", {"customQuery": "unreviewed"}),
    ],
)
def test_unreviewed_definition_metadata_blocks_publication(deployment, location, change):
    _, run, state = deployment
    suffix = {
        "root": "/data_agent.json",
        "stage": "/stage_config.json",
        "source": "/datasource.json",
        "element": "/datasource.json",
    }[location]
    for index, part in enumerate(state["definition"]["parts"]):
        path = part["path"]
        if path.endswith(suffix) and (location == "root" or "/draft/" in path):
            value = json.loads(base64.b64decode(part["payload"]))
            if location == "element":
                value["elements"][0].update(change)
            else:
                value.update(change)
            state["definition"]["parts"][index] = _part(path, value)
            break
    else:
        pytest.fail("Test definition is missing the target part")

    assert run("--publish") == 1
    assert state["updates"] == []
    assert state["publishes"] == 0


def test_duplicate_json_properties_block_publication(deployment):
    _, run, state = deployment
    root = next(part for part in state["definition"]["parts"] if part["path"].endswith(
        "/data_agent.json"
    ))
    root["payload"] = base64.b64encode(b'{"$schema":"2.1.0","$schema":"2.1.0"}').decode()
    assert run("--publish") == 1
    assert state["updates"] == []
    assert state["publishes"] == 0


def test_unexpected_published_definition_is_not_reported_as_success(deployment, capsys):
    _, run, state = deployment
    state["change_published_after_publish"] = True
    assert run("--publish") == 1
    assert state["publishes"] == 1
    output = capsys.readouterr()
    assert "published and its definition verified" not in output.out
    assert "extra parts" in output.err


@pytest.mark.parametrize(
    "path",
    ["Files/Config/draft/../published/file.json", "/absolute", "draft\\source", "a//b"],
)
def test_invalid_definition_paths_are_rejected(deployment, path):
    module, _, state = deployment
    state["definition"]["parts"].append(_part(path, {}))
    with pytest.raises(ValueError, match="invalid or duplicate"):
        module._part_map(state["definition"])


def test_structured_instructions_cover_the_gold_finding_contract(deployment):
    module, _, _ = deployment
    instruction = module._instructions("graph")
    for field in (
        "finding_id",
        "resource_ids",
        "citations",
        "scope_ok",
        "degraded",
        "degraded_reason",
        "summary",
        "gold_table",
        "row_key",
        "as_of",
        "confidence",
    ):
        assert field in instruction
    assert "ontology_entities" in instruction
    assert "ontology_relationships" in instruction
    assert "degraded_reason must be the empty string and never null" in instruction
