"""Scope-enforced OS inventory endpoints."""

from __future__ import annotations

import hmac
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response

from intelligence.inventory.eol_repository import (
    CatalogRevisionConflict,
    DuplicateCatalogConfirmation,
)
from intelligence.inventory.eol_review import normalize_os_key
from intelligence.inventory.mapping_repository import (
    MappingNotFound,
    MappingRevisionConflict,
    MappingStatusConflict,
)
from intelligence.inventory.narrative import build_inventory_narrative
from intelligence.inventory.service import InventoryService
from storage.locking import RunLock, RunLockContended
from storage.onelake_documents import DocumentSnapshot, OneLakeDocumentStore
from storage.renewing_run import renewing_run_lock

from ..dependencies import Context, OperatePrincipal, Page, ReadScope
from ..errors import ApiError, ErrorCode
from ..evidence import Evidence, envelope
from ..models import (
    EOLConfirmationRequest,
    SoftwareMappingDecisionRequest,
    SoftwareMappingPathDecisionRequest,
)

router = APIRouter(prefix="/api/v1", tags=["inventory"])
_GROUP_KEY = re.compile(r"^[^|/\\]{1,120}\|[^|/\\]{1,120}$")
_PAAS_GROUP_KEY = re.compile(r"^[^|/\\]{1,160}\|[^|/\\]{1,120}\|[^|/\\]{1,120}$")
_REFRESH_RUN_PREFIX = "refresh-"
_TERMINAL_JOB_STATUSES = {
    "Succeeded",
    "Failed",
    "Stopped",
    "TimedOut",
    "Cancelled",
    "Canceled",
}
_DISPATCH_STATE_DOCUMENT = "state/inventory-dispatch.json"


def _dispatch_started_at() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _save_dispatch_state(
    documents: OneLakeDocumentStore,
    snapshot: DocumentSnapshot,
    state: dict[str, str],
    assert_dispatch_lock: Callable[[], None],
) -> DocumentSnapshot:
    if snapshot.etag is None:
        return documents.create_only(
            _DISPATCH_STATE_DOCUMENT,
            state,
            before_commit=assert_dispatch_lock,
        )
    return documents.replace_if_match(
        _DISPATCH_STATE_DOCUMENT,
        state,
        expected_etag=snapshot.etag,
        before_commit=assert_dispatch_lock,
    )


def _service(context: Context) -> InventoryService:
    service = context.resolve_provider("inventory")
    if not isinstance(service, InventoryService):
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "The inventory provider has no loaded snapshot",
            {"capability": "inventory", "provider_state": "unavailable"},
        )
    return service


def _evidence(service: InventoryService) -> Evidence:
    return Evidence(
        source_engine="intelligence.inventory.InventoryService",
        source_table="inventory/os_observations",
        timestamp=service.observed_at,
        confidence="high",
    )


def _software_evidence(service: InventoryService) -> Evidence:
    return Evidence(
        source_engine="intelligence.inventory.InventoryService",
        source_table="inventory/software_observations",
        timestamp=service.observed_at,
        confidence="high",
    )


def _resource_evidence(service: InventoryService) -> Evidence:
    return Evidence(
        source_engine="intelligence.inventory.InventoryService",
        source_table="inventory/resource_observations",
        timestamp=service.observed_at,
        confidence="high",
    )


def _refresh_execution_view(execution: dict[str, str]) -> dict[str, Any]:
    raw_status = execution["status"]
    if raw_status == "Succeeded":
        status = "succeeded"
    elif raw_status in _TERMINAL_JOB_STATUSES:
        status = "failed"
    else:
        status = "running"
    view: dict[str, Any] = {
        "run_id": f"{_REFRESH_RUN_PREFIX}{execution['execution']}",
        "execution": execution["execution"],
        "status": status,
        "started_at": execution.get("started_at") or None,
        "finished_at": execution.get("finished_at") or None,
        "duration_seconds": None,
    }
    if status == "succeeded":
        view["result"] = {"status": "completed", "execution": execution["execution"]}
    elif status == "failed":
        view["error"] = "Inventory publication Job execution did not succeed"
    return view


def _lifecycle_evidence(service: InventoryService) -> Evidence:
    return Evidence(
        source_engine="intelligence.inventory.EOLReviewService",
        source_table="inventory/lifecycle_reviews",
        timestamp=service.observed_at,
        confidence="high",
    )


def _authorize_trigger(request: Request) -> None:
    """Authorize a system-to-system refresh caller via the shared trigger secret."""

    expected = os.environ.get("AIOPS_REFRESH_TRIGGER_SECRET", "").strip()
    if not expected:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "AIOPS_REFRESH_TRIGGER_SECRET is not configured for this deployment",
            {"capability": "inventory", "provider_state": "unconfigured"},
        )
    provided = request.headers.get("x-aiops-trigger-secret", "")
    if not hmac.compare_digest(provided, expected):
        raise ApiError(ErrorCode.UNAUTHENTICATED, "Invalid trigger secret")


@router.post(
    "/inventory/refresh",
    status_code=202,
    summary="Trigger an inventory acquisition/publication run",
)
def trigger_inventory_refresh(request: Request, response: Response) -> dict[str, Any]:
    """Start or adopt the configured Job and return its durable execution ID."""
    _authorize_trigger(request)

    job_id = os.environ.get("AIOPS_INVENTORY_PUBLICATION_JOB_ID", "").strip()
    subscription_id = os.environ.get("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", "").strip()
    identity_client_id = os.environ.get("AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID", "").strip()
    from ..inventory_publication_job import validate_job_resource_id

    try:
        if not subscription_id or UUID(identity_client_id).int == 0:
            raise ValueError("Missing inventory Job setup binding")
        validate_job_resource_id(job_id, subscription_id)
    except ValueError as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Inventory publication Job is not configured for this deployment",
            {"capability": "inventory", "provider_state": "unconfigured"},
        ) from exc

    lock_root = os.environ.get("AIOPS_HOME", "").strip()
    if not lock_root:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Inventory dispatch coordination is not configured",
            {"capability": "inventory", "provider_state": "unconfigured"},
        )
    try:
        from ..inventory_publication_job import (
            InventoryPublicationJobStartRejected,
            get_inventory_publication_execution,
            get_inventory_publication_start_operation,
            start_inventory_publication_job,
        )

        with renewing_run_lock(
            RunLock(lock_root, lock_document="state/inventory-dispatch.lock"),
            lease_name="inventory dispatch lease",
        ) as dispatch_lock:
            documents = OneLakeDocumentStore(lock_root)
            state_snapshot = documents.read_snapshot(
                _DISPATCH_STATE_DOCUMENT, max_bytes=4096
            )
            state = state_snapshot.payload
            phase = state.get("phase")
            if state_snapshot.etag is not None and phase is None:
                raise RuntimeError("Inventory dispatch record is invalid")
            if phase not in {
                None,
                "rejected",
                "starting",
                "operation",
                "resolving",
                "started",
            }:
                raise RuntimeError("Inventory dispatch record is invalid")
            if phase is not None and state.get("job_id") != job_id:
                raise RuntimeError("Inventory dispatch record belongs to a different Job")
            if phase == "starting":
                raise ApiError(
                    ErrorCode.CONFLICT,
                    "A previous inventory Job start is unresolved; refusing to "
                    "start a duplicate execution",
                    {"capability": "inventory", "provider_state": "uncertain"},
                )
            if phase == "operation":
                started_at = state.get("started_at")
                location = state.get("operation")
                if not isinstance(started_at, str) or not isinstance(location, str):
                    raise RuntimeError("Inventory dispatch operation is invalid")
                execution_name = get_inventory_publication_start_operation(
                    job_id, location, subscription_id=subscription_id
                )
                if execution_name is None:
                    raise ApiError(
                        ErrorCode.CONFLICT,
                        "A previous inventory Job start is still being resolved",
                        {"capability": "inventory", "provider_state": "uncertain"},
                    )
                state_snapshot = _save_dispatch_state(
                    documents,
                    state_snapshot,
                    {
                        "phase": "resolving",
                        "job_id": job_id,
                        "started_at": started_at,
                        "execution": execution_name,
                    },
                    dispatch_lock.assert_held,
                )
                state = state_snapshot.payload
                phase = "resolving"

            if phase == "resolving":
                started_at = state.get("started_at")
                execution_name = state.get("execution")
                if not isinstance(started_at, str) or not isinstance(execution_name, str):
                    raise RuntimeError("Inventory dispatch operation is invalid")
                execution = get_inventory_publication_execution(
                    job_id, execution_name, subscription_id=subscription_id
                )
                if execution is None:
                    raise ApiError(
                        ErrorCode.CONFLICT,
                        "The previous inventory Job execution is not yet available",
                        {"capability": "inventory", "provider_state": "uncertain"},
                    )
                _save_dispatch_state(
                    documents,
                    state_snapshot,
                    {
                        "phase": "started",
                        "job_id": job_id,
                        "started_at": started_at,
                        "execution": execution_name,
                    },
                    dispatch_lock.assert_held,
                )
                dispatch_lock.assert_held()
                response.status_code = 200
                return {
                    **_refresh_execution_view(execution),
                    "adopted_existing_run": True,
                }

            if phase == "started":
                execution_name = state.get("execution")
                if not isinstance(execution_name, str) or not execution_name:
                    raise RuntimeError("Inventory dispatch record is invalid")
                execution = get_inventory_publication_execution(
                    job_id,
                    execution_name,
                    subscription_id=subscription_id,
                )
                if execution is None:
                    raise ApiError(
                        ErrorCode.CONFLICT,
                        "The previous inventory Job execution is not yet available",
                        {"capability": "inventory", "provider_state": "uncertain"},
                    )
                if execution["status"] not in _TERMINAL_JOB_STATUSES:
                    dispatch_lock.assert_held()
                    response.status_code = 200
                    return {
                        **_refresh_execution_view(execution),
                        "adopted_existing_run": True,
                    }

            def persist_start_intent() -> None:
                nonlocal state_snapshot
                dispatch_lock.assert_held()
                state_snapshot = _save_dispatch_state(
                    documents,
                    state_snapshot,
                    {
                        "phase": "starting",
                        "job_id": job_id,
                        "started_at": _dispatch_started_at(),
                    },
                    dispatch_lock.assert_held,
                )

            def persist_operation(location: str) -> None:
                nonlocal state_snapshot
                state_snapshot = _save_dispatch_state(
                    documents,
                    state_snapshot,
                    {
                        "phase": "operation",
                        "job_id": job_id,
                        "started_at": state_snapshot.payload["started_at"],
                        "operation": location,
                    },
                    dispatch_lock.assert_held,
                )

            try:
                execution = start_inventory_publication_job(
                    job_id,
                    subscription_id=subscription_id,
                    before_start=persist_start_intent,
                    on_operation=persist_operation,
                )
            except InventoryPublicationJobStartRejected:
                _save_dispatch_state(
                    documents,
                    state_snapshot,
                    {"phase": "rejected", "job_id": job_id},
                    dispatch_lock.assert_held,
                )
                raise
            started_at = state_snapshot.payload.get("started_at")
            if not isinstance(started_at, str) or not started_at:
                started_at = execution.get("started_at") or _dispatch_started_at()
            state_snapshot = _save_dispatch_state(
                documents,
                state_snapshot,
                {
                    "phase": "started",
                    "job_id": job_id,
                    "started_at": started_at,
                    "execution": execution["execution"],
                },
                dispatch_lock.assert_held,
            )
            dispatch_lock.assert_held()
    except RunLockContended as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "An inventory publication is already running",
            {"capability": "inventory", "provider_state": "running"},
        ) from exc
    except (RuntimeError, ValueError) as exc:
        raise ApiError(
            ErrorCode.UPSTREAM_UNAVAILABLE,
            "The inventory publication Job could not be started or verified",
            {"capability": "inventory", "provider_state": "unavailable"},
        ) from exc
    adopted = execution.get("adopted_existing_run") == "true"
    if adopted:
        response.status_code = 200
    return {
        **_refresh_execution_view(execution),
        "adopted_existing_run": adopted,
    }


@router.get(
    "/inventory/refresh/{run_id}",
    summary="Inventory refresh run status",
)
def inventory_refresh_status(request: Request, run_id: str) -> dict[str, Any]:
    """Read the status of a persisted Container Apps Job execution."""

    _authorize_trigger(request)
    from ..inventory_publication_job import (
        get_inventory_publication_execution,
        get_latest_inventory_publication_execution,
    )

    job_id = os.environ.get("AIOPS_INVENTORY_PUBLICATION_JOB_ID", "").strip()
    subscription_id = os.environ.get("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", "").strip()
    try:
        if run_id in {"latest", "current"}:
            execution = get_latest_inventory_publication_execution(
                job_id,
                subscription_id=subscription_id,
            )
        elif run_id.startswith(_REFRESH_RUN_PREFIX):
            execution_name = run_id[len(_REFRESH_RUN_PREFIX) :]
            execution = get_inventory_publication_execution(
                job_id,
                execution_name,
                subscription_id=subscription_id,
            )
        else:
            execution = None
    except (RuntimeError, ValueError) as exc:
        raise ApiError(
            ErrorCode.UPSTREAM_UNAVAILABLE,
            "The inventory publication execution status is unavailable",
            {"capability": "inventory", "provider_state": "unavailable"},
        ) from exc
    if execution is None:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            "Unknown inventory refresh run",
            {"capability": "inventory", "run_id": run_id},
        )
    return _refresh_execution_view(execution)


@router.get("/inventory/os", summary="Grouped operating-system inventory")
def os_inventory(context: Context, scope: ReadScope, page: Page) -> dict[str, Any]:
    service = _service(context)
    result = service.collection(scope, offset=page.offset, limit=page.limit)
    return envelope(
        result["data"],
        evidence=_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=result["data"]["query_version"],
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )


@router.get(
    "/inventory/os/{group_key:path}/lifecycle",
    summary="Review lifecycle candidates for an OS inventory group",
)
def os_lifecycle_review(
    group_key: str, context: Context, scope: ReadScope
) -> dict[str, Any]:
    if not _GROUP_KEY.fullmatch(group_key):
        raise ApiError(ErrorCode.INVALID_REQUEST, "Invalid OS inventory group key")
    service = _service(context)
    result = service.lifecycle_review(group_key, scope)
    if result is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No OS inventory group matches this scope")
    return envelope(
        result,
        evidence=_lifecycle_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=str(result.get("catalog_revision", "")),
    )


@router.post(
    "/inventory/os/{group_key:path}/lifecycle/confirm",
    summary="Confirm an OS lifecycle candidate or manual date",
)
def confirm_os_lifecycle(
    group_key: str,
    payload: EOLConfirmationRequest,
    context: Context,
    scope: ReadScope,
    principal: OperatePrincipal,
) -> dict[str, Any]:
    if not _GROUP_KEY.fullmatch(group_key):
        raise ApiError(ErrorCode.INVALID_REQUEST, "Invalid OS inventory group key")
    operate_scope = context.authorizer.effective_scope(principal, "operate", scope)
    service = _service(context)
    detail = service.detail(group_key, operate_scope)
    if detail is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No OS inventory group matches this scope")
    group = detail["data"]["group"]
    expected_key = normalize_os_key(group["os_name"], group["os_version"])
    if payload.normalized_os_key != expected_key:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            "normalized_os_key must exactly match the reviewed OS",
        )
    try:
        result = service.eol_review.confirm(
            os_name=group["os_name"],
            os_version=group["os_version"],
            normalized_os_key=payload.normalized_os_key,
            expected_revision=payload.expected_revision,
            reviewer=principal.subject,
            candidate_id=payload.candidate_id,
            manual_date=payload.manual_date,
            support_channel=payload.support_channel,
        )
    except CatalogRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "The lifecycle catalog changed; refresh candidates before confirming",
            {"expected_revision": exc.expected, "current_revision": exc.current},
        ) from exc
    except DuplicateCatalogConfirmation as exc:
        raise ApiError(ErrorCode.CONFLICT, str(exc)) from exc
    return envelope(
        result.to_dict(),
        evidence=_lifecycle_evidence(service),
        scope=operate_scope.to_dict(),
        knowledge_version=str(result.catalog_revision),
    )


@router.get("/inventory/os/{group_key:path}", summary="Machines in an OS inventory group")
def os_inventory_detail(
    group_key: str, context: Context, scope: ReadScope, page: Page
) -> dict[str, Any]:
    if not _GROUP_KEY.fullmatch(group_key):
        raise ApiError(ErrorCode.INVALID_REQUEST, "Invalid OS inventory group key")
    service = _service(context)
    result = service.detail(group_key, scope, offset=page.offset, limit=page.limit)
    if result is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No OS inventory group matches this scope")
    return envelope(
        result["data"],
        evidence=_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=result["data"]["query_version"],
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )


@router.get("/inventory/software", summary="Grouped installed-software inventory")
def software_inventory(context: Context, scope: ReadScope, page: Page) -> dict[str, Any]:
    result = context.inventory_read_port().software_collection(
        scope, offset=page.offset, limit=page.limit
    )
    return envelope(
        result["data"],
        evidence=Evidence(
            source_engine=result["source_engine"],
            source_table=result["source_table"],
            timestamp=result["data"]["observed_at"],
            confidence="high",
        ),
        scope=scope.to_dict(),
        knowledge_version=result["data"]["query_version"],
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )


@router.get(
    "/inventory/narrative",
    summary="Narrate scoped inventory risk aggregates",
)
def inventory_narrative(context: Context, scope: ReadScope) -> dict[str, Any]:
    """Return deterministic inventory facts plus optional Foundry narration."""
    service = _service(context)
    result = build_inventory_narrative(service, scope, context.foundry_agent())
    return envelope(
        result["data"],
        evidence=_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=service.query_version,
        warnings=result["warnings"],
    )


@router.get("/inventory/paas", summary="Grouped PaaS resource inventory")
def paas_inventory(context: Context, scope: ReadScope, page: Page) -> dict[str, Any]:
    service = _service(context)
    result = service.paas_collection(scope, offset=page.offset, limit=page.limit)
    return envelope(
        result["data"],
        evidence=_resource_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=result["data"]["query_version"],
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )


@router.get("/inventory/paas/{group_key:path}", summary="Resources in a PaaS inventory group")
def paas_inventory_detail(
    group_key: str, context: Context, scope: ReadScope, page: Page
) -> dict[str, Any]:
    if not _PAAS_GROUP_KEY.fullmatch(group_key):
        raise ApiError(ErrorCode.INVALID_REQUEST, "Invalid PaaS inventory group key")
    service = _service(context)
    result = service.paas_detail(group_key, scope, offset=page.offset, limit=page.limit)
    if result is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No PaaS inventory group matches this scope")
    return envelope(
        result["data"],
        evidence=_resource_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=result["data"]["query_version"],
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )


@router.get("/inventory/resources", summary="Scoped cross-family inventory resources")
def inventory_resources(context: Context, scope: ReadScope, page: Page) -> dict[str, Any]:
    result = context.inventory_read_port().list_resources(
        scope,
        offset=page.offset,
        limit=page.limit,
    )
    query_version = result["query_version"]
    return envelope(
        {
            "resources": result["resources"],
            "family_availability": result["family_availability"],
            "requested_scope": scope.to_dict(),
            "query_version": query_version,
        },
        evidence=Evidence(
            source_engine=result["source_engine"],
            source_table=result["source_table"],
            timestamp=result["observed_at"],
            confidence="high",
        ),
        scope=scope.to_dict(),
        knowledge_version=query_version,
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )


@router.get(
    "/inventory/software/mappings",
    summary="List software normalization mappings for the authorized scope",
)
def software_mapping_list(
    context: Context, scope: ReadScope, page: Page
) -> dict[str, Any]:
    service = _service(context)
    result = service.mapping_collection(scope, offset=page.offset, limit=page.limit)
    return envelope(
        result["data"],
        evidence=_software_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=str(result["data"]["repository_revision"]),
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )


@router.get(
    "/inventory/software/mappings/{mapping_id:path}",
    summary="Get one authorized software normalization mapping",
)
def software_mapping_detail(
    mapping_id: str, context: Context, scope: ReadScope
) -> dict[str, Any]:
    service = _service(context)
    result = service.mapping_detail(mapping_id, scope)
    if result is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No software mapping matches this scope")
    return envelope(
        result["data"],
        evidence=_software_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=str(result["data"]["mapping"]["revision"]),
        warnings=result["warnings"],
    )


def _decide_mapping(
    decision: str,
    payload: SoftwareMappingDecisionRequest,
    context: Context,
    scope: ReadScope,
    principal: OperatePrincipal,
) -> dict[str, Any]:
    operate_scope = context.authorizer.effective_scope(principal, "operate", scope)
    service = _service(context)
    # The visibility check is deliberately before mutation so an operator
    # cannot probe or mutate a mapping outside the effective scope.
    if service.mapping_detail(payload.mapping_id, operate_scope) is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No software mapping matches this scope")
    try:
        mapping = service.mapping_repository.decide(
            payload.mapping_id,
            decision=decision,
            expected_revision=payload.expected_revision,
            actor=principal.subject,
            scope_snapshot=operate_scope.to_dict(),
            reason=payload.reason,
        )
    except MappingRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "The software mapping changed; refresh before deciding",
            {"mapping_id": exc.mapping_id, "expected_revision": exc.expected, "current_revision": exc.current},
        ) from exc
    except MappingStatusConflict as exc:
        raise ApiError(ErrorCode.CONFLICT, str(exc)) from exc
    except MappingNotFound as exc:
        raise ApiError(ErrorCode.NOT_FOUND, "No software mapping matches this scope") from exc
    return envelope(
        mapping.to_dict(),
        evidence=_software_evidence(service),
        scope=operate_scope.to_dict(),
        knowledge_version=str(mapping.revision),
    )


@router.post(
    "/inventory/software/mappings/approve",
    summary="Approve a software normalization mapping",
)
def approve_software_mapping(
    payload: SoftwareMappingDecisionRequest,
    context: Context,
    scope: ReadScope,
    principal: OperatePrincipal,
) -> dict[str, Any]:
    return _decide_mapping("approved", payload, context, scope, principal)


@router.post(
    "/inventory/software/mappings/reject",
    summary="Reject a software normalization mapping",
)
def reject_software_mapping(
    payload: SoftwareMappingDecisionRequest,
    context: Context,
    scope: ReadScope,
    principal: OperatePrincipal,
) -> dict[str, Any]:
    return _decide_mapping("rejected", payload, context, scope, principal)


def _decide_mapping_by_path(
    decision: str,
    mapping_id: str,
    payload: SoftwareMappingPathDecisionRequest,
    context: Context,
    scope: ReadScope,
    principal: OperatePrincipal,
) -> dict[str, Any]:
    return _decide_mapping(
        decision,
        SoftwareMappingDecisionRequest(
            mapping_id=mapping_id,
            expected_revision=payload.expected_revision,
            reason=payload.reason,
        ),
        context,
        scope,
        principal,
    )


@router.post(
    "/inventory/software/mappings/{mapping_id:path}/approve",
    summary="Approve a software normalization mapping by id",
)
def approve_software_mapping_by_path(
    mapping_id: str,
    payload: SoftwareMappingPathDecisionRequest,
    context: Context,
    scope: ReadScope,
    principal: OperatePrincipal,
) -> dict[str, Any]:
    return _decide_mapping_by_path(
        "approved", mapping_id, payload, context, scope, principal
    )


@router.post(
    "/inventory/software/mappings/{mapping_id:path}/reject",
    summary="Reject a software normalization mapping by id",
)
def reject_software_mapping_by_path(
    mapping_id: str,
    payload: SoftwareMappingPathDecisionRequest,
    context: Context,
    scope: ReadScope,
    principal: OperatePrincipal,
) -> dict[str, Any]:
    return _decide_mapping_by_path(
        "rejected", mapping_id, payload, context, scope, principal
    )


@router.get(
    "/inventory/software/{software_key:path}",
    summary="Machines with an exact installed software and version",
)
def software_inventory_detail(
    software_key: str, context: Context, scope: ReadScope, page: Page
) -> dict[str, Any]:
    if not _GROUP_KEY.fullmatch(software_key):
        raise ApiError(ErrorCode.INVALID_REQUEST, "Invalid software inventory key")
    software_name, software_version = software_key.split("|", 1)
    service = _service(context)
    result = service.software_detail(
        software_name,
        software_version,
        scope,
        offset=page.offset,
        limit=page.limit,
    )
    if result is None:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            "No installed software and version matches this scope",
        )
    return envelope(
        result["data"],
        evidence=_software_evidence(service),
        scope=scope.to_dict(),
        knowledge_version=result["data"]["query_version"],
        warnings=result["warnings"],
        pagination=page.to_dict(result["total"]),
    )
