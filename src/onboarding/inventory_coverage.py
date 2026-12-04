"""Generation-bound coverage proofs for ontology inventory inputs."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionSuccess,
    QueryExecutionReceipt,
)
from intelligence.vulnerability.normalization import normalize_aum_row

from .arg_partitioning import (
    HASH_PARTITION_ALGORITHM,
    HASH_PARTITION_COUNTS,
    hash_partition_index,
)
from .arg_query_execution import ARG_QUERY_EXECUTION_VERSION
from .defender_normalize import (
    is_container_image_assessment,
    normalize_assessment,
    normalize_secure_score,
    normalize_vulnerability_subassessments,
)
from .network_normalize import private_dns_link_target
from .query_catalog import QueryCatalog, inventory_workspace_query
from .query_contract import QuerySpec

INVENTORY_COVERAGE_VERSION = "ontology-inventory-coverage/v1"
MAX_INVENTORY_AGE = timedelta(hours=24)


class InventoryCoverageError(RuntimeError):
    """Inventory inputs do not prove a safe replacement graph."""

    def __init__(
        self,
        message: str,
        *,
        retry_not_before: datetime | None = None,
        retry_delay_invalid: bool = False,
    ) -> None:
        super().__init__(message)
        self.retry_not_before = retry_not_before
        self.retry_delay_invalid = retry_delay_invalid


def validate_resource_change_acquisition(
    outcome: object,
    *,
    spec: QuerySpec,
    connection_id: str,
    tenant_id: str,
    subscription_id: str,
    now: datetime,
) -> list[dict[str, str]]:
    """Validate independent ARG change evidence and return its watermark candidates."""
    if not isinstance(outcome, AcquisitionSuccess):
        raise InventoryCoverageError("change_query_unavailable")
    paging = outcome.paging
    subscription = _identity(subscription_id)
    if (
        not subscription
        or not _identity(connection_id)
        or not _identity(tenant_id)
        or spec.name != "resource_changes"
        or outcome.query_name != spec.name
        or outcome.source_family != (spec.source_family or spec.name)
        or _identity(outcome.connection_id) != _identity(connection_id)
        or _scope(list(outcome.scope)) != [subscription]
        or paging.provider_count_conflict
        or not paging.complete
        or not paging.provider_verified
        or paging.pages_fetched > paging.max_pages
        or paging.row_count > paging.pages_fetched * paging.page_size
        or paging.row_count != len(outcome.rows)
        or outcome.sequence != f"{spec.version}:{paging.pages_fetched}:{paging.row_count}"
    ):
        raise InventoryCoverageError("change_query_coverage_unproved")
    current = _aware(now)
    attempted, completed = _aware(outcome.attempted_at), _aware(outcome.completed_at)
    if (
        attempted > completed
        or completed > current + timedelta(minutes=5)
        or current - completed > MAX_INVENTORY_AGE
    ):
        raise InventoryCoverageError("change_query_stale_or_invalid")
    buckets = paging.hash_partition_counts
    if paging.pages_fetched > 1:
        if (
            len(buckets) not in HASH_PARTITION_COUNTS
            or len(buckets) != paging.pages_fetched
            or any(type(count) is not int or count < 0 or count > paging.page_size for count in buckets)
            or sum(buckets) != paging.row_count
            or paging.hash_partition_initial_total != paging.row_count
            or paging.hash_partition_final_total != paging.row_count
        ):
            raise InventoryCoverageError("change_query_snapshot_unproved")
    elif buckets or paging.hash_partition_initial_total is not None or paging.hash_partition_final_total is not None:
        raise InventoryCoverageError("change_query_snapshot_unproved")
    seen: set[str] = set()
    counts: Counter[int] = Counter()
    candidates = []
    for row in outcome.rows:
        if not isinstance(row, Mapping):
            raise InventoryCoverageError("change_query_row_invalid")
        identity = _identity(row.get("id"))
        properties = row.get("properties")
        attrs = properties.get("changeAttributes") if isinstance(properties, Mapping) else None
        timestamp = attrs.get("timestamp") if isinstance(attrs, Mapping) else None
        target = (
            str(properties.get("targetResourceId") or "").strip().split("/")
            if isinstance(properties, Mapping) else []
        )
        if (
            not identity
            or identity in seen
            or not isinstance(properties, Mapping)
            or not isinstance(attrs, Mapping)
            or _declared_scope_conflict(row, "subscriptionId", subscription)
            or _declared_scope_conflict(row, "tenantId", _identity(tenant_id))
            or _foreign_arm_subscription(row.get("id"), subscription)
            or len(target) < 3 or target[0] or target[1].casefold() != "subscriptions"
            or target[2].casefold() != subscription
            or str(row.get("status") or "").casefold() in {"failed", "unavailable"}
        ):
            raise InventoryCoverageError("change_query_row_invalid")
        if _time(timestamp) > current + timedelta(minutes=5):
            raise InventoryCoverageError("change_query_row_invalid")
        seen.add(identity)
        if buckets:
            try:
                counts[hash_partition_index(row.get("id"), len(buckets))] += 1
            except (ValueError, UnicodeEncodeError):
                raise InventoryCoverageError("change_query_row_invalid") from None
        candidates.append({"changedAt": timestamp})
    if buckets and any(counts[index] != count for index, count in enumerate(buckets)):
        raise InventoryCoverageError("change_query_partition_row_mismatch")
    return candidates


def cost_retry_boundary(manifest: Mapping[str, Any]) -> tuple[datetime | None, bool]:
    """Extract a failed cost acquisition's safe, absolute retry boundary."""
    proof = manifest.get("ontologyInventory")
    cost = proof.get("cost") if isinstance(proof, Mapping) else None
    if (
        not isinstance(cost, Mapping)
        or cost.get("status") != "partial"
        or not isinstance(cost.get("failed_scope"), list)
        or not cost["failed_scope"]
    ):
        return None, False
    invalid = cost.get("retry_delay_invalid", False)
    if not isinstance(invalid, bool):
        return None, True
    value = cost.get("retry_not_before", "")
    if value == "":
        return None, invalid
    try:
        boundary = _time(value)
    except InventoryCoverageError:
        return None, True
    return boundary, invalid


def source_partition_key(
    connection_id: str, source_family: str, scope: tuple[str, ...]
) -> str:
    """Return the stable connection, source-family, and scope partition key."""
    identity = json.dumps(
        [
            str(connection_id or "default").strip().casefold(),
            str(source_family).strip().casefold(),
            sorted(str(value).strip().casefold() for value in scope if str(value).strip()),
        ],
        separators=(",", ":"),
    )
    return f"exposure-source-v1:{hashlib.sha256(identity.encode()).hexdigest()[:24]}"


def build_inventory_coverage_proof(
    *,
    specs: Sequence[QuerySpec],
    outcomes: Mapping[str, Any],
    connection_id: str,
    tenant_id: str,
    subscriptions: Sequence[str],
    generation_id: str,
    previous_generation_id: str,
    predecessor_consistent: bool,
    history_lineage_id: str,
    history_ancestors: Sequence[str],
    identity_source: str,
    cost: Mapping[str, Any],
    include_arg_query_execution: bool = False,
) -> dict[str, Any]:
    """Capture typed query outcomes without treating absent or legacy rows as success."""
    queries: list[dict[str, Any]] = []
    for spec in specs:
        outcome = outcomes.get(spec.name)
        item: dict[str, Any] = {"query_name": spec.name, "status": "unproved"}
        if isinstance(outcome, (AcquisitionSuccess, AcquisitionFailure)):
            item.update(
                {
                    "outcome_name": outcome.query_name,
                    "connection_id": outcome.connection_id,
                    "source_family": outcome.source_family,
                    "scope": list(outcome.scope),
                    "attempted_at": outcome.attempted_at.isoformat(),
                    "completed_at": outcome.completed_at.isoformat(),
                }
            )
            if isinstance(outcome, AcquisitionSuccess):
                paging = outcome.paging
                item.update(
                    {
                        "status": "healthy-empty" if outcome.healthy_empty else "complete",
                        "sequence": outcome.sequence,
                        "paging": {
                            "pages_fetched": paging.pages_fetched,
                            "page_size": paging.page_size,
                            "max_pages": paging.max_pages,
                            "row_count": paging.row_count,
                            "complete": paging.complete,
                            "provider_verified": paging.provider_verified,
                        },
                    }
                )
                if paging.hash_partition_counts:
                    item["paging"]["hash_partitioning"] = {
                        "algorithm": HASH_PARTITION_ALGORITHM,
                        "row_counts": list(paging.hash_partition_counts),
                        "initial_total": paging.hash_partition_initial_total,
                        "final_total": paging.hash_partition_final_total,
                    }
                if (
                    include_arg_query_execution
                    and spec.name == "resources"
                    and isinstance(outcome.query_execution, QueryExecutionReceipt)
                ):
                    item["query_execution"] = {
                        "version": ARG_QUERY_EXECUTION_VERSION,
                        "generation_id": generation_id,
                        "query_digests": list(outcome.query_execution.query_digests),
                    }
            else:
                item.update({"status": "failed", "error_code": outcome.error_code.value})
        queries.append(item)
    return {
        "version": INVENTORY_COVERAGE_VERSION,
        "connection_id": connection_id,
        "tenant_id": tenant_id,
        "subscriptions": list(subscriptions),
        "generation_id": generation_id,
        "previous_generation_id": previous_generation_id,
        "predecessor_consistent": predecessor_consistent,
        "history_lineage_id": history_lineage_id,
        "history_ancestors": list(history_ancestors),
        "identity_source": identity_source,
        "queries": queries,
        "unexpected_queries": sorted(set(outcomes) - {spec.name for spec in specs}),
        "cost": dict(cost),
    }


def validate_inventory_coverage(
    *,
    manifest: Mapping[str, Any],
    source_datasets: Mapping[str, list[dict[str, Any]]],
    connection_id: str,
    tenant_id: str,
    subscription_id: str,
    observed_at: datetime,
    now: datetime,
) -> dict[str, Any]:
    """Require complete, fresh, scoped source proof before graph reconciliation."""
    proof = manifest.get("ontologyInventory")
    if not isinstance(proof, Mapping) or proof.get("version") != INVENTORY_COVERAGE_VERSION:
        raise InventoryCoverageError("inventory_coverage_proof_missing_or_legacy")
    generation = str(manifest.get("runId") or "")
    connection = _identity(connection_id)
    tenant = _identity(tenant_id)
    subscription = _identity(subscription_id)
    if (
        not generation
        or not connection
        or not tenant
        or not subscription
        or _identity(proof.get("connection_id")) != connection
        or _identity(proof.get("tenant_id")) != tenant
        or proof.get("generation_id") != generation
        or _scope(proof.get("subscriptions")) != [subscription]
        or _scope(manifest.get("subscriptions")) != [subscription]
        or proof.get("identity_source") != "arg"
        or proof.get("unexpected_queries") != []
    ):
        raise InventoryCoverageError("inventory_coverage_scope_or_generation_conflict")
    history_lineage_id, history_ancestors = inventory_history(proof, generation)

    specs = [*QueryCatalog().build(None), inventory_workspace_query()]
    expected = {spec.name: spec for spec in specs}
    queries = proof.get("queries")
    if not isinstance(queries, list) or len(queries) != len(expected):
        raise InventoryCoverageError("inventory_query_coverage_incomplete")
    by_query: dict[str, Mapping[str, Any]] = {}
    for item in queries:
        if not isinstance(item, Mapping):
            raise InventoryCoverageError("inventory_query_coverage_invalid")
        name = item.get("query_name")
        if not isinstance(name, str) or name not in expected or name in by_query:
            raise InventoryCoverageError("inventory_query_coverage_invalid")
        by_query[name] = item

    statuses = source_datasets.get("situations/source_status")
    partition_rows = source_datasets.get("exposure/source_partition_rows")
    if not isinstance(statuses, list) or not isinstance(partition_rows, list):
        raise InventoryCoverageError("inventory_partition_proof_missing")
    status_by_key: dict[str, Mapping[str, Any]] = {}
    for status in statuses:
        if not isinstance(status, Mapping):
            raise InventoryCoverageError("inventory_partition_proof_invalid")
        key = status.get("partition_key")
        if not key:
            continue
        if not isinstance(key, str) or key in status_by_key:
            raise InventoryCoverageError("inventory_partition_proof_invalid")
        status_by_key[key] = status

    expected_partitions: dict[str, set[str]] = {}
    hash_partitions: dict[str, tuple[int, ...]] = {}
    for name, spec in expected.items():
        item = by_query[name]
        family = spec.source_family or name
        key = source_partition_key(connection, family, (subscription,))
        expected_partitions.setdefault(key, set()).add(name)
        paging = item.get("paging")
        if (
            item.get("status") not in {"complete", "healthy-empty"}
            or item.get("outcome_name") != name
            or _identity(item.get("connection_id")) != connection
            or item.get("source_family") != family
            or _scope(item.get("scope")) != [subscription]
            or not isinstance(paging, Mapping)
        ):
            raise InventoryCoverageError(f"inventory_query_unavailable:{name}")
        pages = _nonnegative_integer(paging.get("pages_fetched"))
        page_size = _nonnegative_integer(paging.get("page_size"))
        max_pages = _nonnegative_integer(paging.get("max_pages"))
        count = _nonnegative_integer(paging.get("row_count"))
        if (
            pages < 1
            or page_size < 1
            or max_pages < pages
            or count > pages * page_size
            or paging.get("complete") is not True
            or paging.get("provider_verified") is not True
            or item.get("sequence") != f"{spec.version}:{pages}:{count}"
            or (item["status"] == "healthy-empty") != (count == 0)
        ):
            raise InventoryCoverageError(f"inventory_query_paging_unproved:{name}")
        if pages > 1:
            partitioning = paging.get("hash_partitioning")
            if (
                not isinstance(partitioning, Mapping)
                or partitioning.get("algorithm") != HASH_PARTITION_ALGORITHM
                or not isinstance(partitioning.get("row_counts"), list)
            ):
                raise InventoryCoverageError(f"inventory_query_snapshot_unproved:{name}")
            partition_counts = tuple(
                _nonnegative_integer(value) for value in partitioning["row_counts"]
            )
            if (
                len(partition_counts) not in HASH_PARTITION_COUNTS
                or len(partition_counts) != pages
                or any(value > page_size for value in partition_counts)
                or sum(partition_counts) != count
                or _nonnegative_integer(partitioning.get("initial_total")) != count
                or _nonnegative_integer(partitioning.get("final_total")) != count
            ):
                raise InventoryCoverageError(f"inventory_query_snapshot_unproved:{name}")
            hash_partitions[name] = partition_counts
        elif paging.get("hash_partitioning") is not None:
            raise InventoryCoverageError(f"inventory_query_snapshot_unproved:{name}")
        attempted = _time(item.get("attempted_at"))
        completed = _time(item.get("completed_at"))
        reference = _aware(observed_at)
        current = _aware(now)
        if (
            attempted > completed
            or completed > reference + timedelta(minutes=5)
            or current - completed > MAX_INVENTORY_AGE
            or completed > current + timedelta(minutes=5)
        ):
            raise InventoryCoverageError(f"inventory_query_stale_or_invalid:{name}")

    counts: Counter[tuple[str, str]] = Counter()
    hash_counts: Counter[tuple[str, int]] = Counter()
    identities: set[tuple[str, str, str]] = set()
    dns_zones: set[str] = set()
    vnets: set[str] = set()
    dns_links: list[tuple[str, str]] = []
    firewall_policies: set[str] = set()
    firewall_group_parents: set[str] = set()
    firewall_groups: set[str] = set()
    referenced_firewall_groups: set[str] = set()
    for row in partition_rows:
        if not isinstance(row, Mapping):
            raise InventoryCoverageError("inventory_partition_row_invalid")
        key, name, row_key = row.get("partition_key"), row.get("query_name"), row.get("row_key")
        if (
            not isinstance(key, str)
            or not isinstance(name, str)
            or name not in expected_partitions.get(key, set())
            or not isinstance(row_key, str)
            or not row_key
            or row.get("effective_generation") != generation
        ):
            raise InventoryCoverageError("inventory_partition_row_unbound")
        identity = (key, name, row_key)
        if identity in identities:
            raise InventoryCoverageError("inventory_partition_row_duplicate")
        identities.add(identity)
        try:
            payload = json.loads(row.get("payload_json", ""))
        except (TypeError, ValueError):
            raise InventoryCoverageError("inventory_partition_payload_invalid") from None
        if not isinstance(payload, dict):
            raise InventoryCoverageError("inventory_partition_payload_invalid")
        if (
            _declared_scope_conflict(payload, "subscriptionId", subscription)
            or _declared_scope_conflict(payload, "tenantId", tenant)
            or _foreign_arm_subscription(payload.get("id"), subscription)
            or _foreign_arm_subscription(payload.get("resourceId"), subscription)
        ):
            raise InventoryCoverageError("inventory_partition_payload_scope_conflict")
        _validate_normalizable_row(name, payload, subscription)
        if name == "network_vnets":
            vnets.add(_identity(payload["id"]))
        elif name == "network_private_dns_zones":
            resource_type = _identity(payload.get("type"))
            if resource_type == "microsoft.network/privatednszones":
                zone_id = _identity(payload["id"])
                dns_zones.add(zone_id)
                dns_links.extend((zone_id, vnet) for vnet in _dns_zone_vnets(payload))
            elif resource_type == "microsoft.network/privatednszones/virtualnetworklinks":
                if not isinstance(payload.get("properties"), Mapping):
                    raise InventoryCoverageError("inventory_dns_link_unresolved")
                zone_id, vnet_id = private_dns_link_target(payload)
                if not zone_id or not vnet_id:
                    raise InventoryCoverageError("inventory_dns_link_unresolved")
                dns_links.append((_identity(zone_id), _identity(vnet_id)))
            else:
                raise InventoryCoverageError("inventory_dns_link_unresolved")
        elif name == "network_firewall_policies":
            resource_type = _identity(payload.get("type"))
            # Use the normalizer's lowercase identity and first parent segment.
            resource_id = payload["id"].strip().lower()
            if resource_type == "microsoft.network/firewallpolicies":
                if not _firewall_policy_id(resource_id, subscription):
                    raise InventoryCoverageError("inventory_firewall_policy_unresolved")
                firewall_policies.add(resource_id)
                properties = payload.get("properties")
                if properties is not None and not isinstance(properties, Mapping):
                    raise InventoryCoverageError("inventory_firewall_policy_unresolved")
                references = (properties or {}).get("ruleCollectionGroups")
                if references is not None:
                    if not isinstance(references, list):
                        raise InventoryCoverageError("inventory_firewall_policy_unresolved")
                    prefix = f"{resource_id}/rulecollectiongroups/"
                    for reference in references:
                        if not isinstance(reference, Mapping) or not isinstance(
                            reference.get("id"), str
                        ):
                            raise InventoryCoverageError("inventory_firewall_policy_unresolved")
                        group_id = reference["id"].strip().lower()
                        if not group_id.startswith(prefix):
                            raise InventoryCoverageError("inventory_firewall_policy_unresolved")
                        group = group_id[len(prefix):]
                        if not group or "/" in group:
                            raise InventoryCoverageError("inventory_firewall_policy_unresolved")
                        referenced_firewall_groups.add(group_id)
            elif resource_type == "microsoft.network/firewallpolicies/rulecollectiongroups":
                parent, separator, group = resource_id.partition("/rulecollectiongroups/")
                if (
                    not separator
                    or not group
                    or "/" in group
                    or not _firewall_policy_id(parent, subscription)
                ):
                    raise InventoryCoverageError("inventory_firewall_policy_unresolved")
                firewall_group_parents.add(parent)
                firewall_groups.add(resource_id)
            else:
                raise InventoryCoverageError("inventory_firewall_policy_unresolved")
        if name in hash_partitions:
            try:
                bucket = hash_partition_index(payload.get("id"), len(hash_partitions[name]))
            except (ValueError, UnicodeEncodeError):
                raise InventoryCoverageError(f"inventory_query_partition_row_invalid:{name}") from None
            hash_counts[(name, bucket)] += 1
        counts[(key, name)] += 1

    if any(zone not in dns_zones or vnet not in vnets for zone, vnet in dns_links):
        raise InventoryCoverageError("inventory_dns_link_unresolved")
    if (
        not firewall_group_parents.issubset(firewall_policies)
        or not referenced_firewall_groups.issubset(firewall_groups)
    ):
        raise InventoryCoverageError("inventory_firewall_policy_unresolved")

    for name, partition_counts in hash_partitions.items():
        if any(hash_counts[(name, index)] != count for index, count in enumerate(partition_counts)):
            raise InventoryCoverageError(f"inventory_query_partition_row_mismatch:{name}")

    if set(status_by_key) != set(expected_partitions):
        raise InventoryCoverageError("inventory_partition_coverage_incomplete")
    for key, names in expected_partitions.items():
        status = status_by_key[key]
        requested_scope = status.get("requested_scope")
        if not isinstance(requested_scope, Mapping):
            raise InventoryCoverageError("inventory_partition_scope_invalid")
        first_spec = expected[min(names)]
        count = sum(counts[(key, name)] for name in names)
        for name in names:
            if counts[(key, name)] != by_query[name]["paging"]["row_count"]:
                raise InventoryCoverageError(f"inventory_query_row_count_mismatch:{name}")
        if (
            _identity(status.get("connection_id")) != connection
            or _identity(status.get("tenant_id")) != tenant
            or status.get("source_family") != (first_spec.source_family or first_spec.name)
            or _scope(requested_scope.get("subscription")) != [subscription]
            or status.get("attempted_generation") != generation
            or status.get("effective_generation") != generation
            or status.get("status") != "succeeded"
            or status.get("provider_status") != "ok"
            or status.get("availability") != "available"
            or status.get("quality") != "complete"
            or status.get("freshness") not in {"fresh", "current"}
            or status.get("completeness") != ("healthy-empty" if count == 0 else "complete")
            or status.get("row_count") != count
            or status.get("represented_count") != 1
            or status.get("expected_count") != 1
            or status.get("safe_error_code") != ""
            or status.get("safe_error_summary") != ""
        ):
            raise InventoryCoverageError("inventory_partition_incomplete_or_unbound")

    cost = proof.get("cost")
    cost_rows = source_datasets.get("entities/CostActual")
    if (
        not isinstance(cost, Mapping)
        or not isinstance(cost_rows, list)
        or cost.get("generation_id") != generation
        or _scope(cost.get("scope")) != [subscription]
    ):
        raise InventoryCoverageError("cost_coverage_unproved")
    cost_status = cost.get("status")
    try:
        window_start = date.fromisoformat(str(cost.get("window_start") or ""))
        window_end = date.fromisoformat(str(cost.get("window_end") or ""))
        started = _time(manifest.get("startedAt"))
    except ValueError:
        raise InventoryCoverageError("cost_coverage_window_invalid") from None
    if window_start > window_end or window_end != started.date():
        raise InventoryCoverageError("cost_coverage_window_invalid")
    if cost_status == "disabled":
        if cost_rows or cost.get("row_count") != 0:
            raise InventoryCoverageError("cost_coverage_conflict")
    elif (
        cost_status not in {"complete", "healthy-empty"}
        or _scope(cost.get("completed_scope")) != [subscription]
        or _scope(cost.get("verified_scope")) != [subscription]
        or cost.get("failed_scope") != []
        or cost.get("row_count") != len(cost_rows)
        or (cost_status == "healthy-empty") != (len(cost_rows) == 0)
        or any(
            _identity(row.get("subscriptionId")) != subscription
            or _foreign_arm_subscription(row.get("targetResourceId"), subscription)
            for row in cost_rows
        )
    ):
        retry_not_before, retry_delay_invalid = cost_retry_boundary(manifest)
        raise InventoryCoverageError(
            "cost_coverage_incomplete",
            retry_not_before=retry_not_before,
            retry_delay_invalid=retry_delay_invalid,
        )
    if cost_status != "disabled":
        for row in cost_rows:
            try:
                usage_date = date.fromisoformat(str(row.get("usageDate") or ""))
            except ValueError:
                raise InventoryCoverageError("cost_coverage_row_window_invalid") from None
            if not window_start <= usage_date <= window_end:
                raise InventoryCoverageError("cost_coverage_row_window_invalid")
    return {
        "coverage": "complete",
        "freshness": "current",
        "cost_status": str(cost_status),
        "cost_window_start": window_start.isoformat(),
        "cost_window_end": window_end.isoformat(),
        "previous_generation_id": str(proof["previous_generation_id"]),
        "history_lineage_id": history_lineage_id,
        "history_ancestors": history_ancestors,
    }


def inventory_history(
    proof: Mapping[str, Any], generation_id: str
) -> tuple[str, list[str]]:
    """Verify the generation's complete predecessor chain."""
    previous = proof.get("previous_generation_id")
    lineage = proof.get("history_lineage_id")
    ancestors = proof.get("history_ancestors")
    if (
        proof.get("predecessor_consistent") is not True
        or proof.get("generation_id") != generation_id
        or not isinstance(previous, str)
        or not isinstance(lineage, str)
        or not lineage.strip()
        or not isinstance(ancestors, list)
        or any(not isinstance(item, str) or not item.strip() for item in ancestors)
        or len(ancestors) != len(set(ancestors))
        or generation_id in ancestors
        or (
            (not previous and (ancestors or lineage != generation_id))
            or (previous and (
                not ancestors or ancestors[0] != lineage or ancestors[-1] != previous
            ))
        )
    ):
        raise InventoryCoverageError("inventory_coverage_predecessor_unproved")
    return lineage, list(ancestors)


def _identity(value: object) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _firewall_policy_id(value: str, subscription: str) -> bool:
    parts = value.split("/")
    return (
        len(parts) == 9
        and parts[0] == ""
        and parts[1] == "subscriptions"
        and parts[2].casefold() == subscription
        and parts[3] == "resourcegroups"
        and bool(parts[4])
        and parts[5:8] == ["providers", "microsoft.network", "firewallpolicies"]
        and bool(parts[8])
    )


def _scope(value: object) -> list[str]:
    if not isinstance(value, list) or any(not _identity(item) for item in value):
        return []
    normalized = [_identity(item) for item in value]
    return sorted(normalized) if len(set(normalized)) == len(normalized) else []


def _foreign_arm_subscription(value: object, subscription: str) -> bool:
    if not isinstance(value, str):
        return False
    parts = value.strip().split("/")
    return (
        len(parts) >= 3
        and not parts[0]
        and parts[1].casefold() == "subscriptions"
        and _identity(parts[2]) != subscription
    )


def _declared_scope_conflict(payload: Mapping[str, Any], key: str, expected: str) -> bool:
    value = payload.get(key)
    return value is not None and value != "" and _identity(value) != expected


def _validate_normalizable_row(name: str, payload: dict[str, Any], subscription: str) -> None:
    if not _identity(payload.get("id")):
        raise InventoryCoverageError(f"inventory_row_identity_unproved:{name}")
    if name in {"defender_assessments", "defender_subassessments"}:
        assessment = normalize_assessment(payload, "")
        if assessment is None:
            raise InventoryCoverageError(f"inventory_row_normalization_unproved:{name}")
        if _foreign_arm_subscription(assessment["targetResourceId"], subscription):
            raise InventoryCoverageError("inventory_partition_payload_scope_conflict")
        status = str(assessment["status"]).casefold()
        inactive = {"healthy", "notapplicable", "not applicable", "resolved"}
        if (
            name == "defender_subassessments"
            and status not in inactive
            and not normalize_vulnerability_subassessments(payload, "")
        ) or (
            name == "defender_assessments"
            and is_container_image_assessment(payload)
            and status not in inactive | {"unhealthy"}
        ):
            raise InventoryCoverageError(f"inventory_row_normalization_unproved:{name}")
    elif name == "defender_secure_scores" and normalize_secure_score(payload, "") is None:
        raise InventoryCoverageError(f"inventory_row_normalization_unproved:{name}")
    elif name == "defender_attack_paths":
        _validate_attack_path_graph(payload)
    elif name in {"patch_assessment_details", "patch_installations"}:
        family = (
            "azure_update_manager_missing"
            if name == "patch_assessment_details"
            else "azure_update_manager_installation"
        )
        normalized, _failure = normalize_aum_row(payload, source_family=family)
        if normalized is None:
            raise InventoryCoverageError(f"inventory_row_normalization_unproved:{name}")
        if _foreign_arm_subscription(normalized.target_id, subscription):
            raise InventoryCoverageError("inventory_partition_payload_scope_conflict")


def _dns_zone_vnets(payload: Mapping[str, Any]) -> list[str]:
    properties = payload.get("properties")
    if properties is not None and not isinstance(properties, Mapping):
        raise InventoryCoverageError("inventory_dns_link_unresolved")
    result: list[str] = []
    for value in (payload.get("linkedVnetIds"), (properties or {}).get("linkedVnetIds")):
        if value is None:
            continue
        references = [value] if isinstance(value, Mapping) else value
        if not isinstance(references, list):
            raise InventoryCoverageError("inventory_dns_link_unresolved")
        for reference in references:
            target = reference.get("id") if isinstance(reference, Mapping) else reference
            vnet = _identity(target)
            if not vnet:
                raise InventoryCoverageError("inventory_dns_link_unresolved")
            result.append(vnet)
    return result


def _validate_attack_path_graph(payload: Mapping[str, Any]) -> None:
    properties = payload.get("properties")
    if not isinstance(properties, Mapping):
        raise InventoryCoverageError("inventory_attack_path_graph_unproved")
    primary = properties.get("graphComponent")
    alternate = properties.get("graphComponents")
    if primary is not None and alternate is not None and primary != alternate:
        raise InventoryCoverageError("inventory_attack_path_graph_unproved")
    graph = primary if primary is not None else alternate
    if not isinstance(graph, Mapping):
        raise InventoryCoverageError("inventory_attack_path_graph_unproved")
    nodes, connections = graph.get("entities"), graph.get("connections")
    if not isinstance(nodes, list) or not isinstance(connections, list):
        raise InventoryCoverageError("inventory_attack_path_graph_unproved")
    identities: set[str] = set()
    for node in nodes:
        if not isinstance(node, Mapping):
            raise InventoryCoverageError("inventory_attack_path_graph_unproved")
        identity = next(
            (_identity(node.get(key)) for key in ("entityInternalId", "internalId", "id")
             if _identity(node.get(key))),
            "",
        )
        if not identity or identity in identities:
            raise InventoryCoverageError("inventory_attack_path_graph_unproved")
        identities.add(identity)
    for connection in connections:
        if not isinstance(connection, Mapping):
            raise InventoryCoverageError("inventory_attack_path_graph_unproved")
        for keys in (
            ("sourceEntityInternalId", "source", "from"),
            ("targetEntityInternalId", "target", "to"),
        ):
            endpoint = next(
                (_identity(connection.get(key)) for key in keys if _identity(connection.get(key))),
                "",
            )
            if endpoint not in identities:
                raise InventoryCoverageError("inventory_attack_path_graph_unproved")


def _nonnegative_integer(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InventoryCoverageError("inventory_query_paging_invalid")
    return value


def _aware(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InventoryCoverageError("inventory_coverage_timestamp_invalid")
    return value.astimezone(UTC)


def _time(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        raise InventoryCoverageError("inventory_coverage_timestamp_invalid")
    try:
        return _aware(datetime.fromisoformat(value))
    except ValueError:
        raise InventoryCoverageError("inventory_coverage_timestamp_invalid") from None
