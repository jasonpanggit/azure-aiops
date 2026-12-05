import copy
import hashlib
import json

import pytest

from scripts.publish_foundry_curator_version import TOOLS, publish_candidate


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("drift", ["", "source", "tools", "endpoint", "created"])
def test_candidate_changes_only_connection_without_activation(existing, drift):
    source = {
        "name": "curator", "version": "1", "id": "curator:1", "status": "active",
        "definition": {
            "kind": "prompt", "model": "gpt-5.4-mini", "instructions": "reviewed",
            "tools": [{
                "type": "mcp", "allowed_tools": {"tool_names": TOOLS},
                "require_approval": "never", "project_connection_id": "shared",
            }],
        },
    }
    if drift == "tools":
        source["definition"]["tools"][0]["allowed_tools"] = {"tool_names": ["write"]}
    digest = hashlib.sha256(json.dumps(source["definition"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    candidate = copy.deepcopy(source)
    candidate.update(version="2", id="curator:2")
    candidate["definition"]["tools"][0]["project_connection_id"] = "isolated"
    parent = {"agent_endpoint": {"version_selector": "fixed1"}}
    calls = []

    def request(method, url, body=None):
        calls.append((method, url, body))
        if "/versions/1?" in url:
            result = copy.deepcopy(source)
            if drift == "source":
                result["definition"]["instructions"] = "unreviewed"
            return result
        if "/versions/2?" in url:
            result = copy.deepcopy(candidate)
            if drift == "created":
                result["definition"]["model"] = "different"
            return result
        if "/versions?" in url:
            if method == "POST":
                assert body == {"definition": candidate["definition"]}
                return copy.deepcopy(candidate)
            return {"data": [copy.deepcopy(candidate)] if existing else []}
        result = copy.deepcopy(parent)
        if drift == "endpoint" and len(calls) > 3:
            result["agent_endpoint"] = {"version_selector": "latest"}
        return result

    if drift:
        with pytest.raises(ValueError):
            publish_candidate("https://foundry.invalid/project", "curator", "1", digest, "isolated", request=request)
    else:
        result = publish_candidate("https://foundry.invalid/project", "curator", "1", digest, "isolated", request=request)
        assert result["provider_version"] == "2"
        assert result["endpoint_not_activated"]
        assert sum(c[0] == "POST" for c in calls) == (0 if existing else 1)
    assert not any(c[0] in {"PATCH", "DELETE", "PUT"} for c in calls)


def test_isolated_grant_scope_roundtrips_repository_authorizer():
    from api.rbac import Grant
    grant = Grant.from_mapping({
        "role": "reader", "scope": {"subscription": ["reviewed-subscription"]},
        "mcp_specialist_id": "ontology_curator",
    })
    assert grant.to_dict()["scope"] == {"subscription": ["reviewed-subscription"]}
    from pathlib import Path
    terraform = (Path(__file__).parents[1] / "infra/terraform/foundry.tf").read_text()
    assert "scope             = { subscription = [var.subscription_id] }" in terraform
    assert 'authType      = "AgenticIdentityToken"' in terraform
    assert "endpoint_not_activated" not in terraform
    # Grants live in the API's own AIOPS_API_GATEWAY_GRANTS, not a PATCH against
    # the running app; the old PATCH actions are forgotten without destruction.
    assert 'resource "azapi_resource_action"' not in terraform
    assert "from = azapi_resource_action.ontology_curator_api_grant" in terraform


def test_live_patch_actions_are_retired_without_destroying_anything():
    from pathlib import Path

    terraform = (Path(__file__).parents[1] / "infra/terraform/foundry.tf").read_text()
    for name in (
        "ontology_curator_api_grant",
        "ontology_curator_api_registry",
        "ontology_maintenance_api_grant",
    ):
        block = terraform.split(f"from = azapi_resource_action.{name}", 1)[1].split("\n}\n", 1)[0]
        assert "destroy = false" in block
    apps = (Path(__file__).parents[1] / "infra/terraform/container_apps.tf").read_text()
    assert "jsondecode(local.ontology_effective_entra_grants_json)" in apps
