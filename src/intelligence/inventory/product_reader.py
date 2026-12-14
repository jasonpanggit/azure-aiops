"""Build main-compatible SQL resource pages from read-only, same-generation evidence."""

from __future__ import annotations

import copy
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from azure.core.exceptions import AzureError

from api.scope import Scope
from fabric.product_publisher import ProductPublicationSafetyError
from storage.product_reads import ProductReadError

from .fabric_contracts import generation_qualified_inventory_contracts
from .group_projection import (
    containment_for,
    group_page,
    qualify_scope,
    scope_warnings,
    status_warnings,
)
from .models import MachineObservation, SoftwareObservation
from .payload_store import InventoryPayloadStore
from .product_authority import InventoryProductAuthority
from .query_adapter import (
    _MAX_SCAN_ROWS,
    SOFTWARE_SQL_FIELDS,
    FabricSqlInventoryQueryAdapter,
    InventoryPaasGroupPage,
    InventoryQueryUnavailableError,
    InventorySqlReader,
    _validate_page,
)
from .read_port import (
    InventoryAssetRead,
    InventoryComponentRead,
    InventoryExportRead,
    InventoryNarrativeRead,
    InventoryOsGroupRead,
    InventoryOsLifecycleRead,
    InventoryReadPort,
    facets_for_rows,
)
from .scope_predicate import scope_cache_key
from .served_generation import (
    ServedGeneration,
    classify_machine,
    generation_evidence,
    lifecycle_counts,
    machine_evidence,
    os_group_entries,
    os_identity_lifecycle,
    read_served_generation,
)
from .service import InventoryService
from .software_groups import SoftwareReadMetadata, SqlSoftwareGroupReader
from .sql_availability import FabricSqlInventoryAvailability
from .sql_generation import FabricSqlInventoryGenerationVerifier

_SQL_ENGINE = "intelligence.inventory.FabricSqlInventoryQueryAdapter"
_LOGGER = logging.getLogger(__name__)
_SCAN_BATCH_SIZE = 2_000
_SCAN_MAX_ROWS = _MAX_SCAN_ROWS
_NARRATIVE_TOP_GROUPS = 12
_NARRATIVE_SOFTWARE_GROUPS = 10_000
_COMPONENT_TYPE = "microsoft.insights/components"
_COMPONENT_MAX_ROWS = 10_000
_SOFTWARE_NUMERIC_FIELDS = frozenset({"mapping_revision", "mapping_confidence"})


@dataclass(frozen=True)
class _ComponentObservation:
    """The resource fields ``authorized_components`` reads, taken from one SQL row."""

    resource_id: str
    resource_name: str
    resource_type: str
    subscription_id: str
    observed_at: str
    tags: Mapping[str, Any]


@dataclass(frozen=True)
class _SqlProductReads:
    """SQL reads of one pinned product generation that need no in-memory projection."""

    adapter: FabricSqlInventoryQueryAdapter

    def _scan_listing(self, scope: Any) -> tuple[list[dict[str, Any]], str]:
        """Read every listing row of the pinned product generation, failing closed.

        Row count, generation and completion are validated per batch.
        """
        rows: list[dict[str, Any]] = []
        generation: str | None = None
        total: int | None = None
        complete = False
        try:
            for batch in self.adapter.scan_listing(
                scope, batch_size=_SCAN_BATCH_SIZE, max_rows=_SCAN_MAX_ROWS
            ):
                if complete:
                    raise InventoryQueryUnavailableError("Inventory SQL scan continued after completion")
                if generation is None:
                    generation, total = batch.generation_id, batch.total
                if (
                    not isinstance(generation, str) or not generation.strip()
                    or batch.generation_id != generation or batch.total != total
                    or type(batch.complete) is not bool
                    or not batch.resources and not batch.complete
                ):
                    raise InventoryQueryUnavailableError("Inventory SQL scan generation changed")
                rows.extend(batch.resources)
                if len(rows) > total or batch.complete != (len(rows) == total):
                    raise InventoryQueryUnavailableError("Inventory SQL scan count is inconsistent")
                complete = batch.complete
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL scan is unavailable") from exc
        if not complete or generation is None:
            raise InventoryQueryUnavailableError("Inventory SQL scan ended before completion")
        return rows, generation

    def get_resource(self, scope: Any, resource_id: str) -> dict[str, Any] | None:
        """Return the exact authorized identity from SQL."""
        return self.resolve_asset(scope, resource_id).resource

    def _component_observations(self, scope: Any) -> list[_ComponentObservation]:
        """Read only the generation's component rows in the scope's subscriptions, bounded.

        Tag attribution is wider than inventory scope semantics, so SQL narrows by the
        subscription dimension alone and ``authorized_components`` applies every other
        dimension in Python; the SQL selection can only ever be a superset.
        """
        try:
            page = self.adapter.list_resources(
                Scope({"subscription": scope.values("subscription")}),
                resource_type_exact=_COMPONENT_TYPE, offset=0, limit=_COMPONENT_MAX_ROWS,
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL components are unavailable") from exc
        if page.has_more or page.total != len(page.resources):
            raise InventoryQueryUnavailableError("Inventory SQL components exceed their bound")
        observations = []
        for row in page.resources:
            tags = row.get("tags")
            if not isinstance(tags, Mapping) or any(
                not isinstance(row.get(key), str)
                for key in ("resource_id", "resource_name", "resource_type", "subscription_id", "observed_at")
            ):
                raise InventoryQueryUnavailableError("Inventory SQL component row is invalid")
            observations.append(_ComponentObservation(
                resource_id=row["resource_id"], resource_name=row["resource_name"],
                resource_type=row["resource_type"], subscription_id=row["subscription_id"],
                observed_at=row["observed_at"], tags=tags,
            ))
        return observations

    def _sql_components(self, scope: Any) -> list[dict[str, Any]]:
        from operations.service_reliability import authorized_components

        if not scope.is_satisfiable():
            return []
        return authorized_components(self._component_observations(scope), scope)

    @staticmethod
    def _source_table(resource: dict[str, Any]) -> str:
        contracts = generation_qualified_inventory_contracts()
        dataset = (
            "inventory/os_observations"
            if resource.get("family") == "os"
            else "inventory/resource_observations"
        )
        return contracts[dataset].table_name


@dataclass(frozen=True)
class InventorySqlReadPort(_SqlProductReads):
    """Per-request-checked reference port: every SQL answer is compared to the in-memory source.

    Only the publisher gate runs it. Serving uses ``ReconciledInventorySqlReadPort``.
    """

    source: InventoryReadPort

    def _qualified_page(self, scope: Any, **kwargs: Any) -> tuple[dict[str, Any], Any]:
        """Run the source projection and the SQL page, failing closed on any difference."""
        if kwargs.get("limit", 100) is None:
            raise InventoryQueryUnavailableError("Inventory SQL page operation is unsupported")
        expected = self.source.list_resources(scope, **kwargs)
        try:
            page = self.adapter.list_resources(
                scope, family=kwargs.get("family"), resource_type=kwargs.get("resource_type"),
                query=kwargs.get("query"), resource_group=kwargs.get("resource_group"),
                offset=kwargs.get("offset", 0), limit=kwargs.get("limit", 100),
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL page is unavailable") from exc
        if (
            page.total != expected["total"] or page.resources != expected["resources"]
            or page.family_availability != expected["family_availability"]
            # Scope warnings derive from the scope alone, exactly as the served port adds them.
            or [*page.warnings, *self.source.service._scope_warnings(scope)]
            != expected["warnings"]
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL page differs from its verified source projection"
            )
        return expected, page

    def list_resources(self, scope: Any, **kwargs: Any) -> dict[str, Any]:
        """Return SQL rows, facets and PaaS groups only after exact source qualification."""
        expected, page = self._qualified_page(scope, **kwargs)
        try:
            facets = self.adapter.resource_facets(scope)
            paas_groups = (
                self.adapter.list_paas_groups(scope) if kwargs.get("family") == "paas" else None
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL facets are unavailable") from exc
        groups, group_total = expected["groups"], expected["group_total"]
        if paas_groups is not None:
            groups = paas_groups.data["groups"]
            if kwargs.get("resource_type"):
                wanted = kwargs["resource_type"].casefold()
                groups = [
                    group for group in groups
                    if str(group.get("resource_type") or "").casefold() == wanted
                ]
            group_total = len(groups)
        if (
            facets.generation_id != page.generation_id
            or (paas_groups is not None and paas_groups.generation_id != page.generation_id)
            or facets.facets != expected["facets"]
            or facets.represented_count != expected["represented_count"]
            or groups != expected["groups"] or group_total != expected["group_total"]
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL aggregates differ from their verified source projection"
            )
        contracts = generation_qualified_inventory_contracts()
        return {
            **expected, "resources": page.resources, "total": page.total,
            "facets": facets.facets, "represented_count": facets.represented_count,
            "groups": groups, "group_total": group_total,
            "generation_id": self.source.service.generation_id,
            "product_generation_id": page.generation_id,
            "source_engine": _SQL_ENGINE,
            "source_table": ",".join(contracts[name].table_name for name in (
                "inventory/os_observations", "inventory/resource_observations"
            )),
        }

    def resolve_asset(self, scope: Any, resource_id: str) -> InventoryAssetRead:
        """Resolve an exact identity only when SQL matches the pinned source row."""
        expected = self.source.get_resource(scope, resource_id)
        try:
            page = self.adapter.list_resources(
                scope, resource_id=resource_id, offset=0, limit=10_000
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL identity is unavailable") from exc
        if page.has_more:
            raise InventoryQueryUnavailableError(
                "Inventory SQL identity has too many matching observations"
            )
        if expected is None:
            if page.total:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL identity differs from its verified source projection"
                )
            return InventoryAssetRead(
                resource=None,
                source_engine="intelligence.inventory.FabricSqlInventoryQueryAdapter",
                source_table="",
                observed_at=self.source.service.observed_at,
                generation_id=self.source.service.generation_id,
                product_generation_id=page.generation_id,
                query_version=self.source.service.query_version,
            )
        expected_row = {key: value for key, value in expected.items() if key != "containment"}
        selected = next((row for row in page.resources if row == expected_row), None)
        if selected is None or page.total == 0:
            raise InventoryQueryUnavailableError(
                "Inventory SQL identity differs from its verified source projection"
            )
        return InventoryAssetRead(
            resource={**selected, "containment": expected["containment"]},
            source_engine="intelligence.inventory.FabricSqlInventoryQueryAdapter",
            source_table=self._source_table(selected),
            observed_at=self.source.service.observed_at,
            generation_id=self.source.service.generation_id,
            product_generation_id=page.generation_id,
            query_version=self.source.service.query_version,
        )

    def export_rows(self, scope: Any) -> InventoryExportRead:
        """Capture SQL rows pinned to the generation the SQL pages report.

        The source generation id stays the pin, so the route's expected-generation
        409 is unchanged; rows must equal the verified source projection exactly.
        """
        expected = self.source.export_rows(scope)
        rows, _generation = self._scan_listing(scope)
        if rows != expected.rows:
            raise InventoryQueryUnavailableError(
                "Inventory SQL export differs from its verified source projection"
            )
        return InventoryExportRead(
            rows=rows, generation_id=expected.generation_id,
            query_version=expected.query_version, observed_at=expected.observed_at,
        )

    def list_all_resources(self, scope: Any) -> dict[str, Any]:
        """Return the complete scoped listing from a generation-pinned SQL scan."""
        expected = self.source.list_all_resources(scope)
        rows, generation = self._scan_listing(scope)
        try:
            head = self.adapter.list_resources(scope, offset=0, limit=1)
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL page is unavailable") from exc
        if (
            rows != expected["resources"] or len(rows) != expected["total"]
            or head.generation_id != generation or head.total != len(rows)
            or head.family_availability != expected["family_availability"]
            or [*head.warnings, *self.source.service._scope_warnings(scope)]
            != expected["warnings"]
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL resources differ from their verified source projection"
            )
        contracts = generation_qualified_inventory_contracts()
        return {
            **expected, "resources": rows, "total": len(rows),
            "product_generation_id": generation,
            "source_engine": _SQL_ENGINE,
            "source_table": ",".join(contracts[name].table_name for name in (
                "inventory/os_observations", "inventory/resource_observations"
            )),
        }

    def list_components(self, scope: Any) -> InventoryComponentRead:
        """Return SQL components only when they equal the verified source's, errors included."""
        expected, expected_error = _component_outcome(lambda: self.source.list_components(scope))
        actual, actual_error = _component_outcome(lambda: self._sql_components(scope))
        if expected_error != actual_error or (
            expected_error is None and actual != expected.rows
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL components differ from their verified source projection"
            )
        if expected_error is not None:
            raise RuntimeError(expected_error)
        return InventoryComponentRead(rows=actual, observed_at=expected.observed_at)

    def list_containment(self, scope: Any) -> list[dict[str, Any]]:
        """Return SQL containment only when it equals the verified source projection."""
        expected = self.source.list_containment(scope)
        try:
            containment = self.adapter.list_containment(scope)
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL containment is unavailable"
            ) from exc
        if containment != expected:
            raise InventoryQueryUnavailableError(
                "Inventory SQL containment differs from its verified source projection"
            )
        return containment

    def os_collection(
        self, scope: Any, *, offset: int = 0, limit: int = 100,
        query: str = "", filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return the grouped OS projection after qualifying its bounded SQL page."""
        _expected, sql_page = self._qualified_page(scope, family="os", offset=offset, limit=limit)
        result = self.source.service.collection(
            scope, offset=offset, limit=limit, query=query, filters=filters
        )
        return {
            **result,
            "product_generation_id": sql_page.generation_id,
            "source_engine": _SQL_ENGINE,
            "source_table": self._source_table({"family": "os"}),
        }

    def paas_collection(
        self, scope: Any, *, offset: int = 0, limit: int = 100,
        query: str = "", filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return the grouped PaaS projection after qualifying its bounded SQL page."""
        _expected, sql_page = self._qualified_page(
            scope, family="paas", offset=offset, limit=limit
        )
        result = self.source.service.paas_collection(
            scope, offset=offset, limit=limit, query=query, filters=filters
        )
        try:
            sql_groups = self.adapter.list_paas_groups(
                scope, offset=offset, limit=limit, query=query, filters=filters
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL PaaS groups are unavailable"
            ) from exc
        source_data = result["data"]
        if (
            sql_groups.generation_id != sql_page.generation_id
            or sql_groups.total != result["total"]
            or sql_groups.row_count != source_data["source_status"]["paas"]["row_count"]
            or any(sql_groups.data[key] != source_data[key] for key in sql_groups.data)
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL PaaS groups differ from their verified source projection"
            )
        return {
            **result,
            "data": {**source_data, **sql_groups.data},
            "total": sql_groups.total,
            "product_generation_id": sql_page.generation_id,
            "source_engine": _SQL_ENGINE,
            "source_table": self._source_table({"family": "paas"}),
        }

    def os_detail(
        self, key: str, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Return an OS detail page only when exact SQL machine rows match the source."""
        parts = key.split("|")
        if len(parts) != 2:
            raise InventoryQueryUnavailableError("Inventory SQL OS group key is invalid")
        os_name, os_version = parts
        expected = self.source.service.detail(key, scope, offset=offset, limit=limit)
        try:
            page = self.adapter.list_resources(
                scope, family="os", os_name_exact=os_name, os_version_exact=os_version,
                offset=offset, limit=limit,
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL OS detail is unavailable") from exc
        if expected is None:
            if page.total:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL OS group differs from its verified source projection"
                )
            return None
        expected_rows = [
            {
                "family": "os",
                "resource_id": row["resource_id"],
                "resource_name": row["machine_name"],
                "resource_type": (
                    "microsoft.hybridcompute/machines"
                    if row["source_type"] == "arc"
                    else "microsoft.compute/virtualmachines"
                ),
                "subscription_id": row["subscription_id"],
                "resource_group": row["resource_group"],
                "environment": row["environment"] or "Unknown",
                "observed_at": row["observed_at"],
                "os_name": row["os_name"],
                "os_version": row["os_version"],
                "source_type": row["source_type"],
            }
            for row in expected["data"]["machines"]
        ]
        if page.total != expected["total"] or page.resources != expected_rows:
            raise InventoryQueryUnavailableError(
                "Inventory SQL OS detail differs from its verified source projection"
            )
        return {
            **expected,
            "product_generation_id": page.generation_id,
            "source_engine": "intelligence.inventory.FabricSqlInventoryQueryAdapter",
            "source_table": self._source_table({"family": "os"}),
        }

    def _qualified_os_group(
        self, key: str, scope: Any
    ) -> InventoryOsGroupRead | None:
        """Resolve a scoped OS group from the SQL aggregate, qualified against the source."""
        if len(key.split("|")) != 2:
            raise InventoryQueryUnavailableError("Inventory SQL OS group key is invalid")
        expected = self.source.service.lifecycle_group(key, scope)
        try:
            page = self.adapter.list_os_groups(scope)
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL OS groups are unavailable") from exc
        group = next((item for item in page.groups if item["key"] == key), None)
        if expected is None or group is None:
            if expected is not None or group is not None:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL OS group differs from its verified source projection"
                )
            return None
        if (
            expected["identities"] != [(group["os_name"], group["os_version"])]
            or expected["machine_count"] != group["machine_count"]
            or expected["observed_at"] != group["observed_at"]
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL OS group differs from its verified source projection"
            )
        return InventoryOsGroupRead(
            os_name=group["os_name"], os_version=group["os_version"],
            machine_count=group["machine_count"],
            observed_at=self.source.service.observed_at,
        )

    def os_lifecycle_group(self, key: str, scope: Any) -> InventoryOsGroupRead | None:
        """Resolve the OS group a lifecycle confirmation targets from the SQL aggregate."""
        return self._qualified_os_group(key, scope)

    def os_lifecycle_review(self, key: str, scope: Any) -> InventoryOsLifecycleRead | None:
        """Review a group's lifecycle from its SQL name and version and the live catalog.

        The catalog stays operator-owned, so it is read at request time and the
        reviewed state never depends on a published lifecycle table.
        """
        group = self._qualified_os_group(key, scope)
        if group is None:
            return None
        review = self.source.eol_review.review(group.os_name, group.os_version)
        return InventoryOsLifecycleRead(review=review.to_dict(), observed_at=group.observed_at)

    def evidence_observed_at(self, scope: Any) -> str:
        """The published source generation's observation time, from its verified manifest."""
        return self.source.service.observed_at

    def narrative(self, scope: Any) -> InventoryNarrativeRead:
        """Derive the narrative aggregates from SQL group queries over one product generation.

        OS identities, counts and review flags, software groups (with live mapping
        decisions) and the PaaS count come from SQL. Lifecycle is classified from the
        live operator catalog at request time. Row-level citations are not held in
        any SQL group, so they and the source metadata stay with the verified source
        projection, which every derived aggregate must also equal exactly.
        """
        service = self.source.service
        repository = service.mapping_repository
        mapping = repository.read()
        expected = service.narrative_aggregates(scope)
        try:
            os_page = self.adapter.list_os_narrative_groups(scope)
            paas = self.adapter.list_paas_groups(scope)
            software = SqlSoftwareGroupReader(
                reader=self.adapter.sql_reader, generation=os_page.generation_id,
                metadata=lambda: SoftwareReadMetadata(
                    service.generation_id, service.observed_at, service.query_version
                ),
                mappings=lambda: mapping.mappings,
            ).collection(scope, offset=0, limit=_NARRATIVE_SOFTWARE_GROUPS)
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL narrative aggregates are unavailable"
            ) from exc
        if repository.read().repository_revision != mapping.repository_revision:
            raise InventoryQueryUnavailableError("Inventory software mappings changed")
        if (
            paas.generation_id != os_page.generation_id
            or software["product_generation_id"] != os_page.generation_id
            or software["total"] > _NARRATIVE_SOFTWARE_GROUPS
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL narrative aggregates span different generations"
            )
        derived = self._derived_narrative(service, os_page, paas, software)
        if set(derived) != set(expected) - {"evidence"} or any(
            derived[name] != expected[name] for name in derived
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL narrative differs from its verified source projection"
            )
        return InventoryNarrativeRead(
            aggregates={**derived, "evidence": expected["evidence"]},
            observed_at=service.observed_at, query_version=service.query_version,
        )

    @staticmethod
    def _derived_narrative(
        service: InventoryService, os_page: Any, paas: Any, software: dict[str, Any]
    ) -> dict[str, Any]:
        return derive_narrative(
            lifecycle=service.os_identity_lifecycle,
            os_source_status=service.source_status_for_counts,
            os_page=os_page, paas=paas, software=software,
        )

    def software_detail(
        self, name: str, version: str, scope: Any, *, offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any] | None:
        """Return a software detail page with live mapping decisions applied in SQL."""
        repository = self.source.service.mapping_repository
        mapping = repository.read()
        mapping_revision = mapping.repository_revision
        expected = self.source.service.software_detail(
            name, version, scope, offset=offset, limit=limit
        )
        try:
            page = self.adapter.list_software(
                scope, name=name, version=version, offset=offset, limit=limit,
                mappings=mapping.mappings,
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL software detail is unavailable"
            ) from exc
        current = repository.read()
        if current.repository_revision != mapping_revision:
            raise InventoryQueryUnavailableError("Inventory software mappings changed")
        if expected is None:
            if page.total:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL software group differs from its verified source projection"
                )
            return None
        source_rows = expected["data"]["machines"]
        if (
            page.total != expected["total"]
            or page.observations != [
                {field: row[field] for field in SOFTWARE_SQL_FIELDS}
                for row in source_rows
            ]
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL software detail differs from its verified source projection"
            )
        machines = [
            {**source_row, **sql_row}
            for source_row, sql_row in zip(source_rows, page.observations, strict=True)
        ]
        return {
            **expected,
            "data": {**expected["data"], "machines": machines},
            "product_generation_id": page.generation_id,
            "source_engine": "intelligence.inventory.FabricSqlInventoryQueryAdapter",
            "source_table": generation_qualified_inventory_contracts()[
                "inventory/software_observations"
            ].table_name,
        }

    def paas_detail(
        self, key: str, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Return a PaaS detail page only when exact SQL group rows match the source."""
        parts = key.split("|")
        if len(parts) != 3:
            raise InventoryQueryUnavailableError("Inventory SQL PaaS group key is invalid")
        resource_type, sku, tier = parts
        expected = self.source.service.paas_detail(
            key, scope, offset=offset, limit=limit
        )
        try:
            page = self.adapter.list_resources(
                scope, family="paas", resource_type_exact=resource_type.replace(":", "/"),
                sku=sku, tier=tier, offset=offset, limit=limit,
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL PaaS detail is unavailable") from exc
        if expected is None:
            if page.total:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL PaaS group differs from its verified source projection"
                )
            return None
        if (
            page.total != expected["total"]
            or page.resources != expected["data"]["resources"]
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL PaaS detail differs from its verified source projection"
            )
        return {
            **expected,
            "product_generation_id": page.generation_id,
            "source_engine": "intelligence.inventory.FabricSqlInventoryQueryAdapter",
            "source_table": self._source_table({"family": "paas"}),
        }


def derive_narrative(
    *, lifecycle: Callable[[str, str], dict[str, Any]],
    os_source_status: Callable[[Mapping[str, int]], dict[str, dict[str, Any]]],
    os_page: Any, paas: Any, software: dict[str, Any],
) -> dict[str, Any]:
    """Narrative aggregates from SQL group counts and a lifecycle classifier."""
    os_groups, source_counts = os_group_entries(os_page, lifecycle)
    lifecycle_by_bucket = lifecycle_counts(os_groups)
    os_groups.sort(key=lambda item: (-item["machine_count"], item["key"].casefold(), item["key"]))
    software_groups = software["data"]["groups"]
    # The groups arrive ordered as the in-memory service first meets them, so equal
    # counts and casefolded keys keep that order exactly as its stable sort does.
    ordered_software = sorted(
        software_groups,
        key=lambda item: (-item["install_count"], item["key"].casefold()),
    )
    os_status = os_source_status(source_counts)
    software_status = software["data"]["source_status"]
    return {
        "os_groups": os_groups[:_NARRATIVE_TOP_GROUPS],
        "software_groups": ordered_software[:_NARRATIVE_TOP_GROUPS],
        "os_machine_count": sum(source_counts.values()),
        "os_group_count": len(os_groups),
        "software_install_count": sum(item["install_count"] for item in software_groups),
        "software_group_count": len(software_groups),
        "lifecycle_counts": lifecycle_by_bucket,
        "paas_resource_count": paas.row_count,
        "os_source_status": os_status,
        "software_source_status": software_status,
        "source_status": {**os_status, **software_status},
    }


def _component_outcome(call: Callable[[], Any]) -> tuple[Any, str | None]:
    """Capture an identity failure so source and SQL are compared, never trusted alone."""
    try:
        return call(), None
    except InventoryQueryUnavailableError:
        raise
    except RuntimeError as exc:
        return None, str(exc)


def _scope_key(scope: Any) -> tuple[Any, ...]:
    """Identify a scope by every dimension so a memo can never answer for a wider one."""
    return scope_cache_key(scope)


class _ScopedMemo:
    """Short-lived, bounded memo of scoped SQL aggregates of one attested generation."""

    def __init__(
        self, *, ttl_seconds: float = 60.0, max_entries: int = 128,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._monotonic = monotonic
        self._entries: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Hashable, load: Callable[[], Any], *, deep: bool = True) -> Any:
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None and self._monotonic() - hit[0] < self._ttl:
                self._entries.move_to_end(key)
                return copy.deepcopy(hit[1]) if deep else hit[1]
            self._entries.pop(key, None)
        value = load()
        if self._ttl > 0 and self._max_entries > 0:
            with self._lock:
                self._entries[key] = (self._monotonic(), value)
                self._entries.move_to_end(key)
                while len(self._entries) > self._max_entries:
                    self._entries.popitem(last=False)
        return copy.deepcopy(value) if deep else value


@dataclass(frozen=True)
class ReconciledInventorySqlReadPort(_SqlProductReads):
    """Serve SQL results of a generation the publisher gate attested.

    Nothing here recomputes or compares a verified source projection per request, and
    nothing here holds or reads an in-memory ``InventoryService``. Response metadata
    comes from the generation's published identity (``ServedGeneration``), lifecycle
    from the live operator catalog, mappings from their own repository, and rows and
    group counts from SQL. Row citations are generation-level: the published product
    table, the generation and the row's observation time.
    """

    generation: ServedGeneration
    eol_review: Any
    mapping_repository: Any
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    memo: _ScopedMemo = field(default_factory=_ScopedMemo)

    def _sql(self, message: str, call: Callable[[], Any]) -> Any:
        try:
            return call()
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError(message) from exc

    def _aggregate(self, kind: str, scope: Any, message: str, call: Callable[[], Any]) -> Any:
        return self._sql(message, lambda: self.memo.get((kind, _scope_key(scope)), call))

    def _source_fields(self, scope: Any) -> dict[str, Any]:
        return {
            "scope_qualification": qualify_scope(scope),
            "observed_at": self.generation.observed_at,
            "query_version": self.generation.query_version,
            "generation_id": self.generation.generation_id,
        }

    def _lifecycle(self) -> Callable[[str, str], dict[str, Any]]:
        """Classify OS identities with the live catalog at one instant for a whole request."""
        now = self.now()
        return lambda name, version: os_identity_lifecycle(self.eol_review, now, name, version)

    def _os_groups(self, scope: Any) -> tuple[Any, list[dict[str, Any]], dict[str, int]]:
        """Every scoped OS group (classified now, ordered as the in-memory source) and counts."""
        page = self._aggregate(
            "os_narrative", scope, "Inventory SQL OS groups are unavailable",
            lambda: self.adapter.list_os_narrative_groups(scope),
        )
        entries, counts = os_group_entries(page, self._lifecycle())
        entries.sort(key=lambda group: (group["key"].casefold(), group["key"]))
        return page, entries, counts

    def _software_reader(self, mapping: Any) -> SqlSoftwareGroupReader:
        return SqlSoftwareGroupReader(
            reader=self.adapter.sql_reader, generation=self.generation.product_generation_id,
            metadata=lambda: self.generation.metadata, mappings=lambda: mapping.mappings,
        )

    def software_group_reader(self) -> SqlSoftwareGroupReader:
        """The software group reader pinned to this already admitted generation.

        Every software read is built from the port the admission function returned, so
        no read resolves the pointer or verifies a generation on its own.
        """
        return SqlSoftwareGroupReader(
            reader=self.adapter.sql_reader, generation=self.generation.product_generation_id,
            metadata=lambda: self.generation.metadata,
            mappings=lambda: self.mapping_repository.read().mappings,
        )

    def _software_groups(self, scope: Any, **options: Any) -> tuple[dict[str, Any], Any]:
        """The SQL software group collection under one consistent mapping revision."""
        mapping = self.mapping_repository.read()
        result = self._sql(
            "Inventory SQL software groups are unavailable",
            lambda: self._software_reader(mapping).collection(scope, **options),
        )
        if self.mapping_repository.read().repository_revision != mapping.repository_revision:
            raise InventoryQueryUnavailableError("Inventory software mappings changed")
        return result, mapping

    def _evidence(self, table: str, present: bool) -> list[dict[str, str]]:
        """One generation-level citation, present only when the scope has rows of the table."""
        if not present:
            return []
        return [generation_evidence(
            source_engine=_SQL_ENGINE, logical_table=table, generation=self.generation
        )]

    def evidence_observed_at(self, scope: Any) -> str:
        """The published source generation's observation time."""
        return self.generation.observed_at

    def list_resources(self, scope: Any, **kwargs: Any) -> dict[str, Any]:
        """Return the SQL page, facets and groups with the generation's published metadata."""
        if kwargs.get("limit", 100) is None:
            raise InventoryQueryUnavailableError("Inventory SQL page operation is unsupported")
        family, resource_type = kwargs.get("family"), kwargs.get("resource_type")
        page = self._sql("Inventory SQL page is unavailable", lambda: self.adapter.list_resources(
            scope, family=family, resource_type=resource_type,
            query=kwargs.get("query"), resource_group=kwargs.get("resource_group"),
            offset=kwargs.get("offset", 0), limit=kwargs.get("limit", 100),
        ))
        facets = self._aggregate(
            "facets", scope, "Inventory SQL facets are unavailable",
            lambda: self.adapter.resource_facets(scope),
        )
        groups: list[dict[str, Any]] = []
        group_total = None
        if family in {"os", "software", "paas"}:
            if family == "paas":
                paas = self._aggregate(
                    "paas_groups", scope, "Inventory SQL facets are unavailable",
                    lambda: self.adapter.list_paas_groups(scope),
                )
                if paas.generation_id != page.generation_id:
                    raise InventoryQueryUnavailableError(
                        "Inventory SQL aggregates span different generations"
                    )
                groups = paas.data["groups"]
            elif family == "os":
                os_page, groups, _counts = self._os_groups(scope)
                if os_page.generation_id != page.generation_id:
                    raise InventoryQueryUnavailableError(
                        "Inventory SQL aggregates span different generations"
                    )
            else:
                grouped, _mapping = self._software_groups(
                    scope, offset=0, limit=_NARRATIVE_SOFTWARE_GROUPS
                )
                if grouped["total"] > _NARRATIVE_SOFTWARE_GROUPS:
                    raise InventoryQueryUnavailableError(
                        "Inventory SQL software groups exceed their bound"
                    )
                groups = list(grouped["data"]["groups"])
            if resource_type:
                wanted = resource_type.casefold()
                groups = [
                    group for group in groups
                    if str(group.get("resource_type") or "").casefold() == wanted
                ]
            group_total = len(groups)
        if facets.generation_id != page.generation_id:
            raise InventoryQueryUnavailableError("Inventory SQL aggregates span different generations")
        contracts = generation_qualified_inventory_contracts()
        return {
            "resources": page.resources, "total": page.total,
            "groups": groups, "group_total": group_total,
            "family_availability": page.family_availability,
            **self._source_fields(scope),
            "warnings": [*page.warnings, *scope_warnings(scope)],
            "facets": facets.facets, "represented_count": facets.represented_count,
            "product_generation_id": page.generation_id,
            "source_engine": _SQL_ENGINE,
            "source_table": ",".join(contracts[name].table_name for name in (
                "inventory/os_observations", "inventory/resource_observations"
            )),
        }

    def resolve_asset(self, scope: Any, resource_id: str) -> InventoryAssetRead:
        """Resolve an exact identity from SQL; containment derives from the row itself."""
        page = self._sql("Inventory SQL identity is unavailable", lambda: self.adapter.list_resources(
            scope, resource_id=resource_id, offset=0, limit=10_000
        ))
        if page.has_more:
            raise InventoryQueryUnavailableError(
                "Inventory SQL identity has too many matching observations"
            )
        common = {
            "observed_at": self.generation.observed_at,
            "generation_id": self.generation.generation_id,
            "product_generation_id": page.generation_id,
            "query_version": self.generation.query_version,
        }
        if not page.resources:
            return InventoryAssetRead(
                resource=None, source_engine=_SQL_ENGINE, source_table="", **common
            )
        selected = page.resources[0]
        return InventoryAssetRead(
            resource={**selected, "containment": containment_for(selected)},
            source_engine=_SQL_ENGINE, source_table=self._source_table(selected), **common,
        )

    def export_rows(self, scope: Any) -> InventoryExportRead:
        """Capture the generation-pinned SQL scan under the source generation pin."""
        rows, _generation = self._scan_listing(scope)
        return InventoryExportRead(
            rows=rows, generation_id=self.generation.generation_id,
            query_version=self.generation.query_version, observed_at=self.generation.observed_at,
        )

    def list_all_resources(self, scope: Any) -> dict[str, Any]:
        """Return the complete scoped listing from one generation-pinned SQL scan."""
        rows, generation = self._scan_listing(scope)
        availability = self.generation.family_availability()
        contracts = generation_qualified_inventory_contracts()
        return {
            "resources": rows, "total": len(rows), "groups": [], "group_total": None,
            "family_availability": availability,
            **self._source_fields(scope),
            "warnings": [*status_warnings(availability), *scope_warnings(scope)],
            "facets": facets_for_rows(rows), "represented_count": len(rows),
            "product_generation_id": generation,
            "source_engine": _SQL_ENGINE,
            "source_table": ",".join(contracts[name].table_name for name in (
                "inventory/os_observations", "inventory/resource_observations"
            )),
        }

    def list_components(self, scope: Any) -> InventoryComponentRead:
        """Return SQL components of a reconciled generation with the source's timestamp."""
        return InventoryComponentRead(
            rows=self._sql_components(scope), observed_at=self.generation.observed_at,
        )

    def list_containment(self, scope: Any) -> list[dict[str, Any]]:
        """Return SQL containment for a reconciled generation."""
        return self._sql(
            "Inventory SQL containment is unavailable", lambda: self.adapter.list_containment(scope)
        )

    def _product_generation(self) -> str:
        return self._sql(
            "Inventory SQL generation is unavailable", self.adapter.confirm_generation_visible
        )

    def os_collection(
        self, scope: Any, *, offset: int = 0, limit: int = 100,
        query: str = "", filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return the grouped OS projection: SQL group counts classified by the live catalog.

        A filtered or searched request takes exactly the path of an unfiltered one:
        ``group_page`` owns facets, matching, summaries and paging over the complete
        groups, and no per-request SQL is added.
        """
        generation = self._product_generation()
        _page, groups, counts = self._os_groups(scope)
        page = group_page(
            groups, offset, limit, query, dict(filters or {}),
            ("os_name", "os_version", "source_type", "lifecycle"), ("os_name", "os_version"),
        )
        statuses = self.generation.os_source_status(counts)
        return {
            "data": {
                **page["data"], "source_status": statuses,
                "observed_at": self.generation.observed_at,
                "query_version": self.generation.query_version,
                "generation_id": self.generation.generation_id,
                "requested_scope": scope.to_dict(),
                "scope_qualification": qualify_scope(scope),
            },
            "total": page["total"],
            "evidence": self._evidence("inventory/os_observations", bool(sum(counts.values()))),
            "warnings": [*status_warnings(statuses), *scope_warnings(scope, ("os",))],
            "product_generation_id": generation, "source_engine": _SQL_ENGINE,
            "source_table": self._source_table({"family": "os"}),
        }

    def paas_collection(
        self, scope: Any, *, offset: int = 0, limit: int = 100,
        query: str = "", filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return SQL PaaS groups with the generation's metadata and warnings.

        The complete, unfiltered, authorized groups come from one aggregate memoized by
        the full effective scope; ``group_page`` then applies the request's query,
        filters and page in Python, so no text is matched in SQL and a filtered request
        costs no more SQL than an unfiltered one.
        """
        _validate_page(offset, limit)
        every = self._aggregate(
            "paas_groups", scope, "Inventory SQL PaaS groups are unavailable",
            lambda: self.adapter.list_paas_groups(scope),
        )
        page = group_page(
            every.data["groups"], offset, limit, query, dict(filters or {}),
            ("provider", "resource_type", "sku_tier"), ("resource_type", "sku", "tier"),
        )
        groups = InventoryPaasGroupPage(
            data=page["data"], total=page["total"], row_count=every.row_count,
            generation_id=every.generation_id,
        )
        source_status = {
            "paas": {**self.generation.family_availability()["paas"], "row_count": groups.row_count}
        }
        return {
            "data": {
                **groups.data, "source_status": source_status,
                "observed_at": self.generation.observed_at,
                "query_version": self.generation.query_version,
                "generation_id": self.generation.generation_id,
                "requested_scope": scope.to_dict(),
                "scope_qualification": qualify_scope(scope),
            },
            "total": groups.total,
            "warnings": [*status_warnings(source_status), *scope_warnings(scope, ("paas",))],
            "product_generation_id": groups.generation_id,
            "source_engine": _SQL_ENGINE,
            "source_table": self._source_table({"family": "paas"}),
        }

    def os_detail(
        self, key: str, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Return an OS group detail page: SQL machine rows classified by the live catalog."""
        if len(key.split("|")) != 2:
            raise InventoryQueryUnavailableError("Inventory SQL OS group key is invalid")
        _validate_page(offset, limit)
        generation = self._product_generation()
        _page, groups, counts = self._os_groups(scope)
        group = next((item for item in groups if item["key"] == key), None)
        if group is None:
            return None
        listing = self._sql("Inventory SQL OS detail is unavailable", lambda: self.adapter.list_resources(
            scope, family="os", os_name_exact=group["os_name"],
            os_version_exact=group["os_version"], offset=offset, limit=limit,
        ))
        if listing.total != group["machine_count"]:
            raise InventoryQueryUnavailableError("Inventory SQL OS group count is inconsistent")
        published = self._sql(
            "Inventory SQL OS detail is unavailable",
            lambda: self.adapter.os_machine_rows(listing.resources),
        )
        now = self.now()
        try:
            machines = [
                classify_machine(MachineObservation.from_mapping({
                    **row, "evidence": [machine_evidence(
                        source_engine=_SQL_ENGINE, logical_table="inventory/os_observations",
                        row=row, generation=self.generation,
                    ).to_dict()],
                }), self.eol_review, now).to_dict()
                for row in published
            ]
        except (ValueError, TypeError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL OS machine row is invalid") from exc
        statuses = self.generation.os_source_status(counts)
        return {
            "data": {
                "group": group, "machines": machines, "source_status": statuses,
                "observed_at": self.generation.observed_at,
                "query_version": self.generation.query_version,
                "generation_id": self.generation.generation_id,
                "requested_scope": scope.to_dict(),
                "scope_qualification": qualify_scope(scope),
            },
            "total": group["machine_count"],
            "evidence": self._evidence("inventory/os_observations", True),
            "warnings": [*status_warnings(statuses), *scope_warnings(scope, ("os",))],
            "product_generation_id": generation, "source_engine": _SQL_ENGINE,
            "source_table": self._source_table({"family": "os"}),
        }

    def paas_detail(
        self, key: str, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Return a PaaS group detail page from the SQL group aggregate and exact SQL rows."""
        parts = key.split("|")
        if len(parts) != 3:
            raise InventoryQueryUnavailableError("Inventory SQL PaaS group key is invalid")
        _validate_page(offset, limit)
        resource_type, sku, tier = parts
        generation = self._product_generation()
        every = self._aggregate(
            "paas_groups", scope, "Inventory SQL PaaS groups are unavailable",
            lambda: self.adapter.list_paas_groups(scope),
        )
        group = next((item for item in every.data["groups"] if item["key"] == key), None)
        if group is None:
            return None
        listing = self._sql("Inventory SQL PaaS detail is unavailable", lambda: self.adapter.list_resources(
            scope, family="paas", resource_type_exact=resource_type.replace(":", "/"),
            sku=sku, tier=tier, offset=offset, limit=limit,
        ))
        if listing.total != group["resource_count"]:
            raise InventoryQueryUnavailableError("Inventory SQL PaaS group count is inconsistent")
        availability = self.generation.family_availability()["paas"]
        return {
            "data": {
                "group": group, "resources": listing.resources,
                "source_status": {"paas": {**availability, "row_count": every.row_count}},
                "observed_at": self.generation.observed_at,
                "query_version": self.generation.query_version,
                "generation_id": self.generation.generation_id,
                "requested_scope": scope.to_dict(),
                "scope_qualification": qualify_scope(scope),
            },
            "total": listing.total,
            "evidence": self._evidence("inventory/resource_observations", True),
            "warnings": [
                *status_warnings({"paas": availability}), *scope_warnings(scope, ("paas",)),
            ],
            "product_generation_id": generation, "source_engine": _SQL_ENGINE,
            "source_table": self._source_table({"family": "paas"}),
        }

    def software_detail(
        self, name: str, version: str, scope: Any, *, offset: int = 0, limit: int = 100,
    ) -> dict[str, Any] | None:
        """Return a software detail page with live mapping decisions applied in SQL."""
        _validate_page(offset, limit)
        key = f"{name}|{version}"
        collection, mapping = self._software_groups(
            scope, offset=0, limit=_NARRATIVE_SOFTWARE_GROUPS
        )
        if collection["total"] > _NARRATIVE_SOFTWARE_GROUPS:
            raise InventoryQueryUnavailableError("Inventory SQL software groups exceed their bound")
        group = next((item for item in collection["data"]["groups"] if item["key"] == key), None)
        if group is None:
            return None
        page = self._sql("Inventory SQL software detail is unavailable", lambda: self.adapter.list_software(
            scope, name=name, version=version, offset=offset, limit=limit,
            mappings=mapping.mappings,
        ))
        if self.mapping_repository.read().repository_revision != mapping.repository_revision:
            raise InventoryQueryUnavailableError("Inventory software mappings changed")
        if page.total != group["install_count"]:
            raise InventoryQueryUnavailableError("Inventory SQL software group count is inconsistent")
        provenance = {item.mapping_id: dict(item.provenance) for item in mapping.mappings}
        try:
            machines = [
                SoftwareObservation.from_mapping({
                    **{
                        field: row[field] for field in SOFTWARE_SQL_FIELDS
                        if row[field] is not None or field not in _SOFTWARE_NUMERIC_FIELDS
                    },
                    "evidence": [machine_evidence(
                        source_engine=_SQL_ENGINE,
                        logical_table="inventory/software_observations",
                        row=row, generation=self.generation,
                    ).to_dict()],
                    "mapping_provenance": provenance.get(str(row.get("mapping_id") or "")),
                }).to_dict()
                for row in page.observations
            ]
        except (ValueError, TypeError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL software row is invalid"
            ) from exc
        data = collection["data"]
        return {
            "data": {
                "group": group, "machines": machines, "source_status": data["source_status"],
                "observed_at": self.generation.observed_at,
                "query_version": self.generation.query_version,
                "generation_id": self.generation.generation_id,
                "requested_scope": scope.to_dict(),
                "scope_qualification": qualify_scope(scope),
            },
            "total": page.total,
            "evidence": self._evidence("inventory/software_observations", True),
            "warnings": collection["warnings"],
            "product_generation_id": page.generation_id,
            "source_engine": _SQL_ENGINE,
            "source_table": generation_qualified_inventory_contracts()[
                "inventory/software_observations"
            ].table_name,
        }

    def _qualified_os_group(self, key: str, scope: Any) -> InventoryOsGroupRead | None:
        """Resolve a scoped OS group from the SQL aggregate of a reconciled generation."""
        if len(key.split("|")) != 2:
            raise InventoryQueryUnavailableError("Inventory SQL OS group key is invalid")
        page = self._aggregate(
            "os_groups", scope, "Inventory SQL OS groups are unavailable",
            lambda: self.adapter.list_os_groups(scope),
        )
        group = next((item for item in page.groups if item["key"] == key), None)
        if group is None:
            return None
        return InventoryOsGroupRead(
            os_name=group["os_name"], os_version=group["os_version"],
            machine_count=group["machine_count"], observed_at=self.generation.observed_at,
        )

    def os_lifecycle_group(self, key: str, scope: Any) -> InventoryOsGroupRead | None:
        """Resolve the OS group a lifecycle confirmation targets from the SQL aggregate."""
        return self._qualified_os_group(key, scope)

    def os_lifecycle_review(self, key: str, scope: Any) -> InventoryOsLifecycleRead | None:
        """Review a group's lifecycle from its SQL name and version and the live catalog."""
        group = self._qualified_os_group(key, scope)
        if group is None:
            return None
        review = self.eol_review.review(group.os_name, group.os_version)
        return InventoryOsLifecycleRead(review=review.to_dict(), observed_at=group.observed_at)

    def narrative(self, scope: Any) -> InventoryNarrativeRead:
        """Derive the narrative from SQL group queries; citations are generation-level."""
        repository = self.mapping_repository
        mapping = repository.read()
        try:
            os_page = self._aggregate(
                "os_narrative", scope, "Inventory SQL narrative aggregates are unavailable",
                lambda: self.adapter.list_os_narrative_groups(scope),
            )
            paas = self._aggregate(
                "paas_groups", scope, "Inventory SQL narrative aggregates are unavailable",
                lambda: self.adapter.list_paas_groups(scope),
            )
            software = self._software_reader(mapping).collection(
                scope, offset=0, limit=_NARRATIVE_SOFTWARE_GROUPS
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL narrative aggregates are unavailable"
            ) from exc
        if repository.read().repository_revision != mapping.repository_revision:
            raise InventoryQueryUnavailableError("Inventory software mappings changed")
        if (
            paas.generation_id != os_page.generation_id
            or software["product_generation_id"] != os_page.generation_id
            or software["total"] > _NARRATIVE_SOFTWARE_GROUPS
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL narrative aggregates span different generations"
            )
        derived = derive_narrative(
            lifecycle=self._lifecycle(), os_source_status=self.generation.os_source_status,
            os_page=os_page, paas=paas, software=software,
        )
        evidence = [
            *self._evidence("inventory/os_observations", bool(derived["os_machine_count"])),
            *self._evidence(
                "inventory/software_observations", bool(derived["software_install_count"])
            ),
        ]
        return InventoryNarrativeRead(
            aggregates={**derived, "evidence": evidence},
            observed_at=self.generation.observed_at, query_version=self.generation.query_version,
        )



@dataclass(frozen=True)
class _LoadedProduct:
    """One verified, gate-attested generation and the port that serves it."""

    served: ReconciledInventorySqlReadPort
    manifest_hash: str


def _generation_adapter(
    reader: InventorySqlReader, generation: str, *, verifier: Any, product_root: Any,
    availability: Callable[[Any, str], Any],
) -> FabricSqlInventoryQueryAdapter:
    payloads = InventoryPayloadStore(
        product_root, cache_entries=256, cache_bytes=16 * 1024 * 1024
    )
    return FabricSqlInventoryQueryAdapter(
        reader=reader, generation=generation,
        family_availability_provider=availability,
        sql_generation_visibility_verifier=verifier,
        resource_payload_provider=payloads.read,
    )


def build_served_port(
    reader: InventorySqlReader,
    generation: str,
    served_generation: Any,
    *,
    verifier: Any,
    product_root: Any,
    eol_review: Any,
    mapping_repository: Any,
    served_options: Mapping[str, Any] | None = None,
) -> ReconciledInventorySqlReadPort:
    """Build the port that serves one generation; it holds no in-memory projection."""

    def served_availability(_scope: Any, requested: str) -> Any:
        if requested != generation:
            raise InventoryQueryUnavailableError("Inventory availability generation mismatch")
        return served_generation.family_availability()

    return ReconciledInventorySqlReadPort(
        adapter=_generation_adapter(
            reader, generation, verifier=verifier, product_root=product_root,
            availability=served_availability,
        ),
        generation=served_generation, eol_review=eol_review,
        mapping_repository=mapping_repository, **dict(served_options or {}),
    )


def build_generation_ports(
    reader: InventorySqlReader,
    generation: str,
    served_generation: Any,
    source_datasets: Callable[[], tuple[Mapping[str, Any], Mapping[str, Any]]],
    *,
    verifier: Any,
    product_root: Any,
    eol_review: Any,
    mapping_repository: Any,
) -> tuple[ReconciledInventorySqlReadPort, Callable[[], InventorySqlReadPort]]:
    """Build the served port and the lazily built checked reference for one generation.

    Used only by the publisher's candidate gate, which proves the served port against
    the reference before promotion; the API serves through ``build_served_port`` and
    never builds a reference. ``source_datasets`` returns the verified source manifest
    and its datasets; the reference (an in-memory ``InventoryService``) exists only once
    that is called and is never held by the served port.
    """
    served = build_served_port(
        reader, generation, served_generation, verifier=verifier, product_root=product_root,
        eol_review=eol_review, mapping_repository=mapping_repository,
    )

    def reference() -> InventorySqlReadPort:
        """The checked port over the in-memory projection of the verified source rows.

        The checked port compares scoped counts and every projection on each call;
        only the publisher gate runs it, and the published availability it must
        reproduce is the one the served port reports.
        """
        source_manifest, datasets = source_datasets()
        if source_manifest.get("runId") != served_generation.generation_id:
            raise InventoryQueryUnavailableError("Inventory source generation mismatch")
        source = InventoryService(
            {
                "observations": datasets["inventory/os_observations"],
                "software_observations": datasets["inventory/software_observations"],
                "resource_observations": datasets["inventory/resource_observations"],
                "source_status": {
                    str(item["source_type"]): item
                    for item in datasets["inventory/source_status"]
                },
                "software_source_status": {
                    str(item["source_type"]): item
                    for item in datasets["inventory/software_source_status"]
                },
                "generation_id": source_manifest["runId"],
                "observed_at": str(source_manifest.get("startedAt") or ""),
                "query_version": str(source_manifest.get("queryVersion") or "inventory-os-v1"),
            },
            eol_review=eol_review, mapping_repository=mapping_repository,
        )
        return InventorySqlReadPort(
            adapter=_generation_adapter(
                reader, generation, verifier=verifier, product_root=product_root,
                availability=FabricSqlInventoryAvailability(
                    reader=reader, generation=generation, source=source,
                    published_software_counts=True,
                    availability=served_generation.family_availability,
                ),
            ),
            source=InventoryReadPort(source),
        )

    return served, reference


def inventory_product_provider(
    authority: InventoryProductAuthority,
    raw_reader: Any,
    *,
    source_root: Path | str,
    eol_review: Any,
    mapping_repository: Any,
    pointer_ttl_seconds: float = 30.0,
    failure_ttl_seconds: float = 10.0,
    monotonic: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] | None = None,
) -> Callable[[], ReconciledInventorySqlReadPort]:
    """Cache two verified immutable products, never pointer or initialization failures.

    A qualified pointer is reused only while ``current.json`` still has the ETag it
    was qualified with (one metadata read per request) and for at most
    ``pointer_ttl_seconds``; any change or expiry re-reads and re-qualifies it.

    A generation is served only when the publisher's candidate gate attested it
    (``generations/<id>/gate-results/passed.json`` bound to the manifest hash and a
    sufficient gate version) and it is fully visible in SQL (schema and per-table row
    counts equal the manifest), checked once per generation per process. Nothing is
    reconciled per replica. A failed load is remembered for ``failure_ttl_seconds`` so a
    generation that is not yet visible does not repeat its checks on every request.
    """
    if raw_reader is None:
        raise InventoryQueryUnavailableError("Inventory SQL endpoint is unavailable")
    reader = InventorySqlReader(raw_reader)
    verifier = FabricSqlInventoryGenerationVerifier(reader=reader, authority=authority)
    lock = threading.Lock()
    pointer_memo: list[tuple[str, float, Any]] = []
    failures: dict[str, tuple[float, BaseException]] = {}
    probe_etag = getattr(authority, "probe_pointer_etag", None)

    def read_pointer() -> tuple[Any, str | None]:
        if callable(probe_etag) and pointer_ttl_seconds > 0:
            etag = probe_etag()
            with lock:
                if (
                    etag is not None and pointer_memo and pointer_memo[0][0] == etag
                    and monotonic() - pointer_memo[0][1] < pointer_ttl_seconds
                ):
                    return pointer_memo[0][2], etag
        snapshot = authority.read_pointer()
        with lock:
            pointer_memo.clear()
            if snapshot.pointer is not None and snapshot.etag:
                pointer_memo.append((snapshot.etag, monotonic(), snapshot.pointer))
        return snapshot.pointer, snapshot.etag

    @lru_cache(maxsize=2)
    def load(generation: str) -> _LoadedProduct:
        try:
            attestation = authority.read_gate_attestation(generation)
        except (ProductReadError, AzureError, OSError) as exc:
            _LOGGER.warning("inventory_generation_unattested generation=%s", generation)
            raise InventoryQueryUnavailableError(
                "Inventory product gate attestation is unavailable"
            ) from exc
        manifest = verifier.manifest_for(generation)
        if manifest.product_hash != attestation.product_hash:
            raise InventoryQueryUnavailableError("Inventory product gate attestation is unavailable")
        served_generation = read_served_generation(
            manifest, product_root=authority.product_root, source_root=source_root,
        )
        served = build_served_port(
            reader, generation, served_generation, verifier=verifier,
            product_root=authority.product_root, eol_review=eol_review,
            mapping_repository=mapping_repository,
            served_options={} if now is None else {"now": now},
        )
        _LOGGER.info(
            "inventory_generation_attested generation=%s gate_version=%d mode=%s",
            generation, attestation.gate_version, attestation.mode,
        )
        return _LoadedProduct(served=served, manifest_hash=manifest.product_hash)

    def load_or_remember_failure(generation: str) -> _LoadedProduct:
        """Load under the caller's lock, replaying a recent failure instead of re-verifying."""
        recent = failures.get(generation)
        if recent is not None:
            if monotonic() < recent[0]:
                stored = recent[1]
                error = InventoryQueryUnavailableError(
                    str(stored) if isinstance(stored, InventoryQueryUnavailableError)
                    else "Inventory product evidence is unavailable"
                )
                error.__cause__ = stored if not isinstance(
                    stored, InventoryQueryUnavailableError
                ) else stored.__cause__
                raise error
            del failures[generation]
        try:
            product = load(generation)
        except (InventoryQueryUnavailableError, ProductReadError, AzureError, OSError,
                ValueError, TypeError) as exc:
            _release_frames(exc)
            failures[generation] = (monotonic() + failure_ttl_seconds, exc)
            while len(failures) > 2:
                failures.pop(next(iter(failures)))
            raise
        failures.pop(generation, None)
        return product

    def get() -> ReconciledInventorySqlReadPort:
        try:
            pointer, _etag = read_pointer()
            if pointer is None:
                raise InventoryQueryUnavailableError("No active inventory product")
            with lock:
                product = load_or_remember_failure(pointer.active_generation)
            if product.served.generation.generation_id != pointer.source_generation:
                raise InventoryQueryUnavailableError("Inventory pointer source changed")
        except (ProductReadError, AzureError, OSError, ValueError, TypeError) as exc:
            raise InventoryQueryUnavailableError("Inventory product evidence is unavailable") from exc
        return product.served

    return get


def _release_frames(exc: BaseException | None) -> None:
    """Drop tracebacks so a remembered failure never pins estate-sized row sets."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        exc.__traceback__ = None
        exc = exc.__cause__ or exc.__context__


def build_inventory_sql_adapter(
    publisher: Any,
    raw_reader: Any,
    *,
    expected_generation: str = "",
    metrics: Any = None,
) -> FabricSqlInventoryQueryAdapter | None:
    """Build a scan-only SQL reader after verifying the active product's visibility.

    Family availability and software source status are deliberately not wired:
    the caller (domain refresh) only scans resource identities, and those
    providers need an in-memory source this path does not load.
    """
    pointer = publisher.read_pointer().pointer
    if pointer is None:
        return None
    if expected_generation and pointer.active_generation != expected_generation:
        raise InventoryQueryUnavailableError("Inventory product changed before reader setup")
    if raw_reader is None:
        raise InventoryQueryUnavailableError("Active inventory product requires the Fabric SQL endpoint")
    reader = InventorySqlReader(raw_reader)
    visibility = FabricSqlInventoryGenerationVerifier(reader=reader, publisher=publisher)
    if not visibility(pointer.active_generation):
        raise InventoryQueryUnavailableError("Active inventory product is not fully visible in Fabric SQL")

    def active_generation() -> str:
        if expected_generation:
            return expected_generation
        try:
            active = publisher.read_pointer().pointer
        except ProductPublicationSafetyError as exc:
            raise InventoryQueryUnavailableError("Inventory product pointer is unavailable") from exc
        if active is None:
            raise InventoryQueryUnavailableError("No active inventory product generation")
        return active.active_generation

    return FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=active_generation,
        sql_generation_visibility_verifier=visibility,
        resource_payload_provider=InventoryPayloadStore(publisher.product_root).read,
        metrics=metrics,
    )
