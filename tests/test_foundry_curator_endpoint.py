import copy

import pytest

from scripts.configure_foundry_curator_endpoint import configure_endpoint


@pytest.mark.parametrize("already_pinned", [False, True])
@pytest.mark.parametrize("drift", ["", "tools", "authorization", "version"])
def test_endpoint_pin_preserves_every_other_setting(already_pinned, drift):
    endpoint = {
        "protocols": ["responses"],
        "authorization_schemes": [{"type": "Entra"}],
        "protocol_configuration": {"responses": {}},
        "version_selector": {"version_selection_rules": [{
            "type": "FixedRatio", "agent_version": "7" if already_pinned else "@latest",
            "traffic_percentage": 100,
        }]},
    }
    parent = {
        "name": "curator", "state": "enabled", "agent_endpoint": endpoint,
        "versions": {"latest": {"id": "curator:8"}},
    }
    selected = {"name": "curator", "version": "7", "id": "curator:7", "status": "active"}
    calls = []

    def request(method, url, body=None):
        calls.append((method, url, body))
        if "/versions/" in url:
            return selected
        if method == "PATCH":
            parent["agent_endpoint"] = copy.deepcopy(body["agent_endpoint"])
            return copy.deepcopy(parent)
        if len(calls) >= 3:
            if drift == "authorization":
                parent["agent_endpoint"]["authorization_schemes"] = []
            elif drift == "tools":
                parent["versions"]["latest"]["id"] = "curator:unreviewed"
            elif drift == "version":
                selected["version"] = "8"
                parent["agent_endpoint"]["version_selector"] = {}
        return copy.deepcopy(parent)

    if drift:
        with pytest.raises(ValueError, match="post_write_drift"):
            configure_endpoint("https://foundry.invalid/project", "curator", "7", request=request)
    else:
        result = configure_endpoint("https://foundry.invalid/project", "curator", "7", request=request)
        assert result["status"] == "PASS"
    patches = [c for c in calls if c[0] == "PATCH"]
    assert len(patches) == (0 if already_pinned else 1)
    if patches:
        assert patches[0][2]["agent_endpoint"]["authorization_schemes"] == [{"type": "Entra"}]


@pytest.mark.parametrize("version", ["", "latest", "LATEST", "../7"])
def test_endpoint_rejects_missing_or_mutable_pins_before_network(version):
    def request(*_args):
        raise AssertionError("Invalid pin reached network")
    with pytest.raises(ValueError, match="pin_invalid"):
        configure_endpoint("https://foundry.invalid/project", "curator", version, request=request)
