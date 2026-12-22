from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from time import monotonic

from onboarding.query_contract import QuerySpec

MONITOR_LINEAGE_NAME = "monitor_alert_lineage"
MONITOR_LINEAGE_VERSION = "arg-monitor-alert-lineage-v1"
MONITOR_LINEAGE_PAGE_SIZE = 21
_SUBSCRIPTION_ID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
_ARM_COMPONENT = r"[a-z0-9_][a-z0-9_.-]*"
_ARM_RESOURCE = re.compile(
    rf"/subscriptions/({_SUBSCRIPTION_ID})(?:/resourcegroups/{_ARM_COMPONENT})?"
    rf"/providers/{_ARM_COMPONENT}(?:/{_ARM_COMPONENT}/{_ARM_COMPONENT})+",
    re.ASCII | re.IGNORECASE,
)


@dataclass(frozen=True, kw_only=True)
class MonitorAlertLineageSpec(QuerySpec):
    """Fixed query and the exact source binding from which it was built."""

    resource_id: str
    since: datetime
    until: datetime

    @property
    def subscription_id(self) -> str:
        return self.resource_id.split("/")[2]


@dataclass(frozen=True, kw_only=True)
class MonitorLineageSourceBinding:
    """Fixed scope of the configured connection publisher, not permission to send."""

    root: Path
    connection_id: str
    tenant_id: str
    subscription_id: str


@dataclass(frozen=True)
class MonitorLineageSendPermit:
    """One exact private request, issued inside the admitted publisher run."""

    binding: MonitorLineageSourceBinding
    spec: MonitorAlertLineageSpec
    run_id: str
    deadline: float
    assert_lease_held: Callable[[], None] = field(repr=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)
    _used: bool = field(default=False, init=False, compare=False)
    _revoked: bool = field(default=False, init=False, compare=False)

    def assert_available(self) -> None:
        with self._lock:
            self._assert_unused()
            self._remaining()

    def authorize_send(self) -> float:
        """Commit the one-shot handoff; revocation cannot cancel a started request."""
        with self._lock:
            self._assert_unused()
            self._remaining()
            self.assert_lease_held()
            remaining = self._remaining()
            object.__setattr__(self, "_used", True)
            return remaining

    def remaining_time(self) -> float:
        with self._lock:
            return self._remaining()

    def assert_response_current(self) -> None:
        with self._lock:
            self._remaining()
            if not self._used:
                raise PermissionError("Monitor request was not authorized")
            self.assert_lease_held()
            self._remaining()

    def revoke(self) -> None:
        with self._lock:
            object.__setattr__(self, "_revoked", True)

    def _assert_unused(self) -> None:
        if self._used or not self.run_id:
            raise PermissionError("Monitor request is not authorized")

    def _remaining(self) -> float:
        remaining = self.deadline - monotonic()
        if self._revoked or not math.isfinite(remaining) or remaining <= 0:
            raise TimeoutError("Monitor request is no longer current")
        return remaining


def is_monitor_lineage_spec(spec: QuerySpec) -> bool:
    """Reserve each contract discriminator independently of scope routing."""
    return (
        isinstance(spec, MonitorAlertLineageSpec)
        or getattr(spec, "name", None) == MONITOR_LINEAGE_NAME
        or getattr(spec, "source_family", None) == MONITOR_LINEAGE_NAME
        or getattr(spec, "version", None) == MONITOR_LINEAGE_VERSION
    )


def monitor_alert_lineage_query(
    resource_id: str, since: datetime, until: datetime,
) -> MonitorAlertLineageSpec:
    """Build the only allowed one-page query from an exact ARM resource."""
    if not isinstance(resource_id, str) or not _ARM_RESOURCE.fullmatch(resource_id):
        raise ValueError("Monitor lineage requires an exact ARM resource.")
    if any(not isinstance(value, datetime) or value.utcoffset() is None for value in (since, until)):
        raise ValueError("Monitor lineage requires zoned bounds.")
    since, until = since.astimezone(UTC), until.astimezone(UTC)
    if not timedelta(0) <= until - since <= timedelta(hours=24):
        raise ValueError("Monitor lineage interval is invalid.")
    target = resource_id.casefold()
    start, end = (dt.isoformat().replace("+00:00", "Z") for dt in (since, until))
    return MonitorAlertLineageSpec(
        name=MONITOR_LINEAGE_NAME,
        table="AlertsManagementResources",
        query=(
            "AlertsManagementResources "
            "| where type =~ 'microsoft.alertsmanagement/alerts' "
            "| extend essentials=properties.essentials "
            f"| where tostring(essentials.targetResource) =~ '{target}' "
            f"| where todatetime(essentials.startDateTime) >= datetime({start}) "
            f"and todatetime(essentials.startDateTime) <= datetime({end}) "
            "| project id, type, tenantId, subscriptionId, properties=bag_pack('essentials', "
            "bag_pack('targetResource', tostring(essentials.targetResource), "
            "'targetResourceId', tostring(essentials.targetResourceId), "
            "'startDateTime', tostring(essentials.startDateTime), "
            "'alertState', iff(tostring(essentials.alertState) in~ ('New','Acknowledged','Closed'), "
            "tostring(essentials.alertState), ''), "
            "'severity', iff(tostring(essentials.severity) in~ ('Sev0','Sev1','Sev2','Sev3','Sev4'), "
            f"tostring(essentials.severity), ''))) | order by id asc | take {MONITOR_LINEAGE_PAGE_SIZE}"
        ),
        incremental=False,
        version=MONITOR_LINEAGE_VERSION,
        source_family=MONITOR_LINEAGE_NAME,
        resource_id=target,
        since=since,
        until=until,
    )


def inventory_workspace_query() -> QuerySpec:
    """Return the server-owned workspace discovery query used by ingestion."""
    return QuerySpec(
        "inventory_log_analytics_workspaces",
        "Resources",
        (
            "Resources "
            "| where type =~ 'microsoft.operationalinsights/workspaces' "
            "| project id, name, subscriptionId, resourceGroup, "
            "workspaceId=tostring(properties.customerId) "
            "| order by id asc"
        ),
        False,
        source_family="log_analytics_workspace_discovery",
        version="inventory-law-workspaces-v1",
    )


class QueryCatalog:
    """Versioned ARG queries for the first operational-context slice."""

    def __init__(self, overlap_minutes: int = 10) -> None:
        self.overlap = timedelta(minutes=overlap_minutes)

    def build(
        self, since: datetime | None, *, include_management_groups: bool = False
    ) -> list[QuerySpec]:
        if since is None:
            change_filter = "properties.changeAttributes.timestamp >= ago(7d)"
        else:
            lower_bound = since.astimezone(UTC) - self.overlap
            stamp = lower_bound.replace(microsecond=0).isoformat().replace("+00:00", "Z")
            change_filter = f"properties.changeAttributes.timestamp > datetime({stamp})"

        # Azure Resource Graph pages via $skipToken require a deterministic
        # sort key -- an unordered result set can shift between page
        # fetches and yield the same row on two pages (or skip one), which
        # is exactly what tripped the "Duplicate source partition row"
        # validation once query volume crossed one page (page_size=1000).
        # Every paginated query below must end in a stable `order by`.
        projection = (
            "project id, name, type, tenantId, subscriptionId, resourceGroup, "
            "location, tags, properties | order by id asc"
        )
        specs = [
            QuerySpec("resources", "Resources", f"Resources | {projection}", False),
            QuerySpec(
                "resource_containers",
                "ResourceContainers",
                "ResourceContainers "
                "| where type in~ ('microsoft.resources/subscriptions', "
                "'microsoft.resources/subscriptions/resourcegroups') "
                f"| {projection}",
                False,
            ),

            QuerySpec(
                "resource_changes",
                "ResourceChanges",
                f"resourcechanges | where {change_filter} | {projection}",
                True,
            ),
            QuerySpec(
                "service_health",
                "HealthResources",
                "HealthResources | project id, name, type, subscriptionId, properties | order by id asc",
                False,
            ),
            QuerySpec(
                "defender",
                "SecurityResources",
                "SecurityResources | where type startswith 'microsoft.security/' "
                "| where type !in~ ("
                "'microsoft.security/assessments', "
                "'microsoft.security/assessments/subassessments', "
                "'microsoft.security/locations/alerts', "
                "'microsoft.security/attackpaths', "
                "'microsoft.security/securescores', "
                "'microsoft.security/securescores/securescorecontrols') "
                "| extend resourceId=tostring(properties.resourceDetails.Id) "
                "| project id, name, type, subscriptionId, resourceId, properties "
                "| order by id asc",
                False,
            ),
            QuerySpec(
                "policy",
                "PolicyResources",
                "PolicyResources "
                "| extend resourceId=tostring(properties.resourceId) "
                "| project id, name, type, subscriptionId, resourceId, properties "
                "| order by id asc",
                False,
            ),
            QuerySpec(
                "defender_assessments",
                "SecurityResources",
                "SecurityResources "
                "| where type =~ 'microsoft.security/assessments' "
                # NOTE: microsoft.security/assessments has no top-level
                # `resourceId` column in Resource Graph -- projecting it makes
                # the whole query fail with Operator_FailedToResolveEntity,
                # which silently starved this dataset. The equivalent value
                # lives at properties.resourceDetails.Id and is extracted by
                # onboarding.defender_normalize._target_resource_id.
                "| project id, name, type, tenantId, subscriptionId, resourceGroup, "
                "location, properties | order by id asc",
                False,
                source_family="defender_recommendation",
                semantic_families=("defender_recommendation", "defender_image"),
            ),
            QuerySpec(
                "defender_subassessments",
                "SecurityResources",
                "SecurityResources "
                "| where type =~ 'microsoft.security/assessments/subassessments' "
                # Same missing-column issue as defender_assessments above.
                "| project id, name, type, tenantId, subscriptionId, resourceGroup, "
                "location, properties | order by id asc",
                False,
                source_family="defender_subassessment",
                semantic_families=("defender_subassessment", "defender_image"),
            ),
            QuerySpec(
                "defender_alerts",
                "SecurityResources",
                "SecurityResources "
                "| where type =~ 'microsoft.security/locations/alerts' "
                "| project id, name, type, tenantId, subscriptionId, resourceGroup, location, properties "
                "| order by id asc",
                False,
                source_family="defender_alert",
            ),
            QuerySpec(
                "defender_attack_paths",
                "SecurityResources",
                "SecurityResources "
                "| where type =~ 'microsoft.security/attackpaths' "
                "| project id, name, type, tenantId, subscriptionId, resourceGroup, location, properties "
                "| order by id asc",
                False,
                source_family="defender_attack_path",
            ),
            QuerySpec(
                "defender_secure_scores",
                "SecurityResources",
                "SecurityResources "
                "| where type =~ 'microsoft.security/securescores' "
                "| project id, name, type, tenantId, subscriptionId, resourceGroup, location, properties "
                "| order by id asc",
                False,
                source_family="defender_posture",
            ),
            QuerySpec(
                "defender_secure_score_controls",
                "SecurityResources",
                "SecurityResources "
                "| where type =~ 'microsoft.security/securescores/securescorecontrols' "
                "| project id, name, type, tenantId, subscriptionId, resourceGroup, location, properties "
                "| order by id asc",
                False,
                source_family="defender_posture",
            ),
            QuerySpec(
                "patch_assessments",
                "PatchAssessmentResources",
                "patchassessmentresources "
                "| where type !endswith '/softwarepatches' "
                f"| {projection}",
                False,
                source_family="azure_update_manager_assessment",
            ),
            QuerySpec(
                "patch_assessment_details",
                "PatchAssessmentResources",
                "patchassessmentresources "
                "| where type endswith '/softwarepatches' "
                f"| {projection}",
                False,
                source_family="azure_update_manager_missing",
            ),
            QuerySpec(
                "patch_installations",
                "PatchInstallationResources",
                "patchinstallationresources "
                "| where type endswith '/softwarepatches' "
                f"| {projection}",
                False,
                source_family="azure_update_manager_installation",
            ),
            QuerySpec(
                "advisor_recommendations",
                "AdvisorRecommendations",
                "advisorresources "
                "| where type =~ 'microsoft.advisor/recommendations' "
                f"| {projection}",
                False,
            ),
            *_identity_specs(projection),
            *_network_specs(projection),
        ]
        if include_management_groups:
            specs.insert(
                2,
                QuerySpec(
                    "management_groups",
                    "ResourceContainers",
                    "ResourceContainers "
                    "| where type =~ 'microsoft.management/managementgroups' "
                    f"| {projection}",
                    False,
                    "management_groups",
                ),
            )
        return specs


#: ARM resource types fetched for network topology, grouped by payload key.
#: Each key becomes a ``NormalizedGraph`` entity family in ``normalize.py``.
NETWORK_RESOURCE_TYPES: dict[str, tuple[str, ...]] = {
    "network_vnets": ("microsoft.network/virtualnetworks",),
    "network_security_groups": ("microsoft.network/networksecuritygroups",),
    "network_route_tables": ("microsoft.network/routetables",),
    "network_interfaces": ("microsoft.network/networkinterfaces",),
    "network_firewalls": ("microsoft.network/azurefirewalls",),
    "network_firewall_policies": (
        "microsoft.network/firewallpolicies",
        "microsoft.network/firewallpolicies/rulecollectiongroups",
    ),
    "network_private_endpoints": (
        "microsoft.network/privateendpoints",
        "microsoft.network/privateendpoints/privatednszonegroups",
    ),
    "network_private_dns_zones": (
        "microsoft.network/privatednszones",
        "microsoft.network/privatednszones/virtualnetworklinks",
    ),
    "network_gateways": (
        "microsoft.network/virtualnetworkgateways",
        "microsoft.network/expressroutegateways",
        "microsoft.network/expressroutecircuits",
        "microsoft.network/natgateways",
        "microsoft.network/bastionhosts",
        "microsoft.network/dnsresolvers",
        "microsoft.network/vpngateways",
    ),
    "network_load_balancers": (
        "microsoft.network/loadbalancers",
        "microsoft.network/applicationgateways",
    ),
}


def _identity_specs(projection: str) -> list[QuerySpec]:
    """Role assignments, definitions, and managed identities.

    These come from the ``authorizationresources`` and ``Resources`` tables,
    which the same Reader-scoped service principal can already read -- no
    extra Graph API permission is required, so identity governance works for
    exactly the subscriptions a connection is onboarded for and no others.

    Split per family for the same reason as the network specs: a throttle on
    one table must not blank the whole identity picture. An estate with an
    unreadable role-assignment table is reported as partial, never as an
    estate with no privileged access.
    """
    return [
        QuerySpec(
            "role_assignments",
            "AuthorizationResources",
            "authorizationresources "
            "| where type =~ 'microsoft.authorization/roleassignments' "
            f"| {projection}",
            False,
        ),
        QuerySpec(
            "role_definitions",
            "AuthorizationResources",
            "authorizationresources "
            "| where type =~ 'microsoft.authorization/roledefinitions' "
            f"| {projection}",
            False,
        ),
        QuerySpec(
            "managed_identities",
            "Resources",
            "Resources "
            "| where type =~ 'microsoft.managedidentity/userassignedidentities' "
            f"| {projection}",
            False,
        ),
    ]


def _network_specs(projection: str) -> list[QuerySpec]:
    """One ARG query per network family.

    Split by family rather than issued as a single broad query so that a
    failure or throttle on one resource type does not blank the entire
    topology — a partially observed estate is reported as partial, never as
    an estate with no firewall.
    """
    specs: list[QuerySpec] = []
    for name, resource_types in NETWORK_RESOURCE_TYPES.items():
        types = ", ".join(f"'{value}'" for value in resource_types)
        specs.append(
            QuerySpec(
                name,
                "Resources",
                f"Resources | where type in~ ({types}) | {projection}",
                False,
            )
        )
    return specs


