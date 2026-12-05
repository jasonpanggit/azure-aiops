"""Publish an isolated MCP candidate without activating it or rewriting versions."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping
from urllib.parse import quote, urlsplit

from scripts.configure_foundry_curator_endpoint import _request

TOOLS = [
    "list_changed_entities", "get_entity_evidence",
    "get_ontology_vocabulary", "search_relationship_history",
]


def publish_candidate(
    endpoint: str,
    name: str,
    source_version: str,
    definition_sha256: str,
    connection: str,
    *,
    request: Callable = _request,
) -> dict:
    """Clone the exact reviewed definition, changing only its MCP connection."""
    if (
        urlsplit(endpoint).scheme != "https"
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", source_version)
        or source_version.casefold() == "latest"
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,127}", connection)
    ):
        raise ValueError("curator_candidate_inputs_invalid")
    root = f"{endpoint.rstrip('/')}/agents/{quote(name, safe='')}"
    source_url = root + f"/versions/{quote(source_version, safe='')}?api-version=v1"
    source = request("GET", source_url)
    definition = source.get("definition")
    if (
        source.get("name") != name or source.get("version") != source_version
        or source.get("id") != f"{name}:{source_version}"
        or source.get("status") != "active"
        or not isinstance(definition, Mapping)
        or hashlib.sha256(json.dumps(
            definition, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest() != definition_sha256
    ):
        raise ValueError("curator_candidate_source_drift")
    tools = definition.get("tools")
    if (
        definition.get("model") != "gpt-5.4-mini"
        or definition.get("kind") != "prompt"
        or not isinstance(tools, list) or len(tools) != 1
        or tools[0].get("type") != "mcp"
        or tools[0].get("allowed_tools") != {"tool_names": TOOLS}
        or tools[0].get("require_approval") != "never"
    ):
        raise ValueError("curator_candidate_contract_invalid")
    expected = copy.deepcopy(definition)
    expected["tools"][0]["project_connection_id"] = connection
    parent = request("GET", root + "?api-version=v1")
    collection = request("GET", root + "/versions?api-version=v1")
    if collection.get("nextLink") or collection.get("has_more"):
        raise ValueError("curator_candidate_version_listing_incomplete")
    rows = collection.get("data", collection.get("value"))
    if not isinstance(rows, list):
        raise TypeError("curator_candidate_version_listing_invalid")
    matches = [
        row for row in rows
        if row.get("definition") == expected and row.get("status") == "active"
    ]
    if len(matches) > 1:
        raise ValueError("curator_candidate_version_ambiguous")
    candidate = matches[0] if matches else request(
        "POST", root + "/versions?api-version=v1", {"definition": expected}
    )
    version = candidate.get("version")
    if (
        not isinstance(version, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", version)
        or version.casefold() == "latest"
        or candidate.get("id") != f"{name}:{version}"
    ):
        raise ValueError("curator_candidate_provider_pin_invalid")
    selected = request("GET", root + f"/versions/{quote(version, safe='')}?api-version=v1")
    after = request("GET", root + "?api-version=v1")
    if (
        selected.get("definition") != expected or selected.get("name") != name
        or selected.get("version") != version or selected.get("status") != "active"
        or request("GET", source_url) != source
        or after.get("agent_endpoint") != parent.get("agent_endpoint")
    ):
        raise ValueError("curator_candidate_post_write_drift")
    return {
        "status": "PASS", "provider_version": version,
        "only_connection_changed": True, "endpoint_not_activated": True,
    }


if __name__ == "__main__":
    print(json.dumps(publish_candidate(
        os.environ["FOUNDRY_PROJECT_ENDPOINT"],
        os.environ["FOUNDRY_ONTOLOGY_AGENT_NAME"],
        os.environ["FOUNDRY_CURATOR_SOURCE_VERSION"],
        os.environ["FOUNDRY_CURATOR_DEFINITION_SHA"],
        os.environ["FOUNDRY_CURATOR_MCP_CONNECTION"],
    )))
