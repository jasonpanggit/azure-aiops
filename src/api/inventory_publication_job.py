"""Start and observe the configured inventory publication Job through ARM."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential, ManagedIdentityCredential

_ARM = "https://management.azure.com"
_SCOPE = f"{_ARM}/.default"
_API_VERSION = "2025-01-01"
_RESOURCE_ID = re.compile(
    r"^/subscriptions/([0-9a-fA-F-]{36})/resourceGroups/([A-Za-z0-9._()-]{1,90})/"
    r"providers/Microsoft\.App/jobs/([A-Za-z0-9._()-]+)$",
    re.IGNORECASE,
)
_EXECUTION_NAME = re.compile(r"^[A-Za-z0-9._()-]+$")
_POLL_SECONDS = 5
_START_TIMEOUT_SECONDS = 300
_EXECUTION_TIMEOUT_SECONDS = 4 * 60 * 60


class InventoryPublicationJobStartRejected(RuntimeError):
    """The control plane explicitly rejected a Job start request."""


def validate_job_resource_id(resource_id: str, subscription_id: str = "") -> str:
    """Validate the setup-selected Job and, when provided, its subscription."""
    from uuid import UUID

    match = _RESOURCE_ID.fullmatch(resource_id)
    if match is None:
        raise ValueError("Invalid inventory publication Job resource ID")
    group, job_name = match.group(2), match.group(3)
    if group in {".", ".."} or group.endswith(".") or job_name in {".", ".."}:
        raise ValueError("Invalid inventory publication Job resource ID")
    try:
        selected = UUID(match.group(1))
        configured = UUID(subscription_id) if subscription_id else selected
    except ValueError as exc:
        raise ValueError("Invalid inventory publication Job subscription") from exc
    if selected != configured:
        raise ValueError("Inventory publication Job subscription does not match setup")
    return resource_id


def _payload(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Inventory publication Job returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise TypeError("Inventory publication Job returned an invalid response")
    return payload


def _poll_url(location: str, subscription_id: str) -> str:
    parts = urlsplit(location)
    path = parts.path.casefold()
    if (
        parts.scheme != "https"
        or parts.netloc.casefold() != "management.azure.com"
        or parts.fragment
        or not path.startswith(f"/subscriptions/{subscription_id.casefold()}/")
        or any(segment in {".", ".."} for segment in parts.path.split("/"))
        or "%" in parts.path
    ):
        raise RuntimeError(
            "Inventory publication Job returned an invalid operation location"
        )
    return location


def _execution_name(payload: dict[str, Any], resource_id: str) -> str | None:
    name = payload.get("name")
    execution_id = payload.get("id")
    if name is None and execution_id is None:
        return None
    if (
        not isinstance(name, str)
        or _EXECUTION_NAME.fullmatch(name) is None
        or name in {".", ".."}
        or not isinstance(execution_id, str)
        or execution_id.casefold() != f"{resource_id}/executions/{name}".casefold()
    ):
        raise RuntimeError(
            "Inventory publication Job returned an invalid execution identity"
        )
    return name


def _authorized_request(
    credential: Any,
    requester: Callable[..., httpx.Response],
    method: str,
    url: str,
    **kwargs: Any,
) -> httpx.Response:
    try:
        token = credential.get_token(_SCOPE).token
    except AzureError as exc:
        if method == "POST":
            raise InventoryPublicationJobStartRejected(
                "Inventory publication Job credential is unavailable"
            ) from exc
        raise RuntimeError(
            "Inventory publication Job credential is unavailable"
        ) from exc
    if not token:
        if method == "POST":
            raise InventoryPublicationJobStartRejected(
                "Inventory publication Job credential is unavailable"
            )
        raise RuntimeError("Inventory publication Job credential is unavailable")
    try:
        response = requester(
            method,
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=30,
            **kwargs,
        )
        response.raise_for_status()
        return response
    except httpx.HTTPStatusError as exc:
        if (
            method == "POST"
            and 400 <= exc.response.status_code < 500
            and exc.response.status_code != 408
        ):
            raise InventoryPublicationJobStartRejected(
                "Inventory publication Job start was rejected"
            ) from exc
        if method == "POST":
            raise RuntimeError(
                "Inventory publication Job start outcome is uncertain; "
                "check Job executions before retrying"
            ) from exc
        raise RuntimeError("Inventory publication Job request failed") from exc
    except httpx.HTTPError as exc:
        if method == "POST":
            raise RuntimeError(
                "Inventory publication Job start outcome is uncertain; "
                "check Job executions before retrying"
            ) from exc
        raise RuntimeError("Inventory publication Job request failed") from exc


def _new_credential(identity_client_id: str, credential: Any | None) -> Any:
    if credential is not None:
        return credential
    return (
        ManagedIdentityCredential(client_id=identity_client_id)
        if identity_client_id
        else DefaultAzureCredential()
    )


def _list_executions(
    resource_id: str,
    *,
    subscription_id: str,
    request: Callable[..., httpx.Response],
) -> list[dict[str, str]]:
    executions: list[dict[str, str]] = []
    url = f"{_ARM}{resource_id}/executions"
    params: dict[str, str] | None = {"api-version": _API_VERSION}
    visited: set[str] = set()
    while url:
        if url in visited:
            raise RuntimeError(
                "Inventory publication Job returned a repeated execution page"
            )
        visited.add(url)
        response = request(
            "GET", url, **({"params": params} if params is not None else {})
        )
        params = None
        payload = _payload(response)
        values = payload.get("value")
        if not isinstance(values, list):
            raise TypeError(
                "Inventory publication Job returned an invalid execution list"
            )
        for item in values:
            if not isinstance(item, dict):
                raise TypeError(
                    "Inventory publication Job returned an invalid execution"
                )
            name = _execution_name(item, resource_id)
            properties = item.get("properties")
            status = properties.get("status") if isinstance(properties, dict) else None
            if name is None or not isinstance(status, str) or not status:
                raise RuntimeError(
                    "Inventory publication Job returned an invalid execution"
                )
            started_at = (
                properties.get("startTime", "") if isinstance(properties, dict) else ""
            )
            executions.append(
                {
                    "execution": name,
                    "status": status,
                    "started_at": started_at if isinstance(started_at, str) else "",
                }
            )
        next_link = payload.get("nextLink")
        if next_link is None:
            break
        if not isinstance(next_link, str):
            raise TypeError("Inventory publication Job returned an invalid next page")
        url = _poll_url(next_link, subscription_id)
    return executions


def run_inventory_publication_job(
    resource_id: str,
    *,
    subscription_id: str = "",
    credential: Any | None = None,
    requester: Callable[..., httpx.Response] = httpx.request,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    check_active: bool = False,
    wait_for_completion: bool = True,
    before_start: Callable[[], None] | None = None,
    on_operation: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Start one Job execution and report its terminal state without retrying starts."""
    resource_id = validate_job_resource_id(resource_id, subscription_id)
    selected_subscription = resource_id.split("/")[2]
    identity_client_id = os.environ.get(
        "AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID", ""
    ).strip()
    credential = _new_credential(identity_client_id, credential)

    def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        return _authorized_request(credential, requester, method, url, **kwargs)

    if check_active:
        active = [
            item
            for item in _list_executions(
                resource_id,
                subscription_id=selected_subscription,
                request=request,
            )
            if item["status"]
            not in {
                "Succeeded",
                "Failed",
                "Stopped",
                "TimedOut",
                "Cancelled",
                "Canceled",
            }
        ]
        if len(active) > 1:
            raise RuntimeError(
                "Multiple inventory publication Job executions are active"
            )
        if active:
            return {
                "status": "running",
                "execution": active[0]["execution"],
                "adopted_existing_run": "true",
            }

    if before_start is not None:
        before_start()
    response = request(
        "POST", f"{_ARM}{resource_id}/start", params={"api-version": _API_VERSION}
    )
    if response.status_code == 200:
        execution_name = _execution_name(_payload(response), resource_id)
    elif response.status_code == 202:
        try:
            location = _poll_url(
                response.headers.get("Location", ""), selected_subscription
            )
        except (RuntimeError, ValueError) as exc:
            raise RuntimeError(
                "Inventory publication Job start outcome is uncertain: invalid operation location"
            ) from exc
        if on_operation is not None:
            on_operation(location)
        deadline = clock() + _START_TIMEOUT_SECONDS
        execution_name = None
        while clock() < deadline:
            operation = request("GET", location)
            if operation.status_code == 202:
                sleep(_POLL_SECONDS)
                continue
            payload = _payload(operation)
            execution_name = _execution_name(payload, resource_id)
            if execution_name is not None:
                break
            status = payload.get("status")
            if status in {"Running", "InProgress", "Accepted"}:
                sleep(_POLL_SECONDS)
                continue
            raise RuntimeError("Inventory publication Job start outcome is uncertain")
    else:
        raise RuntimeError("Inventory publication Job start outcome is uncertain")

    if execution_name is None:
        raise RuntimeError("Inventory publication Job start outcome is uncertain")
    if not wait_for_completion:
        return {"status": "running", "execution": execution_name}

    deadline = clock() + _EXECUTION_TIMEOUT_SECONDS
    execution_url = f"{_ARM}{resource_id}/executions/{execution_name}"
    while clock() < deadline:
        execution = _payload(
            request("GET", execution_url, params={"api-version": _API_VERSION})
        )
        if _execution_name(execution, resource_id) != execution_name:
            raise RuntimeError("Inventory publication Job execution identity changed")
        properties = execution.get("properties")
        status = properties.get("status") if isinstance(properties, dict) else None
        if status == "Succeeded":
            return {"status": "completed", "execution": execution_name}
        if status not in {"Running", "Processing"}:
            raise RuntimeError("Inventory publication Job execution did not succeed")
        sleep(_POLL_SECONDS)
    raise RuntimeError(
        "Inventory publication Job execution did not reach a terminal state"
    )


def get_inventory_publication_execution(
    resource_id: str,
    execution_name: str,
    *,
    subscription_id: str = "",
    credential: Any | None = None,
    requester: Callable[..., httpx.Response] = httpx.request,
) -> dict[str, str] | None:
    """Read one Job execution directly from ARM, independent of API process state."""
    resource_id = validate_job_resource_id(resource_id, subscription_id)
    if _EXECUTION_NAME.fullmatch(execution_name) is None or execution_name in {
        ".",
        "..",
    }:
        raise ValueError("Invalid inventory publication Job execution name")
    identity_client_id = os.environ.get(
        "AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID", ""
    ).strip()
    credential = _new_credential(identity_client_id, credential)
    try:
        response = _authorized_request(
            credential,
            requester,
            "GET",
            f"{_ARM}{resource_id}/executions/{execution_name}",
            params={"api-version": _API_VERSION},
        )
    except RuntimeError as exc:
        cause = exc.__cause__
        if (
            isinstance(cause, httpx.HTTPStatusError)
            and cause.response.status_code == 404
        ):
            return None
        raise
    payload = _payload(response)
    if _execution_name(payload, resource_id) != execution_name:
        raise RuntimeError("Inventory publication Job execution identity changed")
    properties = payload.get("properties")
    status = properties.get("status") if isinstance(properties, dict) else None
    if not isinstance(status, str) or not status:
        raise RuntimeError(
            "Inventory publication Job returned an invalid execution status"
        )
    started_at = properties.get("startTime", "") if isinstance(properties, dict) else ""
    finished_at = properties.get("endTime", "") if isinstance(properties, dict) else ""
    return {
        "execution": execution_name,
        "status": status,
        "started_at": started_at if isinstance(started_at, str) else "",
        "finished_at": finished_at if isinstance(finished_at, str) else "",
    }


def get_latest_inventory_publication_execution(
    resource_id: str,
    *,
    subscription_id: str = "",
    credential: Any | None = None,
    requester: Callable[..., httpx.Response] = httpx.request,
) -> dict[str, str] | None:
    """Return the latest Job execution as reported by ARM."""
    resource_id = validate_job_resource_id(resource_id, subscription_id)
    identity_client_id = os.environ.get(
        "AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID", ""
    ).strip()
    credential = _new_credential(identity_client_id, credential)
    executions = _list_executions(
        resource_id,
        subscription_id=resource_id.split("/")[2],
        request=lambda method, url, **kwargs: _authorized_request(
            credential, requester, method, url, **kwargs
        ),
    )
    if not executions:
        return None
    return max(executions, key=lambda item: item["started_at"])


def get_inventory_publication_start_operation(
    resource_id: str,
    location: str,
    *,
    subscription_id: str = "",
    credential: Any | None = None,
    requester: Callable[..., httpx.Response] = httpx.request,
) -> str | None:
    """Resolve a saved ARM start operation without issuing another start."""
    resource_id = validate_job_resource_id(resource_id, subscription_id)
    location = _poll_url(location, resource_id.split("/")[2])
    identity_client_id = os.environ.get(
        "AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID", ""
    ).strip()
    credential = _new_credential(identity_client_id, credential)
    response = _authorized_request(credential, requester, "GET", location)
    if response.status_code == 202:
        return None
    payload = _payload(response)
    name = _execution_name(payload, resource_id)
    if name is not None:
        return name
    if payload.get("status") in {"Running", "InProgress", "Accepted"}:
        return None
    raise RuntimeError("Inventory publication Job start outcome is uncertain")


def start_inventory_publication_job(
    resource_id: str,
    *,
    subscription_id: str = "",
    credential: Any | None = None,
    requester: Callable[..., httpx.Response] = httpx.request,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    before_start: Callable[[], None] | None = None,
    on_operation: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Adopt an active execution or start one, returning its durable ARM name."""
    return run_inventory_publication_job(
        resource_id,
        subscription_id=subscription_id,
        credential=credential,
        requester=requester,
        sleep=sleep,
        clock=clock,
        check_active=True,
        wait_for_completion=False,
        before_start=before_start,
        on_operation=on_operation,
    )
