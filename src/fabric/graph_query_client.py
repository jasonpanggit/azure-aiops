"""Read an ontology neighbourhood from a Fabric IQ GraphModel through GQL.

Uses the documented GraphModel Execute Query (beta) REST API, which accepts
user, service-principal and managed-identity tokens and requires a Viewer
workspace role. The API takes only a query string, so every value interpolated
into the query is validated against a strict allowlist first.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping
from typing import Any

import httpx

from fabric._data_agent_bindings import canonical_fabric_id

__all__ = [
    "DEFAULT_GRAPH_TIMEOUT_SECONDS",
    "GRAPH_TOKEN_SCOPE",
    "MAX_NEIGHBOURS",
    "GraphQueryUnavailable",
    "execute_gql",
    "neighbourhood_queries",
    "parse_neighbourhood",
]

GRAPH_TOKEN_SCOPE = "https://api.fabric.microsoft.com/.default"
DEFAULT_GRAPH_TIMEOUT_SECONDS = 30.0
MAX_NEIGHBOURS = 50
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_SUBJECT = re.compile(r"[A-Za-z0-9_./:@ \-]{1,256}")
_OK_STATUS = {"00000", "01000", "02000"}


class GraphQueryUnavailable(RuntimeError):
    """The graph could not be queried; the message is safe to log and emit."""


def execute_gql(
    *,
    workspace_id: str,
    graph_model_id: str,
    query: str,
    token: str,
    timeout_seconds: float = DEFAULT_GRAPH_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Run one GQL query and return the response ``result`` object."""
    try:
        workspace = canonical_fabric_id(workspace_id, "workspace ID")
        graph = canonical_fabric_id(graph_model_id, "graph model ID")
    except (TypeError, ValueError):
        raise GraphQueryUnavailable("Fabric graph target is invalid") from None
    url = (
        f"https://api.fabric.microsoft.com/v1/workspaces/{workspace}"
        f"/graphModels/{graph}/executeQuery?beta=true"
    )
    try:
        response = httpx.post(
            url,
            json={"query": query},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout_seconds,
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        raise GraphQueryUnavailable("Fabric graph request timed out") from None
    except httpx.HTTPError:
        raise GraphQueryUnavailable("Fabric graph network request failed") from None
    if response.status_code == 401:
        raise GraphQueryUnavailable("Fabric graph authentication failed (HTTP 401)")
    if response.status_code == 403:
        raise GraphQueryUnavailable("Fabric graph access denied (HTTP 403)")
    if response.status_code == 429:
        raise GraphQueryUnavailable("Fabric graph rate limit exceeded (HTTP 429)")
    if response.status_code != 200:
        raise GraphQueryUnavailable(
            f"Fabric graph request failed (HTTP {response.status_code})"
        )
    if len(response.content) > _MAX_RESPONSE_BYTES:
        raise GraphQueryUnavailable("Fabric graph response is too large")
    try:
        body = json.loads(response.content)
    except ValueError:
        raise GraphQueryUnavailable("Malformed Fabric graph response") from None
    status = body.get("status") if isinstance(body, dict) else None
    code = str(status.get("code")) if isinstance(status, dict) else ""
    if code not in _OK_STATUS:
        raise GraphQueryUnavailable(f"Fabric graph query failed (GQL status {code[:5]})")
    result = body.get("result")
    if not isinstance(result, dict):
        raise GraphQueryUnavailable("Malformed Fabric graph response")
    return result


def _is_node_id(subject: str) -> bool:
    """Whether the subject names one node, by ARM or ontology id."""
    return subject.strip().casefold().startswith(("/subscriptions/", "ontology://"))


def _subject_filter(subject: str) -> str:
    cleaned = subject.strip()
    if not _SUBJECT.fullmatch(cleaned):
        raise ValueError("Ontology subject contains unsupported characters")
    literal = cleaned.casefold()
    field = "resource_id" if _is_node_id(literal) else "name"
    return f"lower(a.{field}) = '{literal}'"


def neighbourhood_queries(subject: str, *, limit: int = MAX_NEIGHBOURS) -> dict[str, str]:
    """One outgoing and one incoming one-hop query for a resource id or name."""
    bounded = max(1, min(int(limit), MAX_NEIGHBOURS))
    where = _subject_filter(subject)
    columns = (
        "a.resource_id AS a_id, a.name AS a_name, labels(a) AS a_labels, "
        "labels(e) AS edge_type, b.resource_id AS b_id, b.name AS b_name, "
        "labels(b) AS b_labels, b.ontology_version AS ontology_version"
    )
    return {
        "outgoing": f"MATCH (a)-[e]->(b) WHERE {where} RETURN {columns} LIMIT {bounded}",
        "incoming": f"MATCH (a)<-[e]-(b) WHERE {where} RETURN {columns} LIMIT {bounded}",
    }


def _subscription_of(resource_id: str) -> str:
    parts = [part for part in str(resource_id or "").split("/") if part]
    if len(parts) >= 2 and parts[0].casefold() == "subscriptions":
        return parts[1].casefold()
    return ""


def _first_label(value: object) -> str:
    return str(value[0]) if isinstance(value, list) and value else ""


def parse_neighbourhood(
    results: Mapping[str, Mapping[str, Any]],
    *,
    subject: str = "",
    allowed_subscriptions: Collection[str] = (),
) -> dict[str, Any]:
    """Turn the two directional results into bounded, cited relationship rows.

    A name can match resources in several places, so every row is judged by its
    own source. With ``allowed_subscriptions``, rows whose source is outside
    them are dropped, and ``PermissionError`` is raised when none remain. Rows
    from more than one source are never merged: the result then lists the
    matching ids (``ambiguous_resource_ids``) and no relationships.

    A full page means rows were cut off before these checks, so the result says
    ``truncated``. For a name, an empty remainder is then not a denial, because
    an in-scope match may be among the rows cut off.

    Each row carries the neighbour's subscription (when it is an ARM resource)
    so the caller's scope filter can drop neighbours outside the request scope.
    Logical ontology nodes such as applications have no ARM id and carry none.
    """
    rows = [
        (direction, row)
        for direction, result in results.items()
        for row in result.get("data") or []
        if isinstance(row, Mapping)
    ]
    truncated = any(
        len(result.get("data") or []) >= MAX_NEIGHBOURS for result in results.values()
    )
    if allowed_subscriptions and rows:
        rows = [
            (direction, row)
            for direction, row in rows
            if _subscription_of(row.get("a_id")) in allowed_subscriptions
        ]
        if not rows and (_is_node_id(subject) or not truncated):
            raise PermissionError("Fabric IQ graph subject is outside the authorized scope")
    sources = {
        str(row.get("a_id") or "").casefold(): str(row.get("a_id") or "")
        for _, row in rows
    }
    if len(sources) > 1:
        return {
            "anchor": {},
            "ontology_versions": [],
            "relationships": [],
            "truncated": truncated,
            "ambiguous_resource_ids": sorted(filter(None, sources.values())),
        }
    anchor: dict[str, str] = {}
    versions: set[str] = set()
    relationships: list[dict[str, Any]] = []
    for direction, row in rows:
        a_id = str(row.get("a_id") or "")
        if not anchor and a_id:
            anchor = {
                "resource_id": a_id,
                "name": str(row.get("a_name") or ""),
                "type": _first_label(row.get("a_labels")),
                "subscription_id": _subscription_of(a_id),
            }
        version = str(row.get("ontology_version") or "")
        if version:
            versions.add(version)
        b_id = str(row.get("b_id") or "")
        entry: dict[str, Any] = {
            "direction": direction,
            "relationship": _first_label(row.get("edge_type")),
            "neighbour": {
                "resource_id": b_id,
                "name": str(row.get("b_name") or ""),
                "type": _first_label(row.get("b_labels")),
            },
        }
        subscription = _subscription_of(b_id)
        if subscription:
            entry["subscription_id"] = subscription
        relationships.append(entry)
    return {
        "anchor": anchor,
        "ontology_versions": sorted(versions),
        "relationships": relationships,
        "truncated": truncated,
    }
