"""Read an ontology neighbourhood from a Fabric IQ GraphModel through GQL.

Uses the documented GraphModel Execute Query (beta) REST API, which accepts
user, service-principal and managed-identity tokens and requires a Viewer
workspace role. The API takes only a query string, so every value interpolated
into the query is validated against a strict allowlist first.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from typing import Any

import httpx

from fabric._data_agent_bindings import canonical_fabric_id

__all__ = [
    "DEFAULT_GRAPH_TIMEOUT_SECONDS",
    "GRAPH_ANSWER_TIMEOUT_SECONDS",
    "GRAPH_TOKEN_SCOPE",
    "MAX_HOPS",
    "MAX_HOP_NODES",
    "MAX_MATCHES",
    "MAX_RELATIONSHIPS",
    "MAX_ROWS",
    "GraphQueryUnavailable",
    "execute_gql",
    "hop_query",
    "node_query",
    "read_neighbourhood",
]

GRAPH_TOKEN_SCOPE = "https://api.fabric.microsoft.com/.default"
# The first query after a capacity resume was observed to take over 60 s.
DEFAULT_GRAPH_TIMEOUT_SECONDS = 90.0
GRAPH_ANSWER_TIMEOUT_SECONDS = 100.0
MAX_ROWS = 500
# What FabricIQToolAdapter passes on (operations.tools._MAX_ITEMS).
MAX_RELATIONSHIPS = 25
MAX_MATCHES = 5
MAX_HOPS = 3
MAX_HOP_NODES = 20
_DIRECTIONS = ("outgoing", "incoming")
_RESOURCE_PREFIXES = ("/subscriptions/", "ontology://application/")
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


def _literal(value: str) -> str:
    """The only way a value reaches a query: allowlisted, then casefolded."""
    cleaned = value.strip()
    if not _SUBJECT.fullmatch(cleaned):
        raise ValueError("Ontology subject contains unsupported characters")
    return cleaned.casefold()


def _parent_child(literal: str) -> list[str]:
    parts = literal.split("/")
    return parts if len(parts) > 1 and all(parts) and not _is_node_id(literal) else []


def _arm_parent_names(resource_id: str) -> list[str]:
    """Resource names along an ARM id, outermost parent first."""
    segments = [part for part in resource_id.casefold().split("/") if part]
    if "providers" not in segments:
        return []
    tail = segments[len(segments) - segments[::-1].index("providers") :]
    return tail[2::2]


def node_query(subject: str, *, allowed_subscriptions: Collection[str] = ()) -> str:
    """Find the nodes a resource id, name or ``parent/child`` refers to."""
    literal = _literal(subject)
    if _is_node_id(literal):
        where = f"lower(a.resource_id) = '{literal}'"
    else:
        names = [literal, *_parent_child(literal)[-1:]]
        where = " OR ".join(f"lower(a.name) = '{name}'" for name in names)
    if allowed_subscriptions:
        scoped = " OR ".join(
            f"lower(a.resource_id) STARTS WITH '/subscriptions/{_literal(value)}'"
            for value in sorted(allowed_subscriptions)
        )
        where = f"({where}) AND ({scoped})"
    return (
        f"MATCH (a) WHERE {where} RETURN a.resource_id AS a_id, a.name AS a_name, "
        f"labels(a) AS a_labels, a.ontology_version AS ontology_version LIMIT {MAX_ROWS}"
    )


def hop_query(
    node_ids: Sequence[str], *, direction: str, resources_only: bool = False
) -> str:
    """One link from every node of a frontier, in one direction."""
    arrow = "-[e]->" if direction == "outgoing" else "<-[e]-"
    where = " OR ".join(f"lower(a.resource_id) = '{_literal(value)}'" for value in node_ids)
    if resources_only:
        linked = " OR ".join(f"b.resource_id STARTS WITH '{prefix}'" for prefix in _RESOURCE_PREFIXES)
        where = f"({where}) AND ({linked})"
    return (
        f"MATCH (a){arrow}(b) WHERE {where} RETURN a.resource_id AS a_id, "
        "labels(e) AS edge_type, b.resource_id AS b_id, b.name AS b_name, "
        f"labels(b) AS b_labels, b.ontology_version AS ontology_version LIMIT {MAX_ROWS}"
    )


def _subscription_of(resource_id: str) -> str:
    parts = [part for part in str(resource_id or "").split("/") if part]
    if len(parts) >= 2 and parts[0].casefold() == "subscriptions":
        return parts[1].casefold()
    return ""


def _is_extension(resource_id: str) -> bool:
    """An ARM record attached to a resource, such as a finding: a second provider namespace."""
    return resource_id.casefold().count("/providers/") > 1


def _is_expandable(resource_id: str) -> bool:
    """An ARM resource, not a subscription, a resource group or a record about a resource."""
    parts = [part for part in resource_id.split("/") if part]
    return bool(_subscription_of(resource_id)) and len(parts) > 4 and not _is_extension(resource_id)


def _first_label(value: object) -> str:
    return str(value[0]) if isinstance(value, list) and value else ""


def _matched_nodes(
    rows: Iterable[Mapping[str, Any]], subject: str, versions: set[str]
) -> list[dict[str, str]]:
    parts = _parent_child(_literal(subject))
    nodes: dict[str, dict[str, str]] = {}
    for row in rows:
        resource_id = str(row.get("a_id") or "")
        name = str(row.get("a_name") or "")
        if not resource_id:
            continue
        if (
            parts
            and name.casefold() != "/".join(parts)
            and (name.casefold() != parts[-1] or _arm_parent_names(resource_id)[-len(parts) :] != parts)
        ):
            continue
        if row.get("ontology_version"):
            versions.add(str(row["ontology_version"]))
        nodes[resource_id.casefold()] = {
            "resource_id": resource_id,
            "name": name,
            "type": _first_label(row.get("a_labels")),
            "subscription_id": _subscription_of(resource_id),
        }
    return [nodes[key] for key in sorted(nodes)]


def _in_turn(entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Take one row per relationship label at a time."""
    queues: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for entry in entries:
        queues[entry["relationship"]].append(entry)
    return [
        entry
        for group in zip_longest(*(queues[label] for label in sorted(queues)))
        for entry in group
        if entry is not None
    ]


def _ranked(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Links to resources and applications first, nearest hop first, then the rest."""
    linked: defaultdict[int, list[dict[str, Any]]] = defaultdict(list)
    other: list[dict[str, Any]] = []
    for entry in entries:
        neighbour = str(entry["neighbour"]["resource_id"]).casefold()
        if neighbour.startswith(_RESOURCE_PREFIXES) and not _is_extension(neighbour):
            linked[entry["hop"]].append(entry)
        else:
            other.append(entry)
    return [entry for hop in sorted(linked) for entry in _in_turn(linked[hop])] + _in_turn(other)


def _traverse(
    anchor: dict[str, str],
    query: Callable[[str], list[Mapping[str, Any]]],
    hops: int,
    allowed: Collection[str],
    versions: set[str],
) -> dict[str, Any]:
    """Follow links from one node; raises only when nothing at all could be read."""
    edges: dict[tuple[str, str, str], dict[str, Any]] = {}
    visited = {anchor["resource_id"].casefold()}
    frontier = [anchor["resource_id"]]
    skipped: set[str] = set()
    unexpanded = 0
    cut = False
    incomplete = ""

    for hop in range(1, hops + 1):
        skipped.update(value for value in frontier if not _SUBJECT.fullmatch(value))
        ids = [value for value in frontier if value not in skipped][:MAX_HOP_NODES]
        if not ids:
            if hop == 1:
                incomplete = "the resource id cannot be queried, so its links were not read"
            break

        def read(
            direction: str, ids: list[str] = ids
        ) -> tuple[list[Mapping[str, Any]], bool, str]:
            rows = query(hop_query(ids, direction=direction))
            if len(rows) < MAX_ROWS:
                return rows, False, ""
            try:
                return rows + query(hop_query(ids, direction=direction, resources_only=True)), True, ""
            except GraphQueryUnavailable as exc:
                return rows, True, str(exc)

        with ThreadPoolExecutor(max_workers=len(_DIRECTIONS)) as pool:
            futures = {direction: pool.submit(read, direction) for direction in _DIRECTIONS}
        members = {value.casefold() for value in ids}
        added: list[dict[str, Any]] = []
        answered = False
        for direction, future in futures.items():
            try:
                rows, full, error = future.result()
            except GraphQueryUnavailable as exc:
                incomplete = str(exc)
                continue
            answered = True
            cut = cut or full
            incomplete = incomplete or error
            for row in rows:
                a_id = str(row.get("a_id") or "")
                b_id = str(row.get("b_id") or "")
                subscription = _subscription_of(b_id)
                # No row from, or to, a resource outside a restricted scope.
                if a_id.casefold() not in members or (
                    allowed and subscription and subscription not in allowed
                ):
                    continue
                label = _first_label(row.get("edge_type"))
                source, target = (a_id, b_id) if direction == "outgoing" else (b_id, a_id)
                key = (source.casefold(), label, target.casefold())
                if key in edges:
                    continue
                if row.get("ontology_version"):
                    versions.add(str(row["ontology_version"]))
                entry: dict[str, Any] = {
                    "direction": direction,
                    "relationship": label,
                    "hop": hop,
                    "from_id": a_id,
                    "neighbour": {
                        "resource_id": b_id,
                        "name": str(row.get("b_name") or ""),
                        "type": _first_label(row.get("b_labels")),
                    },
                }
                if subscription:
                    entry["subscription_id"] = subscription
                edges[key] = entry
                added.append(entry)
        if not answered and hop == 1:
            raise GraphQueryUnavailable(incomplete)
        if incomplete or hop == hops:
            break
        reached: dict[str, str] = {}
        for entry in _in_turn(added):
            b_id = entry["neighbour"]["resource_id"]
            if _is_expandable(b_id) and b_id.casefold() not in visited:
                reached.setdefault(b_id.casefold(), b_id)
        visited.update(reached)
        skipped.update(value for value in reached.values() if not _SUBJECT.fullmatch(value))
        frontier = [value for value in reached.values() if value not in skipped]
        unexpanded += max(0, len(frontier) - MAX_HOP_NODES)

    # Nothing read and something failed: this is not "no relationships".
    if incomplete and not edges:
        raise GraphQueryUnavailable(incomplete)

    ranked = _ranked(list(edges.values()))
    omitted = Counter(entry["relationship"] for entry in ranked[MAX_RELATIONSHIPS:])
    match: dict[str, Any] = {
        "anchor": anchor,
        "relationships": ranked[:MAX_RELATIONSHIPS],
        "omitted": dict(sorted(omitted.items())),
        "truncated": bool(omitted or cut or skipped or unexpanded or incomplete),
    }
    if cut:
        match["omitted_is_lower_bound"] = True
    if skipped:
        match["skipped_ids"] = len(skipped)
    if unexpanded:
        match["unexpanded_nodes"] = unexpanded
    if incomplete:
        match["incomplete"] = incomplete
    return match


def read_neighbourhood(
    subject: str,
    *,
    run: Callable[[str, float], Mapping[str, Any]],
    hops: int = 1,
    allowed_subscriptions: Collection[str] = (),
    budget_seconds: float = GRAPH_ANSWER_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Resolve the subject to nodes, then read the links of each within one deadline.

    ``run(query, timeout_seconds)`` executes one GQL query. Up to
    ``MAX_MATCHES`` matching nodes are answered separately (``matches``); more
    are only listed (``ambiguous_resource_ids``). ``truncated`` says something
    was not read or not returned.

    With ``allowed_subscriptions`` only nodes and neighbours inside them are
    returned or expanded. A name found only outside them looks exactly like a
    missing one apart from ``denied``, which is for metrics only; an id outside
    them raises ``PermissionError``.
    """
    deadline = time.monotonic() + budget_seconds
    versions: set[str] = set()

    def query(text: str) -> list[Mapping[str, Any]]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise GraphQueryUnavailable("Fabric graph request timed out")
        result = run(text, min(DEFAULT_GRAPH_TIMEOUT_SECONDS, remaining))
        return [row for row in result.get("data") or [] if isinstance(row, Mapping)]

    rows = query(node_query(subject))
    full = len(rows) >= MAX_ROWS
    nodes = _matched_nodes(rows, subject, versions)
    denied = False
    if allowed_subscriptions:
        found = bool(nodes)
        if full:
            # In-scope matches may be among the rows cut off, so ask for those alone.
            rows = query(node_query(subject, allowed_subscriptions=allowed_subscriptions))
            full = len(rows) >= MAX_ROWS
            nodes = _matched_nodes(rows, subject, versions)
        nodes = [node for node in nodes if node["subscription_id"] in allowed_subscriptions]
        denied = found and not nodes
        if denied and _is_node_id(subject):
            raise PermissionError("Fabric IQ graph subject is outside the authorized scope")

    answer: dict[str, Any] = {"matches": [], "denied": denied, "truncated": full}
    if len(nodes) > MAX_MATCHES:
        answer["ambiguous_resource_ids"] = [node["resource_id"] for node in nodes]
    elif nodes:
        with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
            futures = [
                pool.submit(_traverse, node, query, hops, allowed_subscriptions, versions)
                for node in nodes
            ]
        failures: list[GraphQueryUnavailable] = []
        for node, future in zip(nodes, futures, strict=True):
            try:
                answer["matches"].append(future.result())
            except GraphQueryUnavailable as exc:
                failures.append(exc)
                answer["matches"].append(
                    {"anchor": node, "relationships": [], "truncated": True, "incomplete": str(exc)}
                )
        if len(failures) == len(nodes):
            raise failures[0]
        answer["truncated"] = full or any(match["truncated"] for match in answer["matches"])
    answer["ontology_versions"] = sorted(versions)
    return answer
