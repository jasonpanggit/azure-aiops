"""Pin only a reviewed curator endpoint selector, preserving all other settings."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from urllib.parse import quote, urlsplit


def _request(method: str, url: str, body: Mapping | None = None) -> dict:
    arguments = [
        "az", "rest", "--method", method, "--resource", "https://ai.azure.com",
        "--url", url, "-o", "json",
    ]
    if body is not None:
        arguments.extend([
            "--headers", (
                "Content-Type=application/merge-patch+json"
                if method == "PATCH" else "Content-Type=application/json"
            ),
            "--body", json.dumps(body),
        ])
    result = subprocess.run(arguments, capture_output=True, check=True, text=True)
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise TypeError("curator_endpoint_response_invalid")
    return value


def configure_endpoint(
    endpoint: str,
    name: str,
    version: str,
    *,
    request: Callable = _request,
) -> dict:
    """Validate a reviewed provider version and change only endpoint selection."""
    if (
        urlsplit(endpoint).scheme != "https"
        or not name
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", version)
        or version.casefold() == "latest"
    ):
        raise ValueError("curator_endpoint_pin_invalid")
    root = f"{endpoint.rstrip('/')}/agents/{quote(name, safe='')}"
    before = request("GET", root + "?api-version=v1")
    selected_url = root + f"/versions/{quote(version, safe='')}?api-version=v1"
    selected = copy.deepcopy(request(
        "GET", selected_url
    ))
    if (
        before.get("name") != name or before.get("state") != "enabled"
        or selected.get("name") != name or selected.get("version") != version
        or selected.get("id") != f"{name}:{version}"
        or selected.get("status") != "active"
    ):
        raise ValueError("curator_endpoint_version_unavailable")
    current = before.get("agent_endpoint")
    if not isinstance(current, dict) or not current.get("authorization_schemes"):
        raise ValueError("curator_endpoint_configuration_unavailable")
    expected = copy.deepcopy(current)
    expected["version_selector"] = {
        "version_selection_rules": [
            {"type": "FixedRatio", "agent_version": version, "traffic_percentage": 100}
        ]
    }
    if current != expected:
        request("PATCH", root + "?api-version=v1", {"agent_endpoint": expected})
    after = request("GET", root + "?api-version=v1")
    if (
        after.get("agent_endpoint") != expected
        or request("GET", selected_url) != selected
        or after.get("versions") != before.get("versions")
        or after.get("name") != name or after.get("state") != "enabled"
    ):
        raise ValueError("curator_endpoint_post_write_drift")
    return {"status": "PASS", "provider_version": version, "only_selector_changed": True}


if __name__ == "__main__":
    print(json.dumps(configure_endpoint(
        os.environ["FOUNDRY_PROJECT_ENDPOINT"],
        os.environ["FOUNDRY_ONTOLOGY_AGENT_NAME"],
        os.environ["FOUNDRY_ONTOLOGY_AGENT_VERSION"],
    )))
