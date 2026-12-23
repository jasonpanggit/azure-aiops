from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
    AcquisitionOutcome,
    AcquisitionSuccess,
    PagingProof,
    ProviderQueryError,
    classify_provider_error,
    event_watermark,
    safe_error_summary,
)

from .azure_clients import (
    AzureCliArgClient,
    AzureCostManagementClient,
    AzureMcpClient,
    AzureResourceGraphClient,
    CostQueryResult,
    PagedArgQueryResult,
)
from .query_catalog import (
    MONITOR_LINEAGE_NAME,
    MonitorLineageSendPermit,
    MonitorLineageSourceBinding,
    is_monitor_lineage_spec,
)
from .query_contract import QuerySpec

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _UnexpectedMonitorFailure(AcquisitionFailure):
    reason: Literal["unexpected_private_failure"] = "unexpected_private_failure"


@dataclass
class AzureResourceGraphSource:
    mcp: AzureMcpClient | None
    arg: AzureCliArgClient | AzureResourceGraphClient
    tenant_id: str = ""
    max_workers: int = 5
    management_group_ids: tuple[str, ...] = ()
    connection_id: str = ""
    discovery_timeout_seconds: float = 120
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    retirement_safe_partitioning: bool = False
    monitor_lineage_binding: MonitorLineageSourceBinding | None = None

    def list_subscriptions(self) -> list[dict]:
        if self.mcp is None:
            return []
        return self.mcp.list_subscriptions(self.tenant_id)

    def fetch(
        self,
        specs: Sequence[QuerySpec],
        subscription_ids: list[str],
        *,
        monitor_permit: MonitorLineageSendPermit | None = None,
    ) -> dict[str, AcquisitionOutcome]:
        """Return one typed outcome per executable query specification."""

        if not specs:
            return {}
        workers = max(1, min(self.max_workers, len(specs)))
        results: dict[str, AcquisitionOutcome] = {}
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="arg-query")
        attempted_at_by_name: dict[str, datetime] = {}
        scope_by_name: dict[str, tuple[str, ...]] = {}
        executable_specs = []
        for spec in specs:
            if (
                not is_monitor_lineage_spec(spec)
                and spec.scope == "management_groups"
                and not self.management_group_ids
            ):
                continue
            executable_specs.append(spec)
            attempted_at_by_name[spec.name] = self.clock()
            scope_by_name[spec.name] = tuple(
                sorted(
                    self.management_group_ids
                    if spec.scope == "management_groups"
                    else subscription_ids
                )
            )
        futures = {
            executor.submit(
                self._query_with_metadata,
                spec,
                list(scope_by_name[spec.name]),
                **({"monitor_permit": monitor_permit} if is_monitor_lineage_spec(spec) else {}),
            ): spec
            for spec in executable_specs
        }
        try:
            # Bound the whole discovery batch as well as each individual CLI
            # invocation; a provider can otherwise leave a future unresolved.
            timeout = self.discovery_timeout_seconds
            if (
                len(executable_specs) == 1 and is_monitor_lineage_spec(executable_specs[0])
                and type(monitor_permit) is MonitorLineageSendPermit
            ):
                timeout = min(timeout, monitor_permit.remaining_time())
            for future in as_completed(futures, timeout=timeout):
                spec = futures[future]
                completed_at = self.clock()
                try:
                    query_result = future.result()
                    rows = tuple(query_result.rows)
                    outcome = AcquisitionSuccess(
                        connection_id=self.connection_id,
                        query_name=spec.name,
                        source_family=getattr(spec, "source_family", "") or spec.name,
                        scope=scope_by_name[spec.name],
                        attempted_at=attempted_at_by_name[spec.name],
                        completed_at=completed_at,
                        paging=PagingProof(
                            pages_fetched=query_result.pages_fetched,
                            page_size=query_result.page_size,
                            max_pages=query_result.max_pages,
                            row_count=len(rows),
                            complete=query_result.complete,
                            provider_verified=query_result.provider_verified,
                            hash_partition_counts=query_result.hash_partition_counts,
                            hash_partition_initial_total=query_result.hash_partition_initial_total,
                            hash_partition_final_total=query_result.hash_partition_final_total,
                            provider_count_conflict=query_result.provider_count_conflict,
                        ),
                        watermark=event_watermark(rows),
                        sequence=f"{spec.version}:{query_result.pages_fetched}:{len(rows)}",
                        rows=rows,
                        query_execution=(
                            query_result.query_execution
                            if type(self.arg) is AzureResourceGraphClient
                            else None
                        ),
                    )
                    if is_monitor_lineage_spec(spec):
                        if type(monitor_permit) is not MonitorLineageSendPermit:
                            raise ProviderQueryError(AcquisitionFailureCode.AUTHORIZATION_FAILED)
                        try:
                            monitor_permit.assert_response_current()
                        except TimeoutError:
                            raise ProviderQueryError(AcquisitionFailureCode.PROVIDER_TIMEOUT) from None
                        except (PermissionError, RuntimeError):
                            raise ProviderQueryError(AcquisitionFailureCode.AUTHORIZATION_FAILED) from None
                    results[spec.name] = outcome
                except Exception as exc:
                    if is_monitor_lineage_spec(spec):
                        results[spec.name] = self._monitor_failure(
                            attempted_at_by_name[spec.name], completed_at, scope_by_name[spec.name],
                            exc.code if type(exc) is ProviderQueryError else None,
                        )
                        continue
                    logger.warning(
                        "ARG acquisition failed for query %s; protected details follow",
                        spec.name,
                        exc_info=True,
                    )
                    code = classify_provider_error(exc)
                    results[spec.name] = AcquisitionFailure(
                        connection_id=self.connection_id,
                        query_name=spec.name,
                        source_family=getattr(spec, "source_family", "") or spec.name,
                        scope=scope_by_name[spec.name],
                        attempted_at=attempted_at_by_name[spec.name],
                        completed_at=completed_at,
                        error_code=code,
                        error_summary=safe_error_summary(code),
                    )
        except FutureTimeoutError:
            if monitor_permit is not None:
                monitor_permit.revoke()
            for future, spec in futures.items():
                if spec.name in results:
                    continue
                future.cancel()
                if is_monitor_lineage_spec(spec):
                    results[spec.name] = self._monitor_failure(
                        attempted_at_by_name[spec.name], self.clock(), scope_by_name[spec.name],
                        AcquisitionFailureCode.PROVIDER_TIMEOUT,
                    )
                    continue
                code = classify_provider_error(TimeoutError())
                results[spec.name] = AcquisitionFailure(
                    connection_id=self.connection_id,
                    query_name=spec.name,
                    source_family=getattr(spec, "source_family", "") or spec.name,
                    scope=scope_by_name[spec.name],
                    attempted_at=attempted_at_by_name[spec.name],
                    completed_at=self.clock(),
                    error_code=code,
                    error_summary=safe_error_summary(code),
                )
        finally:
            if monitor_permit is not None:
                monitor_permit.revoke()
            # A provider subprocess can outlive its caller despite its own
            # timeout. Do not wait for that worker before returning the sync.
            executor.shutdown(wait=False)
        return results

    def _monitor_failure(
        self, attempted_at: datetime, completed_at: datetime, scope: tuple[str, ...],
        code: AcquisitionFailureCode | None,
    ) -> AcquisitionFailure:
        normalized = type(code) is AcquisitionFailureCode
        logger.warning(
            "Private Monitor acquisition unavailable: %s",
            code.value if normalized else "unexpected_private_failure",
        )
        safe_code = code if normalized else AcquisitionFailureCode.PROVIDER_UNAVAILABLE
        binding = self.monitor_lineage_binding
        outcome_type = AcquisitionFailure if normalized else _UnexpectedMonitorFailure
        return outcome_type(
            connection_id=self.connection_id,
            query_name=MONITOR_LINEAGE_NAME,
            source_family=MONITOR_LINEAGE_NAME,
            scope=scope if binding is not None and scope == (binding.subscription_id,) else (),
            attempted_at=attempted_at,
            completed_at=completed_at,
            error_code=safe_code,
            error_summary=safe_error_summary(safe_code),
        )

    def _query_with_metadata(
        self,
        spec: Any,
        scope_ids: list[str],
        *,
        monitor_permit: MonitorLineageSendPermit | None = None,
    ) -> PagedArgQueryResult:
        if is_monitor_lineage_spec(spec):
            binding = self.monitor_lineage_binding
            if (
                type(self.arg) is not AzureResourceGraphClient
                or type(binding) is not MonitorLineageSourceBinding
                or type(monitor_permit) is not MonitorLineageSendPermit
                or monitor_permit.binding is not binding
                or monitor_permit.spec != spec
                or self.retirement_safe_partitioning
                or binding.connection_id != self.connection_id
                or binding.tenant_id != self.tenant_id
                or spec.scope != "subscriptions"
                or scope_ids != [binding.subscription_id]
            ):
                raise ProviderQueryError(AcquisitionFailureCode.MALFORMED_RESPONSE)
            result = self.arg.query_monitor_lineage_one_page(spec, scope_ids, permit=monitor_permit)
            if isinstance(result, AcquisitionFailureCode):
                raise ProviderQueryError(result)
            return result
        query_with_metadata = (
            getattr(self.arg, "query_partitioned_with_metadata", None)
            if self.retirement_safe_partitioning
            else None
        )
        if not callable(query_with_metadata):
            query_with_metadata = getattr(self.arg, "query_with_metadata", None)
        if callable(query_with_metadata):
            result = query_with_metadata(spec, scope_ids)
            if not isinstance(result, PagedArgQueryResult):
                raise TypeError("ARG client returned invalid paging metadata")
            if not result.complete:
                raise RuntimeError("ARG query paging incomplete")
            return result

        # Compatibility for test doubles and custom readers that predate the
        # paging-proof API. This proves only one adapter-returned page and is
        # not used by the production ARG clients.
        rows = self.arg.query(spec, scope_ids)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise TypeError("ARG client returned an invalid page")
        return PagedArgQueryResult(
            rows=tuple(rows),
            pages_fetched=1,
            page_size=max(1, len(rows)),
            max_pages=1,
            complete=True,
            provider_verified=False,
        )


@dataclass
class CostActualsSource:
    """Fetches Azure Cost Management actuals, independent of ARG discovery.

    Cost Management is a distinct Azure API/service (billing) with its own
    throttling and outage characteristics. It is intentionally kept as a
    separate adapter from :class:`AzureResourceGraphSource` (semantic graph
    discovery) so ingestion can treat it as an optional, best-effort side
    channel rather than a dependency of graph discovery.
    """

    cost: AzureCostManagementClient | None = None

    def fetch_with_status(
        self,
        subscription_ids: list[str],
        *,
        end: datetime,
        lookback: timedelta,
    ) -> CostQueryResult:
        """Return cost rows with explicit per-subscription completion evidence."""
        if self.cost is None:
            raise RuntimeError("Cost Management client is unavailable")
        return self.cost.query_actual_costs_with_status(
            subscription_ids, end=end, lookback=lookback
        )

    def fetch(
        self,
        subscription_ids: list[str],
        *,
        end: datetime,
        lookback: timedelta,
    ) -> list[dict]:
        if self.cost is None:
            return []
        return self.cost.query_actual_costs(
            subscription_ids,
            end=end,
            lookback=lookback,
        )
