"""Request-bound, explicitly configured Azure MCP operations."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from azure.core.exceptions import AzureError

from api.errors import ApiError
from api.evidence import Evidence
from api.rbac import Principal
from api.scope import Scope
from operations.specialist_manifest import load_specialist_manifest
from operations.tools import (
    STATUS_DENIED,
    STATUS_EMPTY,
    STATUS_OK,
    STATUS_UNAVAILABLE,
    ToolResult,
)

GROUP_LIST = "azure_mcp.group_list"
COMPUTE_VM_GET = "azure_mcp.compute_vm_get"
RESOURCE_HEALTH_GET = "azure_mcp.resourcehealth_availability-status_get"
ADVISOR_SUMMARY = "azure_mcp.advisor_recommendation_summary"
ADVISOR_LIST = "azure_mcp.advisor_recommendation_list"
ROLE_ASSIGNMENT_LIST = "azure_mcp.role_assignment_list"
HEALTH_EVENTS_LIST = "azure_mcp.resourcehealth_health-events_list"
ACTIVITY_LOG_LIST = "azure_mcp.monitor_activitylog_list"
SERVICE_GUIDE = "azure_mcp.wellarchitectedframework_serviceguide_get"
DEPLOYMENT_STATUS = "azure_mcp.arm_get_deployment_status"
COST_SUMMARY = "azure_mcp.arm_query_costs"
SUBSCRIPTION_LIST = "azure_mcp.subscription_list"
RESOURCE_GRAPH_QUERY = "azure_mcp.arm_execute_query"
POLICY_ASSIGNMENT_LIST = "azure_mcp.policy_assignment_list"
WEBAPP_GET = "azure_mcp.appservice_webapp_get"
FUNCTIONAPP_GET = "azure_mcp.functionapp_get"
RESOURCE_LOG_QUERY = "azure_mcp.monitor_resource_log_query"
AZURE_MCP_TOOLS = {
    GROUP_LIST: "group_list",
    COMPUTE_VM_GET: "compute_vm_get",
    RESOURCE_HEALTH_GET: "resourcehealth_availability-status_get",
    ADVISOR_SUMMARY: "advisor_recommendation_summary",
    ADVISOR_LIST: "advisor_recommendation_list",
    ROLE_ASSIGNMENT_LIST: "role_assignment_list",
    HEALTH_EVENTS_LIST: "resourcehealth_health-events_list",
    ACTIVITY_LOG_LIST: "monitor_activitylog_list",
    SERVICE_GUIDE: "wellarchitectedframework_serviceguide_get",
    DEPLOYMENT_STATUS: "arm_get_deployment_status",
    COST_SUMMARY: "arm_query_costs",
    SUBSCRIPTION_LIST: "subscription_list",
    RESOURCE_GRAPH_QUERY: "arm_execute_query",
    POLICY_ASSIGNMENT_LIST: "policy_assignment_list",
    WEBAPP_GET: "appservice_webapp_get",
    FUNCTIONAPP_GET: "functionapp_get",
    RESOURCE_LOG_QUERY: "monitor_resource_log_query",
}
_LOGGER = logging.getLogger(__name__)
_MAX_RESPONSE_BYTES = 1_048_576
_MAX_GROUPS = 25
_MAX_GUIDE_CHARS = 4_000
_PROTOCOL = "2025-06-18"
_ARM_RESOURCE_RE = re.compile(
    r"/subscriptions/([^/]+)/resourceGroups/([A-Za-z0-9_.()-]{1,90})"
    r"/providers/([A-Za-z0-9.]{1,128})/([A-Za-z0-9_.-]{1,128})"
    r"/([A-Za-z0-9_.()-]{1,128})",
    flags=re.IGNORECASE,
)
_TOKEN_EXECUTOR = ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="azure-mcp-token"
)


def validate_group_list(arguments: Mapping[str, Any], scope: Scope) -> str:
    """Validate a subscription-scoped resource-group listing."""

    if not isinstance(arguments, Mapping) or set(arguments) != {"subscription"}:
        raise ValueError("group_list requires exactly one subscription")
    raw = arguments["subscription"]
    if not isinstance(raw, str):
        raise TypeError("subscription must be a UUID")
    try:
        subscription = str(uuid.UUID(raw))
    except (ValueError, AttributeError) as exc:
        raise ValueError("subscription must be a UUID") from exc
    if raw.casefold() != subscription:
        raise ValueError("subscription must be a canonical UUID")
    if not scope.is_satisfiable() or set(scope.dimensions) - {"subscription"}:
        raise ValueError("group_list cannot enforce this scope")
    allowed = scope.values("subscription")
    if allowed and subscription not in allowed:
        raise ValueError("subscription is outside the requested scope")
    return subscription


def _id_in_subscription(value: Any, subscription: str) -> bool:
    if (
        not isinstance(value, str)
        or any(marker in value for marker in ("?", "#", "%", "//", "\\"))
        or any(part in {".", ".."} for part in value.split("/"))
    ):
        return False
    prefix = f"/subscriptions/{subscription}".casefold()
    lowered = value.casefold()
    return lowered == prefix or lowered.startswith(prefix + "/")


def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return value.casefold() == str(uuid.UUID(value))
    except ValueError:
        return False


def validate_azure_arguments(
    tool: str, arguments: Mapping[str, Any], scope: Scope
) -> dict[str, Any]:
    """Validate the complete scope and arguments for a supported Azure operation."""

    if tool in {
        GROUP_LIST,
        ADVISOR_SUMMARY,
        ADVISOR_LIST,
        ROLE_ASSIGNMENT_LIST,
        HEALTH_EVENTS_LIST,
        COST_SUMMARY,
    }:
        return {"subscription": validate_group_list(arguments, scope)}
    if not isinstance(arguments, Mapping):
        raise TypeError("Azure MCP arguments must be a mapping")
    if tool == SUBSCRIPTION_LIST:
        if arguments or not scope.is_unrestricted():
            raise ValueError("subscription listing requires an unrestricted scope")
        return {}
    if tool == RESOURCE_GRAPH_QUERY:
        if set(arguments) != {"query"} or not scope.is_unrestricted():
            raise ValueError("Resource Graph requires an unrestricted scope and query")
        query = arguments["query"]
        if not isinstance(query, str) or not query.strip() or len(query) > 4_096:
            raise ValueError("invalid Resource Graph query")
        return {"query": query}
    if tool == POLICY_ASSIGNMENT_LIST:
        if not scope.is_unrestricted():
            raise ValueError("policy listing requires an unrestricted scope")
        return {"subscription": validate_group_list(arguments, scope)}
    if tool == RESOURCE_LOG_QUERY:
        if not scope.is_unrestricted():
            raise ValueError("resource log queries require an unrestricted scope")
        if set(arguments) != {"subscription", "resourceId", "query", "table", "hours"}:
            raise ValueError(
                "resource log query requires an explicit resource and query"
            )
        resource = validate_azure_arguments(
            RESOURCE_HEALTH_GET,
            {
                "subscription": arguments["subscription"],
                "resourceId": arguments["resourceId"],
            },
            scope,
        )
        query = arguments["query"]
        table = arguments["table"]
        hours = arguments["hours"]
        if query not in ("recent", "errors"):
            raise ValueError("resource log query must be recent or errors")
        if not isinstance(table, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]{0,127}", table
        ):
            raise ValueError("invalid log table")
        if type(hours) is not int or not 1 <= hours <= 720:
            raise ValueError("log query hours must be between 1 and 720")
        return {**resource, "query": query, "table": table, "hours": hours}
    if tool == SERVICE_GUIDE:
        if set(arguments) != {"service"} or not scope.is_satisfiable():
            raise ValueError("service guide requires one service and a valid scope")
        service = arguments["service"]
        if (
            not isinstance(service, str)
            or service != service.strip()
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,80}", service)
        ):
            raise ValueError("invalid service name")
        return {"service": service}
    if tool in {RESOURCE_HEALTH_GET, ACTIVITY_LOG_LIST}:
        expected = {"subscription", "resourceId"}
        if tool == ACTIVITY_LOG_LIST:
            expected.add("hours")
        if set(arguments) != expected:
            raise ValueError("resource operation requires an exact resource ID")
        subscription = validate_group_list(
            {"subscription": arguments["subscription"]}, scope
        )
        resource_id = arguments["resourceId"]
        if not isinstance(resource_id, str):
            raise ValueError("invalid resource ID")
        match = _ARM_RESOURCE_RE.fullmatch(resource_id)
        if (
            not match
            or match.group(1).casefold() != subscription
            or any(
                value in {".", ".."} or value.endswith(".")
                for value in match.groups()[1:]
            )
        ):
            raise ValueError("invalid or out-of-subscription resource ID")
        result: dict[str, Any] = {
            "subscription": subscription,
            "resourceId": resource_id,
        }
        if tool == ACTIVITY_LOG_LIST:
            hours = arguments["hours"]
            if type(hours) is not int or not 1 <= hours <= 720:
                raise ValueError("activity log hours must be between 1 and 720")
            result["hours"] = hours
        return result
    if tool not in {COMPUTE_VM_GET, DEPLOYMENT_STATUS, WEBAPP_GET, FUNCTIONAPP_GET}:
        raise ValueError("unsupported Azure MCP operation")
    name_key = {
        COMPUTE_VM_GET: "vm-name",
        DEPLOYMENT_STATUS: "deployment-name",
        WEBAPP_GET: "app",
        FUNCTIONAPP_GET: "function-app",
    }[tool]
    if set(arguments) != {"subscription", "resource-group", name_key}:
        raise ValueError(
            "resource lookup requires a subscription, resource group and name"
        )
    subscription = validate_group_list(
        {"subscription": arguments["subscription"]}, scope
    )
    result = {"subscription": subscription}
    for key in ("resource-group", name_key):
        value = arguments[key]
        if (
            not isinstance(value, str)
            or not re.fullmatch(r"[A-Za-z0-9_.()-]{1,90}", value)
            or value in {".", ".."}
            or value.endswith(".")
        ):
            raise ValueError(f"invalid {key}")
        result[key] = value
    return result


class AzureMcpProtocolError(RuntimeError):
    """The Azure MCP endpoint returned an invalid or unsuccessful response."""


class AzureMcpClient:
    """Call the Azure MCP gateway using an explicitly selected managed identity."""

    def __init__(self, *, url: str, audience: str, credential: Any) -> None:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "Azure MCP gateway URL must be an HTTPS URL without credentials or query"
            )
        if not re.fullmatch(
            r"api://[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
            audience,
        ):
            raise ValueError("Azure MCP audience must be an API application URI")
        self._url = url
        self._audience = audience
        self._credential = credential

    @classmethod
    def from_env(cls) -> AzureMcpClient | None:
        """Return the opt-in client, requiring an identity distinct from shared apps."""

        url = os.environ.get("AIOPS_AZURE_MCP_URL", "").strip()
        audience = os.environ.get("AIOPS_AZURE_MCP_AUDIENCE", "").strip()
        client_id = os.environ.get("AIOPS_AZURE_MCP_API_CLIENT_ID", "").strip()
        if not any((url, audience, client_id)):
            return None
        if not all((url, audience, client_id)):
            raise ValueError(
                "Azure MCP URL, audience, and API identity must all be configured"
            )
        try:
            identity = str(uuid.UUID(client_id))
        except ValueError as exc:
            raise ValueError("Azure MCP API identity must be a UUID") from exc
        if identity == os.environ.get("AZURE_CLIENT_ID", "").strip().casefold():
            raise ValueError(
                "Azure MCP API identity cannot be the shared apps identity"
            )
        from azure.identity import ManagedIdentityCredential

        return cls(
            url=url,
            audience=audience,
            credential=ManagedIdentityCredential(client_id=identity),
        )

    def group_list(
        self, subscription: str, *, timeout_seconds: float
    ) -> list[dict[str, str]]:
        """Return resource groups only from the explicitly requested subscription."""

        subscription = validate_group_list(
            {"subscription": subscription}, Scope.unrestricted()
        )
        data = self._call_tool(
            "group_list", {"subscription": subscription}, timeout_seconds
        )
        try:
            groups = data["results"]["groups"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed group data"
            ) from exc
        if not isinstance(groups, list):
            raise AzureMcpProtocolError("Azure MCP group_list failed")
        prefix = f"/subscriptions/{subscription}/resourcegroups/"
        validated: list[dict[str, str]] = []
        for group in groups:
            if not isinstance(group, dict) or any(
                not isinstance(group.get(key), str) or not group[key]
                for key in ("id", "name", "location")
            ):
                raise AzureMcpProtocolError("Azure MCP returned malformed group data")
            if group["id"].casefold() != (prefix + group["name"]).casefold():
                raise AzureMcpProtocolError(
                    "Azure MCP returned a group outside the subscription"
                )
            validated.append({key: group[key] for key in ("id", "name", "location")})
        return validated

    def compute_vm_get(
        self, arguments: Mapping[str, Any], *, timeout_seconds: float
    ) -> dict[str, Any]:
        """Return one VM only when its resource ID matches the exact request."""

        args = validate_azure_arguments(COMPUTE_VM_GET, arguments, Scope.unrestricted())
        data = self._call_tool("compute_vm_get", args, timeout_seconds)
        try:
            vm = data["results"]["Vm"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError("Azure MCP returned malformed VM data") from exc
        if not isinstance(vm, dict) or any(
            not isinstance(vm.get(key), str) or not vm[key]
            for key in ("id", "name", "location")
        ):
            raise AzureMcpProtocolError("Azure MCP returned malformed VM data")
        expected = (
            f"/subscriptions/{args['subscription']}/resourceGroups/"
            f"{args['resource-group']}/providers/Microsoft.Compute/"
            f"virtualMachines/{args['vm-name']}"
        )
        if (
            vm["id"].casefold() != expected.casefold()
            or vm["name"].casefold() != args["vm-name"].casefold()
        ):
            raise AzureMcpProtocolError("Azure MCP returned a VM outside the request")
        result: dict[str, Any] = {key: vm[key] for key in ("id", "name", "location")}
        for key in ("vmSize", "osType", "provisioningState"):
            value = vm.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise AzureMcpProtocolError("Azure MCP returned malformed VM data")
                result[key] = value
        zones = vm.get("zones")
        if zones is not None:
            if not isinstance(zones, list) or not all(
                isinstance(zone, str) for zone in zones
            ):
                raise AzureMcpProtocolError("Azure MCP returned malformed VM data")
            result["zones"] = zones
        return result

    def app_get(
        self, tool: str, arguments: Mapping[str, Any], *, timeout_seconds: float
    ) -> list[dict[str, Any]]:
        """Return at most one matching app using the pinned server's exact lookup."""

        if tool not in {WEBAPP_GET, FUNCTIONAPP_GET}:
            raise ValueError("unsupported app lookup")
        args = validate_azure_arguments(tool, arguments, Scope.unrestricted())
        data = self._call_tool(AZURE_MCP_TOOLS[tool], args, timeout_seconds)
        name_key, group_key, result_key = (
            ("app", "resourceGroup", "Webapps")
            if tool == WEBAPP_GET
            else ("function-app", "resourceGroupName", "functionApps")
        )
        try:
            apps = data["results"][result_key]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed app data"
            ) from exc
        if not isinstance(apps, list) or len(apps) > 1:
            raise AzureMcpProtocolError("Azure MCP returned malformed app data")
        validated = []
        for app in apps:
            if (
                not isinstance(app, dict)
                or not isinstance(app.get("name"), str)
                or app["name"].casefold() != args[name_key].casefold()
                or not isinstance(app.get(group_key), str)
                or app[group_key].casefold() != args["resource-group"].casefold()
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned an app outside the request"
                )
            fields = (
                (
                    "name",
                    "resourceGroup",
                    "type",
                    "location",
                    "kind",
                    "enabled",
                    "state",
                    "sku",
                )
                if tool == WEBAPP_GET
                else (
                    "name",
                    "resourceGroupName",
                    "location",
                    "appServicePlanName",
                    "status",
                )
            )
            result = {}
            for key in fields:
                value = app.get(key)
                if value is not None:
                    if not (
                        type(value) is bool
                        if key == "enabled"
                        else isinstance(value, str)
                    ):
                        raise AzureMcpProtocolError(
                            "Azure MCP returned malformed app data"
                        )
                    result[key] = value
            validated.append(result)
        return validated

    def resource_log_query(
        self, arguments: Mapping[str, Any], *, timeout_seconds: float
    ) -> list[dict[str, Any]]:
        """Query a bounded preset without treating workspace logs as resource-scoped."""

        args = validate_azure_arguments(
            RESOURCE_LOG_QUERY, arguments, Scope.unrestricted()
        )
        query = args["table"]
        if args["query"] == "errors":
            query += '\n| where Level == "ERROR"'
        query += f"\n| order by TimeGenerated desc\n| limit {_MAX_GROUPS + 1}"
        data = self._call_tool(
            "monitor_resource_log_query",
            {
                "subscription": args["subscription"],
                "resource-id": args["resourceId"],
                "query": query,
                "table": args["table"],
                "hours": args["hours"],
                "limit": _MAX_GROUPS + 1,
            },
            timeout_seconds,
        )
        rows = data.get("results")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise AzureMcpProtocolError("Azure MCP returned malformed log data")
        return rows

    def resource_health_get(
        self, arguments: Mapping[str, Any], *, timeout_seconds: float
    ) -> list[dict[str, str]]:
        """Return health statuses only for the explicitly requested ARM resource."""

        args = validate_azure_arguments(
            RESOURCE_HEALTH_GET, arguments, Scope.unrestricted()
        )
        data = self._call_tool(
            "resourcehealth_availability-status_get", args, timeout_seconds
        )
        try:
            statuses = data["results"]["statuses"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed resource health data"
            ) from exc
        if not isinstance(statuses, list):
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed resource health data"
            )
        expected = (
            args["resourceId"] + "/providers/Microsoft.ResourceHealth/"
            "availabilityStatuses/current"
        )
        validated: list[dict[str, str]] = []
        fields = (
            "resourceId",
            "availabilityState",
            "summary",
            "title",
            "occurredTime",
            "reportedTime",
            "reasonType",
        )
        for status in statuses:
            if (
                not isinstance(status, dict)
                or not isinstance(status.get("resourceId"), str)
                or status["resourceId"].casefold() != expected.casefold()
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned health data outside the request"
                )
            result = {}
            for key in fields:
                value = status.get(key)
                if value is not None:
                    if not isinstance(value, str):
                        raise AzureMcpProtocolError(
                            "Azure MCP returned malformed resource health data"
                        )
                    result[key] = value
            validated.append(result)
        return validated

    def advisor_summary(
        self, subscription: str, *, timeout_seconds: float
    ) -> dict[str, Any]:
        """Return a subscription-wide Advisor summary grouped by category."""

        subscription = validate_group_list(
            {"subscription": subscription}, Scope.unrestricted()
        )
        data = self._call_tool(
            "advisor_recommendation_summary",
            {"subscription": subscription, "group-by": "category"},
            timeout_seconds,
        )
        try:
            summary = data["results"]["summary"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed Advisor summary"
            ) from exc
        if (
            not isinstance(summary, dict)
            or summary.get("groupBy") != "category"
            or type(summary.get("totalRecommendations")) is not int
            or summary["totalRecommendations"] < 0
            or not isinstance(summary.get("groups"), list)
        ):
            raise AzureMcpProtocolError("Azure MCP returned malformed Advisor summary")
        groups = []
        for group in summary["groups"]:
            if (
                not isinstance(group, dict)
                or not isinstance(group.get("key"), str)
                or not isinstance(group.get("label"), str)
                or type(group.get("count")) is not int
                or group["count"] < 0
                or group["count"] > summary["totalRecommendations"]
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned malformed Advisor summary"
                )
            groups.append({key: group[key] for key in ("key", "label", "count")})
        return {
            "groupBy": "category",
            "totalRecommendations": summary["totalRecommendations"],
            "groups": groups,
        }

    def advisor_list(
        self, subscription: str, *, timeout_seconds: float
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return bounded recommendation details from one subscription."""

        subscription = validate_group_list(
            {"subscription": subscription}, Scope.unrestricted()
        )
        data = self._call_tool(
            "advisor_recommendation_list",
            {"subscription": subscription},
            timeout_seconds,
        )
        try:
            results = data["results"]
            recommendations = results["recommendations"]
            truncated = results["areResultsTruncated"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed Advisor recommendations"
            ) from exc
        if not isinstance(recommendations, list) or type(truncated) is not bool:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed Advisor recommendations"
            )
        validated = []
        for recommendation in recommendations:
            if (
                not isinstance(recommendation, dict)
                or not _id_in_subscription(recommendation.get("id"), subscription)
                or not isinstance(recommendation.get("name"), str)
                or not recommendation["name"]
                or not isinstance(recommendation.get("properties"), dict)
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned malformed or out-of-subscription recommendation"
                )
            properties = recommendation["properties"]
            metadata = properties.get("resourceMetadata")
            if not isinstance(metadata, dict) or not _id_in_subscription(
                metadata.get("resourceId"), subscription
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned a recommendation outside the subscription"
                )
            item: dict[str, Any] = {
                "id": recommendation["id"],
                "name": recommendation["name"],
                "resourceId": metadata["resourceId"],
            }
            for key in ("category", "impact", "createdTime", "lastUpdated"):
                value = properties.get(key)
                if value is not None:
                    if not isinstance(value, str):
                        raise AzureMcpProtocolError(
                            "Azure MCP returned malformed Advisor recommendations"
                        )
                    item[key] = value
            description = properties.get("shortDescription")
            if description is not None:
                if not isinstance(description, dict) or any(
                    value is not None and not isinstance(value, str)
                    for value in (
                        description.get("problem"),
                        description.get("solution"),
                    )
                ):
                    raise AzureMcpProtocolError(
                        "Azure MCP returned malformed Advisor recommendations"
                    )
                item["shortDescription"] = {
                    key: description[key]
                    for key in ("problem", "solution")
                    if description.get(key) is not None
                }
            validated.append(item)
        return validated, truncated

    def role_assignment_list(
        self, subscription: str, *, timeout_seconds: float
    ) -> tuple[list[dict[str, str]], bool]:
        """Return role assignments scoped to the requested subscription."""

        subscription = validate_group_list(
            {"subscription": subscription}, Scope.unrestricted()
        )
        data = self._call_tool(
            "role_assignment_list",
            {"subscription": subscription, "scope": f"/subscriptions/{subscription}"},
            timeout_seconds,
        )
        try:
            results = data["results"]
            assignments = results["assignments"]
            truncated = results["areResultsTruncated"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed role assignments"
            ) from exc
        if not isinstance(assignments, list) or type(truncated) is not bool:
            raise AzureMcpProtocolError("Azure MCP returned malformed role assignments")
        validated = []
        for assignment in assignments:
            if (
                not isinstance(assignment, dict)
                or not _id_in_subscription(assignment.get("scope"), subscription)
                or not _is_uuid(assignment.get("name"))
                or not _is_uuid(assignment.get("principalId"))
                or not isinstance(assignment.get("principalType"), str)
                or not isinstance(assignment.get("id"), str)
                or assignment["id"].casefold()
                != (
                    assignment["scope"]
                    + "/providers/Microsoft.Authorization/roleAssignments/"
                    + assignment["name"]
                ).casefold()
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned malformed or out-of-subscription role assignment"
                )
            definition = assignment.get("roleDefinitionId")
            if not isinstance(definition, str):
                raise AzureMcpProtocolError(
                    "Azure MCP returned malformed role assignment"
                )
            global_prefix = "/providers/microsoft.authorization/roledefinitions/"
            sub_prefix = f"/subscriptions/{subscription}".casefold() + global_prefix
            lowered = definition.casefold()
            prefix = (
                global_prefix
                if lowered.startswith(global_prefix)
                else sub_prefix
                if lowered.startswith(sub_prefix)
                else ""
            )
            if not prefix or not _is_uuid(definition[len(prefix) :]):
                raise AzureMcpProtocolError(
                    "Azure MCP returned a role definition outside the subscription"
                )
            validated.append(
                {
                    key: assignment[key]
                    for key in (
                        "id",
                        "name",
                        "scope",
                        "principalId",
                        "principalType",
                        "roleDefinitionId",
                    )
                }
            )
        return validated, truncated

    def health_events_list(
        self, subscription: str, *, timeout_seconds: float
    ) -> list[dict[str, Any]]:
        """Return service-health events explicitly attributed to one subscription."""

        subscription = validate_group_list(
            {"subscription": subscription}, Scope.unrestricted()
        )
        data = self._call_tool(
            "resourcehealth_health-events_list",
            {"subscription": subscription},
            timeout_seconds,
        )
        try:
            events = data["results"]["events"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed service health events"
            ) from exc
        if not isinstance(events, list):
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed service health events"
            )
        validated = []
        for event in events:
            if not isinstance(event, dict):
                raise AzureMcpProtocolError(
                    "Azure MCP returned malformed service health events"
                )
            affected = event.get("affectedSubscriptions")
            if (
                not isinstance(affected, list)
                or not all(isinstance(value, str) for value in affected)
                or not any(
                    value.casefold() in {subscription, f"/subscriptions/{subscription}"}
                    for value in affected
                )
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned a health event outside the subscription"
                )
            result: dict[str, Any] = {}
            for key in (
                "name",
                "trackingId",
                "title",
                "summary",
                "eventType",
                "status",
                "startTime",
                "endTime",
                "lastModified",
                "level",
                "category",
            ):
                value = event.get(key)
                if value is not None:
                    if not isinstance(value, str):
                        raise AzureMcpProtocolError(
                            "Azure MCP returned malformed service health events"
                        )
                    result[key] = value
            services = event.get("affectedServices")
            if services is not None:
                if not isinstance(services, list) or not all(
                    isinstance(value, str) for value in services
                ):
                    raise AzureMcpProtocolError(
                        "Azure MCP returned malformed service health events"
                    )
                result["affectedServices"] = services[:_MAX_GROUPS]
                result["servicesTruncated"] = len(services) > _MAX_GROUPS
            validated.append(result)
        return validated

    def activity_log_list(
        self, arguments: Mapping[str, Any], *, timeout_seconds: float
    ) -> list[dict[str, Any]]:
        """Return activity logs only for an explicitly selected resource."""

        args = validate_azure_arguments(
            ACTIVITY_LOG_LIST, arguments, Scope.unrestricted()
        )
        match = _ARM_RESOURCE_RE.fullmatch(args["resourceId"])
        if match is None:
            raise ValueError("invalid resource ID")
        data = self._call_tool(
            "monitor_activitylog_list",
            {
                "subscription": args["subscription"],
                "resource-group": match.group(2),
                "resource-name": match.group(5),
                "resource-type": f"{match.group(3)}/{match.group(4)}",
                "hours": args["hours"],
                "top": _MAX_GROUPS,
            },
            timeout_seconds,
        )
        try:
            logs = data["results"]["activityLogs"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed activity logs"
            ) from exc
        if not isinstance(logs, list):
            raise AzureMcpProtocolError("Azure MCP returned malformed activity logs")
        validated = []
        for log in logs:
            if (
                not isinstance(log, dict)
                or not isinstance(log.get("resourceId"), str)
                or log["resourceId"].casefold() != args["resourceId"].casefold()
                or not isinstance(log.get("subscriptionId"), str)
                or log["subscriptionId"].casefold() != args["subscription"]
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned an activity log outside the request"
                )
            result: dict[str, Any] = {
                "resourceId": log["resourceId"],
                "subscriptionId": log["subscriptionId"],
            }
            for key in (
                "caller",
                "description",
                "eventTimestamp",
                "level",
                "correlationId",
            ):
                value = log.get(key)
                if value is not None:
                    if not isinstance(value, str):
                        raise AzureMcpProtocolError(
                            "Azure MCP returned malformed activity logs"
                        )
                    result[key] = value
            for key in ("category", "operationName", "status", "subStatus"):
                value = log.get(key)
                if value is not None:
                    if not isinstance(value, dict) or any(
                        item is not None and not isinstance(item, str)
                        for item in (value.get("value"), value.get("localizedValue"))
                    ):
                        raise AzureMcpProtocolError(
                            "Azure MCP returned malformed activity logs"
                        )
                    result[key] = {
                        item: value[item]
                        for item in ("value", "localizedValue")
                        if value.get(item) is not None
                    }
            validated.append(result)
        return validated

    def service_guide(self, service: str, *, timeout_seconds: float) -> list[str]:
        """Return public Well-Architected guidance for one named Azure service."""

        args = validate_azure_arguments(
            SERVICE_GUIDE, {"service": service}, Scope.unrestricted()
        )
        data = self._call_tool(
            "wellarchitectedframework_serviceguide_get", args, timeout_seconds
        )
        results = data.get("results")
        if not isinstance(results, list) or not all(
            isinstance(value, str) for value in results
        ):
            raise AzureMcpProtocolError("Azure MCP returned malformed service guidance")
        return results

    def deployment_status(
        self, arguments: Mapping[str, Any], *, timeout_seconds: float
    ) -> dict[str, str]:
        """Return the status of one explicitly named resource-group deployment."""

        args = validate_azure_arguments(
            DEPLOYMENT_STATUS, arguments, Scope.unrestricted()
        )
        data = self._call_tool(
            "arm_get_deployment_status",
            {
                "request": {
                    "subscriptionId": args["subscription"],
                    "resourceGroupName": args["resource-group"],
                    "deploymentName": args["deployment-name"],
                }
            },
            timeout_seconds,
            arm=True,
        )
        expected = (
            f"/subscriptions/{args['subscription']}/resourceGroups/"
            f"{args['resource-group']}/providers/Microsoft.Resources/"
            f"deployments/{args['deployment-name']}"
        )
        properties = data.get("properties")
        if (
            not isinstance(data.get("id"), str)
            or data["id"].casefold() != expected.casefold()
            or not isinstance(data.get("name"), str)
            or data["name"].casefold() != args["deployment-name"].casefold()
            or not isinstance(data.get("type"), str)
            or data["type"].casefold() != "microsoft.resources/deployments"
            or not isinstance(properties, dict)
            or not isinstance(properties.get("provisioningState"), str)
        ):
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed or out-of-scope deployment status"
            )
        result = {
            "id": data["id"],
            "name": data["name"],
            "provisioningState": properties["provisioningState"],
        }
        for key in ("timestamp", "duration", "correlationId", "mode"):
            value = properties.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise AzureMcpProtocolError(
                        "Azure MCP returned malformed deployment status"
                    )
                result[key] = value
        return result

    def cost_summary(
        self, subscription: str, *, timeout_seconds: float
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return month-to-date pre-tax totals for one subscription."""

        subscription = validate_group_list(
            {"subscription": subscription}, Scope.unrestricted()
        )
        data = self._call_tool(
            "arm_query_costs",
            {
                "scope": f"/subscriptions/{subscription}",
                "timeframe": "MonthToDate",
                "granularity": "None",
                "metric": "PreTaxCost",
            },
            timeout_seconds,
            arm=True,
        )
        pattern = (
            rf"/?subscriptions/{re.escape(subscription)}/providers/"
            r"Microsoft\.CostManagement/query/[A-Za-z0-9._-]{1,128}"
        )
        properties = data.get("properties")
        if (
            not isinstance(data.get("id"), str)
            or not re.fullmatch(pattern, data["id"], flags=re.IGNORECASE)
            or data.get("type") != "Microsoft.CostManagement/query"
            or not isinstance(properties, dict)
            or properties.get("columns")
            != [
                {"name": "PreTaxCost", "type": "Number"},
                {"name": "Currency", "type": "String"},
            ]
            or not isinstance(properties.get("rows"), list)
            or (
                properties.get("nextLink") is not None
                and (
                    not isinstance(properties["nextLink"], str)
                    or not properties["nextLink"]
                )
            )
        ):
            raise AzureMcpProtocolError("Azure MCP returned malformed cost summary")
        totals = []
        for row in properties["rows"]:
            if (
                not isinstance(row, list)
                or len(row) != 2
                or type(row[0]) not in {int, float}
                or not -(10**30) <= row[0] <= 10**30
                or (isinstance(row[0], float) and not math.isfinite(row[0]))
                or not isinstance(row[1], str)
                or not re.fullmatch(r"[A-Z]{3}", row[1])
            ):
                raise AzureMcpProtocolError("Azure MCP returned malformed cost summary")
            totals.append({"preTaxCost": row[0], "currency": row[1]})
        return totals, bool(properties.get("nextLink"))

    def subscription_list(self, *, timeout_seconds: float) -> list[dict[str, Any]]:
        """Return subscription inventory from the shared Azure identity."""

        data = self._call_tool("subscription_list", {}, timeout_seconds)
        try:
            subscriptions = data["results"]["subscriptions"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed subscriptions"
            ) from exc
        if not isinstance(subscriptions, list):
            raise AzureMcpProtocolError("Azure MCP returned malformed subscriptions")
        validated = []
        for subscription in subscriptions:
            if (
                not isinstance(subscription, dict)
                or not _is_uuid(subscription.get("subscriptionId"))
                or not isinstance(subscription.get("displayName"), str)
                or not isinstance(subscription.get("state"), str)
                or type(subscription.get("isDefault")) is not bool
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned malformed subscriptions"
                )
            validated.append(
                {
                    key: subscription[key]
                    for key in ("subscriptionId", "displayName", "state", "isDefault")
                }
            )
        return validated

    def resource_graph_query(
        self, query: str, *, timeout_seconds: float
    ) -> tuple[list[dict[str, Any]], int, bool]:
        """Run one read-only Resource Graph query under an unrestricted grant."""

        args = validate_azure_arguments(
            RESOURCE_GRAPH_QUERY, {"query": query}, Scope.unrestricted()
        )
        data = self._call_tool(
            "arm_execute_query",
            {"query": args["query"], "options": {"$top": _MAX_GROUPS}},
            timeout_seconds,
            arm=True,
        )
        result = data.get("results")
        if (
            data.get("isSuccessful") is not True
            or data.get("executedQuery") != query
            or not isinstance(result, dict)
            or not isinstance(result.get("data"), list)
            or not all(isinstance(row, dict) for row in result["data"])
            or type(data.get("rowCount")) is not int
            or data["rowCount"] != len(result["data"])
            or type(data.get("totalRecords")) is not int
            or data["totalRecords"] < data["rowCount"]
            or type(data.get("resultTruncated")) is not bool
        ):
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed Resource Graph results"
            )
        return result["data"], data["totalRecords"], data["resultTruncated"]

    def policy_assignment_list(
        self, subscription: str, *, timeout_seconds: float
    ) -> list[dict[str, str]]:
        """Return effective policy assignments, including inherited scopes."""

        subscription = validate_group_list(
            {"subscription": subscription}, Scope.unrestricted()
        )
        data = self._call_tool(
            "policy_assignment_list",
            {"subscription": subscription, "scope": f"/subscriptions/{subscription}"},
            timeout_seconds,
        )
        try:
            assignments = data["results"]["assignments"]
        except (KeyError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed policy assignments"
            ) from exc
        if not isinstance(assignments, list):
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed policy assignments"
            )
        validated = []
        for assignment in assignments:
            if (
                not isinstance(assignment, dict)
                or not isinstance(assignment.get("scope"), str)
                or not assignment["scope"].startswith("/")
                or any(part in {".", ".."} for part in assignment["scope"].split("/"))
                or any(
                    marker in assignment["scope"]
                    for marker in ("?", "#", "%", "//", "\\")
                )
                or not isinstance(assignment.get("name"), str)
                or not re.fullmatch(r"[A-Za-z0-9_.()-]{1,128}", assignment["name"])
                or not isinstance(assignment.get("id"), str)
                or assignment["id"].casefold()
                != (
                    assignment["scope"].rstrip("/")
                    + "/providers/Microsoft.Authorization/policyAssignments/"
                    + assignment["name"]
                ).casefold()
            ):
                raise AzureMcpProtocolError(
                    "Azure MCP returned malformed policy assignment"
                )
            item = {key: assignment[key] for key in ("id", "name", "scope")}
            for key in ("displayName", "enforcementMode", "policyDefinitionId"):
                value = assignment.get(key)
                if value is not None:
                    if not isinstance(value, str):
                        raise AzureMcpProtocolError(
                            "Azure MCP returned malformed policy assignment"
                        )
                    item[key] = value
            validated.append(item)
        return validated

    def _call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
        *,
        arm: bool = False,
    ) -> dict[str, Any]:
        if timeout_seconds <= 0:
            raise TimeoutError("Azure MCP request exceeded its time budget")
        deadline = time.monotonic() + timeout_seconds
        token_future = _TOKEN_EXECUTOR.submit(
            self._credential.get_token, self._audience + "/.default"
        )
        try:
            token = token_future.result(
                timeout=max(0.0, deadline - time.monotonic())
            ).token
        except FutureTimeoutError as exc:
            token_future.cancel()
            raise TimeoutError(
                "Azure MCP token request exceeded its time budget"
            ) from exc
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        with httpx.Client(follow_redirects=False) as client:

            def post(payload: dict[str, Any]) -> tuple[int, Any]:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Azure MCP request exceeded its time budget")
                with client.stream(
                    "POST", self._url, json=payload, headers=headers, timeout=remaining
                ) as response:
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_bytes():
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                "Azure MCP request exceeded its time budget"
                            )
                        size += len(chunk)
                        if size > _MAX_RESPONSE_BYTES:
                            raise AzureMcpProtocolError(
                                "Azure MCP response exceeded its size limit"
                            )
                        chunks.append(chunk)
                raw = b"".join(chunks)
                if not raw:
                    return response.status_code, None
                try:
                    return response.status_code, json.loads(raw)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise AzureMcpProtocolError(
                        "Azure MCP returned invalid JSON"
                    ) from exc

            call = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": name,
                    "arguments": arguments,
                },
            }
            status, payload = post(call)
            if status == 503 and payload == {
                "error": "bridge error: Azure MCP child is not initialized; client must reinitialize"
            }:
                status, initialized = post(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": _PROTOCOL,
                            "capabilities": {},
                            "clientInfo": {"name": "aiops-api", "version": "1"},
                        },
                    }
                )
                protocol = self._result(status, initialized, 2).get("protocolVersion")
                if protocol not in {_PROTOCOL, "2024-11-05", "2025-03-26"}:
                    raise AzureMcpProtocolError(
                        "Azure MCP negotiated an unsupported protocol"
                    )
                status, notification = post(
                    {"jsonrpc": "2.0", "method": "notifications/initialized"}
                )
                if status not in {200, 202, 204} or notification is not None:
                    raise AzureMcpProtocolError("Azure MCP initialization failed")
                status, payload = post(call)
        result = self._result(status, payload, 1)
        if result.get("isError", False) is not False:
            raise AzureMcpProtocolError("Azure MCP tool call failed")
        content = result.get("content")
        if (
            not isinstance(content, list)
            or len(content) != 1
            or not isinstance(content[0], dict)
        ):
            raise AzureMcpProtocolError("Azure MCP returned malformed tool data")
        if content[0].get("type") != "text" or not isinstance(
            content[0].get("text"), str
        ):
            raise AzureMcpProtocolError("Azure MCP returned malformed tool data")
        try:
            data = json.loads(content[0]["text"])
        except (ValueError, TypeError) as exc:
            raise AzureMcpProtocolError(
                "Azure MCP returned malformed tool data"
            ) from exc
        if not isinstance(data, dict) or (
            result.get("resultType") != "complete" if arm else data.get("status") != 200
        ):
            raise AzureMcpProtocolError("Azure MCP tool call failed")
        return data

    @staticmethod
    def _result(status: int, payload: Any, request_id: int) -> dict[str, Any]:
        if (
            status != 200
            or not isinstance(payload, dict)
            or payload.get("jsonrpc") != "2.0"
            or type(payload.get("id")) is not int
            or payload["id"] != request_id
            or "error" in payload
            or not isinstance(payload.get("result"), dict)
        ):
            raise AzureMcpProtocolError("Azure MCP returned an invalid response")
        return payload["result"]


def execute_group_list(
    *,
    arguments: Mapping[str, Any],
    scope: Scope,
    specialist_id: str,
    principal: Principal | None,
    principal_subject: str,
    context: Any,
    timeout_seconds: float,
) -> ToolResult:
    """Authorize one group-list call before obtaining a provider or doing I/O."""

    return execute_azure_tool(
        tool=GROUP_LIST,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist_id,
        principal=principal,
        principal_subject=principal_subject,
        context=context,
        timeout_seconds=timeout_seconds,
    )


def execute_azure_tool(
    *,
    tool: str,
    arguments: Mapping[str, Any],
    scope: Scope,
    specialist_id: str,
    principal: Principal | None,
    principal_subject: str,
    context: Any,
    timeout_seconds: float,
) -> ToolResult:
    """Authorize a bounded Azure call before resolving its provider or doing I/O."""

    try:
        validated = validate_azure_arguments(tool, arguments, scope)
        subscription = validated.get("subscription")
        specialist = load_specialist_manifest().require(specialist_id)
        if AZURE_MCP_TOOLS[tool] not in specialist.azure_mcp_tools:
            raise ValueError("Azure tool is not granted to this specialist")
        if principal is None or principal.subject != principal_subject:
            raise ValueError("authenticated principal is required")
        if principal.mcp_specialist_id() not in {None, specialist_id}:
            raise ValueError("principal is bound to another specialist")
        selected_scope = (
            scope
            if tool
            in {
                SERVICE_GUIDE,
                SUBSCRIPTION_LIST,
                RESOURCE_GRAPH_QUERY,
                POLICY_ASSIGNMENT_LIST,
                RESOURCE_LOG_QUERY,
            }
            else Scope({"subscription": [subscription]})
        )
        authorized = context.authorizer.effective_scope(
            principal, "read", selected_scope
        )
        if authorized != selected_scope:
            raise ValueError("subscription is outside the principal's grant")
    except (ApiError, ValueError, TypeError, AttributeError):
        return ToolResult(
            status=STATUS_DENIED, warning="Azure MCP call is not authorized"
        )
    provider = getattr(context, "azure_mcp_provider", None)
    if not callable(provider):
        return ToolResult(
            status=STATUS_UNAVAILABLE, warning="Azure MCP is not configured"
        )
    try:
        client = provider()
        if client is None:
            return ToolResult(
                status=STATUS_UNAVAILABLE, warning="Azure MCP is not configured"
            )
        if tool == GROUP_LIST:
            groups = client.group_list(subscription, timeout_seconds=timeout_seconds)
            data = {"groups": groups[:_MAX_GROUPS]}
            status = STATUS_OK if groups else STATUS_EMPTY
            warning = (
                f"Agent result bound {_MAX_GROUPS}: showing {_MAX_GROUPS} of {len(groups)}."
                if len(groups) > _MAX_GROUPS
                else ""
            )
        elif tool == COMPUTE_VM_GET:
            data = {
                "vm": client.compute_vm_get(validated, timeout_seconds=timeout_seconds)
            }
            status = STATUS_OK
            warning = ""
        elif tool == RESOURCE_HEALTH_GET:
            statuses = client.resource_health_get(
                validated, timeout_seconds=timeout_seconds
            )
            data = {"statuses": statuses[:_MAX_GROUPS]}
            status = STATUS_OK if statuses else STATUS_EMPTY
            warning = (
                f"Agent result bound {_MAX_GROUPS}: showing {_MAX_GROUPS} of {len(statuses)}."
                if len(statuses) > _MAX_GROUPS
                else ""
            )
        elif tool == ADVISOR_SUMMARY:
            summary = client.advisor_summary(
                subscription, timeout_seconds=timeout_seconds
            )
            groups = summary["groups"]
            incomplete = (
                len(groups) > _MAX_GROUPS
                or sum(group["count"] for group in groups)
                != summary["totalRecommendations"]
            )
            data = {
                "summary": {
                    **summary,
                    "groups": groups[:_MAX_GROUPS],
                    "incomplete": incomplete,
                }
            }
            status = STATUS_OK
            warning = "Advisor category summary is incomplete." if incomplete else ""
        elif tool == ADVISOR_LIST:
            recommendations, provider_truncated = client.advisor_list(
                subscription, timeout_seconds=timeout_seconds
            )
            truncated = provider_truncated or len(recommendations) > _MAX_GROUPS
            data = {
                "recommendations": recommendations[:_MAX_GROUPS],
                "truncated": truncated,
            }
            status = (
                STATUS_OK
                if recommendations
                else STATUS_UNAVAILABLE
                if truncated
                else STATUS_EMPTY
            )
            warning = "Advisor recommendations are truncated." if truncated else ""
        elif tool == ROLE_ASSIGNMENT_LIST:
            assignments, provider_truncated = client.role_assignment_list(
                subscription, timeout_seconds=timeout_seconds
            )
            truncated = provider_truncated or len(assignments) > _MAX_GROUPS
            data = {"assignments": assignments[:_MAX_GROUPS], "truncated": truncated}
            status = (
                STATUS_OK
                if assignments
                else STATUS_UNAVAILABLE
                if truncated
                else STATUS_EMPTY
            )
            warning = "Role assignments are truncated." if truncated else ""
        elif tool == HEALTH_EVENTS_LIST:
            events = client.health_events_list(
                subscription, timeout_seconds=timeout_seconds
            )
            truncated = len(events) > _MAX_GROUPS or any(
                event.get("servicesTruncated", False) for event in events
            )
            data = {"events": events[:_MAX_GROUPS], "truncated": truncated}
            status = STATUS_OK if events else STATUS_EMPTY
            warning = "Service health events are truncated." if truncated else ""
        elif tool == ACTIVITY_LOG_LIST:
            logs = client.activity_log_list(validated, timeout_seconds=timeout_seconds)
            possibly_truncated = len(logs) >= _MAX_GROUPS
            data = {
                "activityLogs": logs[:_MAX_GROUPS],
                "possiblyTruncated": possibly_truncated,
            }
            status = STATUS_OK if logs else STATUS_EMPTY
            warning = "Activity logs may be truncated." if possibly_truncated else ""
        elif tool == SERVICE_GUIDE:
            guides = client.service_guide(
                validated["service"], timeout_seconds=timeout_seconds
            )
            truncated = len(guides) > _MAX_GROUPS or any(
                len(guide) > _MAX_GUIDE_CHARS for guide in guides
            )
            data = {
                "guidance": [
                    guide[:_MAX_GUIDE_CHARS] for guide in guides[:_MAX_GROUPS]
                ],
                "truncated": truncated,
            }
            status = STATUS_OK if guides else STATUS_EMPTY
            warning = "Service guidance is truncated." if truncated else ""
        elif tool == DEPLOYMENT_STATUS:
            data = {
                "deployment": client.deployment_status(
                    validated, timeout_seconds=timeout_seconds
                )
            }
            status = STATUS_OK
            warning = ""
        elif tool == COST_SUMMARY:
            totals, provider_truncated = client.cost_summary(
                subscription, timeout_seconds=timeout_seconds
            )
            truncated = provider_truncated or len(totals) > _MAX_GROUPS
            data = {
                "timeframe": "MonthToDate",
                "metric": "PreTaxCost",
                "totals": totals[:_MAX_GROUPS],
                "truncated": truncated,
            }
            status = (
                STATUS_OK
                if totals
                else STATUS_UNAVAILABLE
                if truncated
                else STATUS_EMPTY
            )
            warning = "Cost summary is truncated." if truncated else ""
        elif tool == SUBSCRIPTION_LIST:
            subscriptions = client.subscription_list(timeout_seconds=timeout_seconds)
            truncated = len(subscriptions) > _MAX_GROUPS
            data = {
                "subscriptions": subscriptions[:_MAX_GROUPS],
                "truncated": truncated,
            }
            status = STATUS_OK if subscriptions else STATUS_EMPTY
            warning = "Subscription inventory is truncated." if truncated else ""
        elif tool == RESOURCE_GRAPH_QUERY:
            rows, total, provider_truncated = client.resource_graph_query(
                validated["query"], timeout_seconds=timeout_seconds
            )
            truncated = (
                provider_truncated or len(rows) > _MAX_GROUPS or total > len(rows)
            )
            data = {
                "rows": rows[:_MAX_GROUPS],
                "totalRecords": total,
                "truncated": truncated,
            }
            status = (
                STATUS_OK if rows else STATUS_UNAVAILABLE if truncated else STATUS_EMPTY
            )
            warning = "Resource Graph results are truncated." if truncated else ""
        elif tool == POLICY_ASSIGNMENT_LIST:
            assignments = client.policy_assignment_list(
                subscription, timeout_seconds=timeout_seconds
            )
            truncated = len(assignments) > _MAX_GROUPS
            data = {
                "assignments": assignments[:_MAX_GROUPS],
                "truncated": truncated,
            }
            status = STATUS_OK if assignments else STATUS_EMPTY
            warning = "Policy assignments are truncated." if truncated else ""
        elif tool in {WEBAPP_GET, FUNCTIONAPP_GET}:
            apps = client.app_get(tool, validated, timeout_seconds=timeout_seconds)
            data = {"apps": apps}
            status = STATUS_OK if apps else STATUS_EMPTY
            warning = ""
        elif tool == RESOURCE_LOG_QUERY:
            rows = client.resource_log_query(validated, timeout_seconds=timeout_seconds)
            truncated = len(rows) > _MAX_GROUPS
            data = {"logs": rows[:_MAX_GROUPS], "truncated": truncated}
            status = STATUS_OK if rows else STATUS_EMPTY
            warning = "Log query results are truncated." if truncated else ""
        else:
            raise RuntimeError("Azure MCP operation has no executor")
    except (
        AzureError,
        httpx.HTTPError,
        TimeoutError,
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:
        _LOGGER.warning(
            "azure_mcp_call_failed tool=%s error=%s", tool, type(exc).__name__
        )
        return ToolResult(
            status=STATUS_UNAVAILABLE, warning="Azure MCP operation is unavailable"
        )
    evidence = Evidence(
        source_engine="azure-mcp",
        source_table=AZURE_MCP_TOOLS[tool],
        timestamp=datetime.now(UTC).isoformat(),
    )
    return ToolResult(
        status=status,
        data=data,
        evidence=(evidence,),
        warning=warning,
    )
