"""Manages the Fabric Data Agent item that proposes advisory, non-authoritative
relationship suggestions on top of the deterministic ontology graph written by
the ontology pipeline (``ontology_entities``/``ontology_relationships``
in the ``operational_context_graph`` lakehouse).

Mirrors the other Fabric item managers' resolve-by-name-or-id,
create-if-missing pattern via Fabric's generic Items API
(``POST/GET /workspaces/{id}/items``), the same surface those managers use,
rather than the Microsoft-published ``fabric-data-agent-sdk`` package.

Why not the SDK (documented, not a shortcut): this repo already owns a
top-level ``fabric`` Python package (``src/fabric/``, a regular package with
an ``__init__.py``, importable as ``fabric.auth``/``fabric.fabric_client``/
etc. throughout this codebase). ``fabric-data-agent-sdk`` publishes its own
code under the *same* top-level ``fabric`` namespace (``fabric.dataagent``).
Verified live in this repo's ``.venv``: with both installed, ``import
fabric`` always resolves to this repo's ``src/fabric/__init__.py`` (it is
first on ``sys.path`` and is a regular, non-namespace package), so
``from fabric.dataagent.client import ...`` raises
``ModuleNotFoundError: No module named 'fabric.dataagent'`` even though the
SDK package is genuinely installed (confirmed via
``pip show -f fabric-data-agent-sdk``, which does list
``fabric/dataagent/...`` files under site-packages). Renaming this repo's
long-established ``fabric`` package to work around a third-party package's
namespace choice is out of scope for this exploratory addition, so this
module talks to the same public Fabric Items REST API the SDK itself uses
under the hood (per Microsoft Learn's "Fabric data agent Python SDK
(preview)" doc: "It runs on the Fabric public REST API, which is the same
surface you already use for other workspaces and items").

Item-management ("management plane") operations -- create the DataAgent
item, attach a lakehouse datasource, set AI instructions, publish -- are
covered by this manager.

Querying a published Data Agent ("runtime") is a *distinct* surface: per
Microsoft Learn ("Fabric data agent Python SDK (preview)"), a published
Data Agent is queried through its Model Context Protocol (MCP) endpoint
(``https://api.fabric.microsoft.com/v1/mcp/workspaces/{workspaceId}/dataagents/{dataAgentId}/agent``)
or the SDK's OpenAI-compatible client -- there is no plain synchronous
REST "ask a question, get structured JSON back" endpoint documented for
this preview feature. See ``docs/fabric-data-agent-relationship-suggestions.md``
for the honest write-up of what is/isn't automatable today."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .fabric_client import FabricClient, canonical_fabric_id

if TYPE_CHECKING:
    from ontology_discovery.generation_resolver import (
        CompatibilityAlias,
        GenerationSelection,
    )

ITEM_TYPE = "DataAgent"

#: Fabric's published Data Agent definition schema version, per Microsoft
#: Learn's "Data Agent item definition" article (verified live 2026 doc
#: fetch): the top-level ``Files/Config/data_agent.json`` part just pins
#: this schema version, all real configuration lives in the sibling
#: ``stage_config.json``/``datasource.json``/``fewshots.json`` parts.
_DATA_AGENT_SCHEMA_VERSION = "2.1.0"
_DATASOURCE_SCHEMA_VERSION = "1.0.0"
_STAGE_CONFIG_SCHEMA_VERSION = "1.0.0"

#: Fixed AI instructions steering the Data Agent toward proposing candidate
#: relationships (not answering arbitrary BI questions) -- this is the
#: prompt/system-instruction half of "prompts the Data Agent to analyze the
#: entity/relationship tables and propose candidate additional
#: relationships"; the other half (actually invoking it and parsing a
#: structured response) is the documented gap -- see module docstring.
RELATIONSHIP_SUGGESTION_INSTRUCTIONS = (
    "You analyze the ontology_entities and ontology_relationships tables of "
    "an operational context graph (Application, BusinessService, "
    "VirtualMachine, PatchAssessment, AdvisorRecommendation, and other "
    "resource entity types, connected by belongsTo/assessedBy/impacts/"
    "dependsOn and other deterministic relationships). Your job is only to "
    "SUGGEST additional candidate relationships that the existing "
    "relationships table does not already contain, based on patterns you "
    "notice in the data -- for example, resources sharing the same tag "
    "values, similar naming conventions, or correlated deployment "
    "timestamps/locations. For every candidate relationship you propose, "
    "respond with one JSON object per line containing exactly these keys: "
    "subject_id, subject_type, predicate, object_id, object_type, "
    "confidence (0.0-1.0), rationale (a short plain-English explanation of "
    "the pattern you noticed). Never claim a relationship already present "
    "in ontology_relationships is new. Do not attempt to modify any table; "
    "you are advisory only."
)


def _validate_lakehouse_source(lakehouse_id: str, workspace_id: str) -> tuple[str, str]:
    return (
        canonical_fabric_id(lakehouse_id, "Lakehouse ID"),
        canonical_fabric_id(workspace_id, "Lakehouse workspace ID"),
    )


class DataAgentManager:
    """Thin manager over Fabric's DataAgent item type."""

    ITEM_TYPE = ITEM_TYPE

    def __init__(self, client: FabricClient, workspace_id: str) -> None:
        self.client = client
        self.workspace_id = canonical_fabric_id(workspace_id, "Data Agent workspace ID")
        self.base_path = f"/workspaces/{self.workspace_id}/items"

    def resolve(self, *, item_id: str = "", display_name: str = "") -> dict[str, Any] | None:
        if not isinstance(item_id, str):
            raise TypeError("Data Agent item ID must be a string")
        if item_id:
            item_id = canonical_fabric_id(item_id, "Data Agent item ID")
            item = self.client.request("GET", f"{self.base_path}/{item_id}")
            return self._validate_item(item, expected_id=item_id)
        if not isinstance(display_name, str) or not display_name.strip():
            raise ValueError("A Data Agent item_id or display_name is required")
        matches = []
        for item in self.client.iter_items(
            self.base_path,
            params={"type": self.ITEM_TYPE},
            require_same_collection=True,
            require_value_array=True,
        ):
            item = self._validate_item(item)
            if item["displayName"].casefold() == display_name.casefold():
                matches.append(item)
        if len(matches) > 1:
            raise ValueError(f"Multiple Fabric data agents named {display_name!r}; configure item_id")
        return matches[0] if matches else None

    def get_definition(self, item_id: str) -> dict[str, Any]:
        """Read a potentially sensitive public definition without changing the item.

        Fabric requires item read/write permissions for this read operation.
        """
        item_id = canonical_fabric_id(item_id, "Data Agent item ID")
        response = self.client.request(
            "POST",
            f"/workspaces/{self.workspace_id}/dataAgents/{item_id}/getDefinition",
            require_lro_result=True,
        )
        definition = response.get("definition")
        if not isinstance(definition, dict):
            raise TypeError("Fabric Data Agent definition must be an object")
        parts = definition.get("parts")
        if not isinstance(parts, list):
            raise TypeError("Fabric Data Agent definition parts must be an array")
        if not parts:
            raise ValueError("Fabric Data Agent definition must contain parts")
        paths: set[str] = set()
        for part in parts:
            if not isinstance(part, dict):
                raise TypeError("Fabric Data Agent definition part must be an object")
            path = part.get("path")
            if not isinstance(path, str) or not path.strip() or path in paths:
                raise ValueError("Fabric Data Agent definition has an invalid or duplicate part path")
            paths.add(path)
            if part.get("payloadType") != "InlineBase64":
                raise ValueError("Fabric Data Agent definition part has an unsupported payload type")
            payload = part.get("payload")
            if not isinstance(payload, str):
                raise TypeError("Fabric Data Agent definition part payload must be a string")
            try:
                base64.b64decode(payload, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("Fabric Data Agent definition part is not valid base64") from exc
        return definition

    def _validate_item(
        self,
        item: dict[str, Any],
        *,
        expected_id: str = "",
        expected_type: str | None = ITEM_TYPE,
    ) -> dict[str, Any]:
        label = "Data Agent" if expected_type == ITEM_TYPE else "recoverable item"
        if not isinstance(item, dict):
            raise TypeError(f"Fabric {label} metadata must be an object")
        try:
            identifier = canonical_fabric_id(item.get("id"), f"{label} item ID")
            workspace = canonical_fabric_id(item.get("workspaceId"), f"{label} workspace ID")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Fabric {label} metadata has an invalid item or workspace ID") from exc
        display_name = item.get("displayName")
        item_type = item.get("type")
        if (
            workspace != self.workspace_id
            or not isinstance(display_name, str)
            or not display_name.strip()
            or not isinstance(item_type, str)
            or not item_type.strip()
            or (expected_type is not None and item_type != expected_type)
            or (expected_id and identifier != expected_id)
        ):
            raise ValueError(
                f"Fabric {label} metadata does not match the requested item and workspace"
            )
        return {**item, "id": identifier, "workspaceId": workspace}

    def create(
        self,
        display_name: str,
        *,
        lakehouse_id: str,
        lakehouse_workspace_id: str,
        lakehouse_display_name: str,
        description: str = "",
        ai_instructions: str = RELATIONSHIP_SUGGESTION_INSTRUCTIONS,
    ) -> dict[str, Any]:
        """Creates a DataAgent item with a public definition (per Microsoft
        Learn's "Data Agent item definition" article) that already stages a
        lakehouse-tables datasource pointed at the ontology lakehouse and
        sets the relationship-suggestion AI instructions -- so the item is
        immediately usable (modulo publishing) rather than requiring a
        second manual portal configuration pass.

        Refuse creation when a recoverable workspace item has the same name,
        or the recovery listing cannot be verified. The check is not atomic.
        """
        if not isinstance(display_name, str) or not display_name.strip():
            raise ValueError("A Data Agent display_name is required")
        lakehouse_id, lakehouse_workspace_id = _validate_lakehouse_source(
            lakehouse_id, lakehouse_workspace_id
        )
        for recoverable in self.client.iter_items(
            f"/workspaces/{self.workspace_id}/recoverableItems",
            require_same_collection=True,
            require_value_array=True,
        ):
            item = self._validate_item(recoverable, expected_type=None)
            if item["displayName"].casefold() == display_name.casefold():
                raise ValueError(
                    f"Fabric item {display_name!r} is recoverable in workspace "
                    f"{self.workspace_id} (item {item['id']}, type {item['type']}); "
                    "review or restore it, "
                    "or choose a different name before creating another agent"
                )
        definition = build_data_agent_definition(
            lakehouse_id=lakehouse_id,
            lakehouse_workspace_id=lakehouse_workspace_id,
            lakehouse_display_name=lakehouse_display_name,
            ai_instructions=ai_instructions,
        )
        created = self.client.request(
            "POST",
            self.base_path,
            json_body={
                "displayName": display_name,
                "description": description
                or "Advisory relationship-suggestion Data Agent over the ontology_pipeline graph",
                "type": self.ITEM_TYPE,
                "definition": definition,
            },
            retry_transient=False,
            require_lro_result=True,
        )
        item = self._validate_item(created)
        if item["displayName"].casefold() != display_name.casefold():
            raise ValueError("Created Data Agent name does not match the requested name")
        return item

    def update_definition(self, item_id: str, definition: dict[str, Any]) -> dict[str, Any]:
        """Updates an existing DataAgent item's staged definition via the
        generic Items API's ``updateDefinition`` operation (unlike
        ``publish``, this one *is* the standard generic-Items-API path and
        is shared across item types, including Notebook/Environment
        elsewhere in this repo)."""
        item_id = canonical_fabric_id(item_id, "Data Agent item ID")
        return self.client.request(
            "POST",
            f"{self.base_path}/{item_id}/updateDefinition",
            json_body={"definition": definition},
            retry_transient=False,
        )

    def publish(self, item_id: str, *, published_description: str = "") -> dict[str, Any]:
        """Publishes the staged DataAgent configuration, per Microsoft
        Learn's "Publish Data Agent" operation -- verified live against the
        actual API during this session, this is a DataAgent-specific path
        (``POST /workspaces/{id}/dataAgents/{dataAgentId}/staging/publish``),
        distinct from the generic Items API's own ``.../items/{id}/publish``
        (which 404s for DataAgent items; the initial implementation of this
        method assumed the generic path and had to be corrected after a
        live 404). Uses the DataAgent-specific staging publish path."""
        item_id = canonical_fabric_id(item_id, "Data Agent item ID")
        # Verified live: this endpoint 400s if the JSON body is omitted
        # entirely (``json_body=None``) but accepts ``{}``, so always send a
        # (possibly empty) dict rather than collapsing an empty body away.
        body: dict[str, Any] = {}
        if published_description:
            body["publishedDescription"] = published_description
        return self.client.request(
            "POST",
            f"/workspaces/{self.workspace_id}/dataAgents/{item_id}/staging/publish",
            json_body=body,
            retry_transient=False,
        )


def _b64(payload: dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def build_data_agent_definition(
    *,
    lakehouse_id: str,
    lakehouse_workspace_id: str,
    lakehouse_display_name: str,
    ai_instructions: str,
    table_names: tuple[str, ...] = ("ontology_entities", "ontology_relationships"),
    table_columns: Mapping[str, tuple[str, ...]] | None = None,
    generation: GenerationSelection | None = None,
    table_aliases: Mapping[str, CompatibilityAlias] | None = None,
) -> dict[str, Any]:
    """Builds the DataAgent item definition ``parts`` payload per Microsoft
    Learn's "Data Agent item definition" article (fetched live during this
    session): ``Files/Config/data_agent.json`` (schema pin),
    ``Files/Config/draft/stage_config.json`` (AI instructions),
    ``Files/Config/draft/{type}-{name}/datasource.json`` (one lakehouse
    datasource, staged so a subsequent ``publish()`` call promotes it).

    ``table_names`` are staged as *selected* ``lakehouse_tables.table``
    elements on the datasource (``is_selected: true``) -- fetched from the
    ``DataSourceElement`` schema at
    ``developer.microsoft.com/json-schemas/fabric/item/dataAgent/definition/dataSource/1.0.0/schema.json``.
    When ``table_columns`` is supplied, selections use Fabric's nested
    ``Schemas/{schema}/Tables/{table}/{column}`` tree, and every named column
    is selected beneath its table. The default flat form remains available
    for existing callers that do not provide column selections.
    This was discovered live during this session: a datasource with no
    ``elements`` selected causes ``tools/call`` on the published agent's MCP
    endpoint to return ``{"isError": true, "text": "...run failed before
    producing a result."}`` -- the agent has a lakehouse attached but no
    tables it's actually allowed to query. Explicitly selecting
    ``ontology_entities``/``ontology_relationships`` (the two Delta tables
    ``ontology_pipeline.py`` writes) fixes this.

    This only stages the *definition* of what data source the agent should
    reason over and how it should behave -- it does not itself invoke the
    agent (see module docstring: querying is a separate, MCP-based runtime
    surface, not exercised by this manager)."""

    if table_aliases is not None:
        table_names = _bound_alias_names(table_names, generation, table_aliases)
    if table_columns is not None:
        if not isinstance(table_columns, Mapping):
            raise TypeError("table_columns must map table names to selected column names")
        if set(table_columns) != set(table_names):
            raise ValueError("table_columns must contain exactly the selected table names")
        for table_name in table_names:
            columns = table_columns[table_name]
            if (
                not isinstance(columns, tuple)
                or not columns
                or any(not isinstance(column, str) or not column.strip() for column in columns)
                or len(set(columns)) != len(columns)
            ):
                raise ValueError(f"Invalid selected columns for {table_name!r}")
    datasource_name = lakehouse_display_name or "ontology_lakehouse"
    datasource_part_prefix = f"Files/Config/draft/lakehouse_tables-{datasource_name}"

    data_agent_json = {"$schema": _DATA_AGENT_SCHEMA_VERSION}
    stage_config_json = {
        "$schema": _STAGE_CONFIG_SCHEMA_VERSION,
        "aiInstructions": ai_instructions,
    }
    datasource_json = {
        "$schema": _DATASOURCE_SCHEMA_VERSION,
        "artifactId": lakehouse_id,
        "workspaceId": lakehouse_workspace_id,
        "displayName": datasource_name,
        "type": "lakehouse_tables",
        "userDescription": (
            "Deterministic operational context graph (entities + "
            "relationships) ported from AIOps's entity_builder.py/"
            "relationship_builder.py."
        ),
        "elements": (
            [
                {
                    "is_selected": False,
                    "display_name": "Schemas",
                    "type": "schema_grouping",
                    "children": [
                        {
                            "is_selected": False,
                            "display_name": "dbo",
                            "type": "lakehouse_tables.schema",
                            "children": [
                                {
                                    "is_selected": False,
                                    "display_name": "Tables",
                                    "type": "table_grouping",
                                    "children": [
                                        {
                                            "is_selected": True,
                                            "display_name": table_name,
                                            "type": "lakehouse_tables.table",
                                            "children": [
                                                {
                                                    "is_selected": True,
                                                    "display_name": column,
                                                    "type": "lakehouse_tables.column",
                                                    "children": [],
                                                }
                                                for column in table_columns[table_name]
                                            ],
                                        }
                                        for table_name in table_names
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
            if table_columns is not None
            else [
                {
                    "is_selected": True,
                    "display_name": table_name,
                    "type": "lakehouse_tables.table",
                }
                for table_name in table_names
            ]
        ),
    }

    return {
        "parts": [
            {
                "path": "Files/Config/data_agent.json",
                "payload": _b64(data_agent_json),
                "payloadType": "InlineBase64",
            },
            {
                "path": "Files/Config/draft/stage_config.json",
                "payload": _b64(stage_config_json),
                "payloadType": "InlineBase64",
            },
            {
                "path": f"{datasource_part_prefix}/datasource.json",
                "payload": _b64(datasource_json),
                "payloadType": "InlineBase64",
            },
        ]
    }


def _bound_alias_names(
    table_names: tuple[str, ...],
    generation: GenerationSelection | None,
    table_aliases: Mapping[str, CompatibilityAlias],
) -> tuple[str, ...]:
    if generation is None:
        raise ValueError("generation is required with ontology table aliases")
    bound: list[str] = []
    for name in table_names:
        try:
            alias = table_aliases[name]
        except KeyError as exc:
            raise ValueError(f"Missing compatibility alias for {name!r}") from exc
        if alias.logical_name != name or alias.generation_id != generation.generation_id:
            raise ValueError(f"Compatibility alias for {name!r} is not bound to the selection")
        bound.append(alias.logical_name)
    return tuple(bound)


def ensure_data_agent(
    manager: DataAgentManager,
    *,
    display_name: str,
    lakehouse_id: str,
    lakehouse_workspace_id: str,
    lakehouse_display_name: str,
    item_id: str = "",
    ai_instructions: str = RELATIONSHIP_SUGGESTION_INSTRUCTIONS,
    replace_existing_definition: bool = False,
) -> dict[str, Any]:
    """Idempotent resolve-or-create of the DataAgent item.

    Existing definitions are preserved unless the caller explicitly opts in
    to replacing the staged definition after reviewing it.
    """
    if not isinstance(replace_existing_definition, bool):
        raise TypeError("replace_existing_definition must be a boolean")
    item = manager.resolve(item_id=item_id, display_name=display_name)
    if item is not None:
        if not replace_existing_definition:
            return {**item, "action": "resolved"}
        lakehouse_id, lakehouse_workspace_id = _validate_lakehouse_source(
            lakehouse_id, lakehouse_workspace_id
        )
        definition = build_data_agent_definition(
            lakehouse_id=lakehouse_id,
            lakehouse_workspace_id=lakehouse_workspace_id,
            lakehouse_display_name=lakehouse_display_name,
            ai_instructions=ai_instructions,
        )
        manager.update_definition(str(item["id"]), definition)
        return {**item, "action": "updated"}
    created = manager.create(
        display_name,
        lakehouse_id=lakehouse_id,
        lakehouse_workspace_id=lakehouse_workspace_id,
        lakehouse_display_name=lakehouse_display_name,
        ai_instructions=ai_instructions,
    )
    return {**created, "action": "created"}


__all__ = [
    "ITEM_TYPE",
    "RELATIONSHIP_SUGGESTION_INSTRUCTIONS",
    "DataAgentManager",
    "build_data_agent_definition",
    "ensure_data_agent",
]
