"""User-delegated Fabric Data Agent access and exchange diagnostics."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from threading import BoundedSemaphore, Lock
from typing import Annotated

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from fabric.data_agent_mcp_client import DataAgentMcpUnavailable, query_data_agent

from ..dependencies import (
    ApiContext,
    Context,
    CurrentPrincipal,
    ReadScope,
    live_subscription_ids,
)
from ..errors import ApiError, ErrorCode
from ..evidence import envelope
from ..fabric_iq_auth import (
    FabricDelegationDenied,
    FabricDelegationInteractionRequired,
    FabricDelegationUnavailable,
    create_configured_dedicated_fabric_user_delegation,
)
from ..models import ApiModel, ErrorModel
from ..rbac import Principal
from ..runtime import data_agent_switch_on
from ..scope import Scope

_PREFIX = "/api/v1/fabric-data-agent"
DELEGATION_CHECK_PATH = f"{_PREFIX}/delegation-check"
QUERY_PATH = f"{_PREFIX}/query"
PRIVATE_PATHS = frozenset({DELEGATION_CHECK_PATH, QUERY_PATH})
router = APIRouter(prefix=_PREFIX, tags=["fabric-data-agent"])
logger = logging.getLogger(__name__)

_ENABLE_CHECK = "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK"
_ASSERTION_HEADER = "x-aiops-data-agent-authorization"
_ASSERTION = re.compile(r"(?i:Bearer) ([A-Za-z0-9._~-]{1,32768})\Z")
_TIMEOUT_SECONDS = 15
_QUERY_TIMEOUT_SECONDS = 120
_MAX_ANSWER_BYTES = 8 * 1024 * 1024
_VALIDATION_SLOTS = BoundedSemaphore(4)
_EXCHANGE_SLOTS = BoundedSemaphore(4)
_NO_STORE = {"Cache-Control": "no-store"}


class DataAgentQueryRequest(ApiModel):
    """A question for the configured Fabric Data Agent."""

    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


class _ExchangeBusy(FabricDelegationUnavailable):
    """Every exchange slot is in use."""


def _assertion(headers: Headers) -> str | None:
    values = headers.getlist(_ASSERTION_HEADER)
    match = _ASSERTION.fullmatch(values[0]) if len(values) == 1 else None
    return match.group(1) if match else None


def _new_delegation(**factory_arguments):
    """Validate one request's assertions; ``None`` when validation is busy."""
    if not _VALIDATION_SLOTS.acquire(blocking=False):
        return None
    try:
        return create_configured_dedicated_fabric_user_delegation(**factory_arguments)
    finally:
        _VALIDATION_SLOTS.release()


async def _exchange_token(delegation, *, proceed: Callable[[], bool] | None = None) -> str | None:
    """Run one bounded exchange and close the delegation; ``None`` when not to proceed."""
    if not _EXCHANGE_SLOTS.acquire(blocking=False):
        delegation.close()
        raise _ExchangeBusy("User delegation exchange is busy")
    try:
        if proceed is not None and not proceed():
            return None
        return await asyncio.wait_for(delegation.get_fabric_token(), timeout=_TIMEOUT_SECONDS)
    finally:
        delegation.close()
        _EXCHANGE_SLOTS.release()


class RequestDelegation:
    """One API request's user delegation, exchanged only if a tool asks for it.

    ``refused`` means the request presented an assertion that may not be used.
    """

    def __init__(self, delegation) -> None:
        self._delegation = delegation

    @property
    def refused(self) -> bool:
        return self._delegation is None

    async def get_fabric_token(self) -> str:
        if self._delegation is None:
            raise FabricDelegationDenied("User delegation was refused")
        return await _exchange_token(self._delegation)

    def close(self) -> None:
        if self._delegation is not None:
            self._delegation.close()


def request_delegation(
    request: Request,
    context: ApiContext,
    principal: Principal,
    scope: Scope,
) -> RequestDelegation | None:
    """Build the delegation a request asks for, without exchanging anything.

    ``None`` means no user delegation is available: no assertion was sent, or
    delegation is not configured or is busy. The caller must close the result.
    """
    if not request.headers.getlist(_ASSERTION_HEADER):
        return None
    assertion = _assertion(request.headers)
    if assertion is None:
        return RequestDelegation(None)
    try:
        delegation = _new_delegation(
            headers=request.headers,
            authenticator=context.authenticator,
            principal=principal,
            effective_scope=scope,
            dedicated_user_assertion=assertion,
        )
    except FabricDelegationDenied:
        logger.info("data_agent_tool_delegation_denied")
        return RequestDelegation(None)
    except FabricDelegationUnavailable:
        logger.error("data_agent_tool_delegation_not_configured")
        return None
    if delegation is None:
        logger.warning("data_agent_tool_delegation_validation_busy")
        return None
    return RequestDelegation(delegation)


class _ExchangedDelegation:
    """Hold an already-exchanged Fabric token for one transport invocation."""

    def __init__(self, token: str) -> None:
        self._token: str | None = token

    async def get_fabric_token(self) -> str:
        token, self._token = self._token, None
        if token is None:
            raise FabricDelegationUnavailable("User delegation is no longer available")
        return token

    def close(self) -> None:
        self._token = None


def _failure(
    request: Request,
    code: str,
    message: str,
    *,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    error = ApiError(code, message)
    return JSONResponse(
        status_code=error.status_code,
        content=error.to_dict(correlation_id=getattr(request.state, "correlation_id", "")),
        headers={**_NO_STORE, **(headers or {})},
    )


@router.post(
    "/delegation-check",
    status_code=204,
    summary="Check a dedicated user's Fabric token exchange",
    responses={
        401: {
            "model": ErrorModel,
            "description": "Authentication or an additional user interaction is required",
            "headers": {
                "WWW-Authenticate": {
                    "description": (
                        "A tenant-bound claims challenge when the dedicated user token supports it"
                    ),
                    "schema": {"type": "string"},
                }
            },
        }
    },
    openapi_extra={
        "parameters": [
            {
                "name": "X-AIops-Data-Agent-Authorization",
                "in": "header",
                "required": True,
                "description": "Bearer token for the configured dedicated API audience",
                "schema": {"type": "string"},
            }
        ]
    },
)
async def delegation_check(
    request: Request,
    context: Context,
    principal: CurrentPrincipal,
    scope: ReadScope,
) -> Response:
    """Exchange and discard a user token without querying the Data Agent."""
    setting = os.environ.get(_ENABLE_CHECK, "").strip().casefold()
    if setting not in {"1", "true", "yes", "on"}:
        if setting not in {"", "0", "false", "no", "off"}:
            logger.error("invalid %s value; delegation check disabled", _ENABLE_CHECK)
            return _failure(
                request, ErrorCode.PROVIDER_UNAVAILABLE, "Delegation check is unavailable"
            )
        return _failure(request, ErrorCode.NOT_FOUND, "Delegation check is unavailable")

    return await _run_delegated(request, context, principal, scope)


async def _run_delegated(
    request: Request,
    context: Context,
    principal: CurrentPrincipal,
    scope: ReadScope,
    *,
    on_exchange: Callable[[_ExchangedDelegation], Awaitable[Response]] | None = None,
    before_exchange: Callable[[], bool] | None = None,
    single_attempt: bool = False,
    before_network: Callable[[], bool] | None = None,
) -> Response:
    assertion = _assertion(request.headers)
    if assertion is None:
        return _failure(request, ErrorCode.FORBIDDEN, "Delegation check was denied")

    # Cancellation can race with delivery of an already-prepared assertion.
    validation_lock = Lock()
    cancelled = False
    discard_prepared: Callable[[], None] | None = None

    def prepare_delegation():
        nonlocal discard_prepared
        delegation = _new_delegation(
            headers=request.headers,
            authenticator=context.authenticator,
            principal=principal,
            effective_scope=scope,
            dedicated_user_assertion=assertion,
            **({"single_attempt": True} if single_attempt else {}),
            **({"before_network": before_network} if before_network is not None else {}),
        )
        if delegation is None:
            return None
        with validation_lock:
            if cancelled:
                delegation.close()
                return None
            discard_prepared = delegation.close
        return delegation

    try:
        delegation = await run_in_threadpool(prepare_delegation)
    except asyncio.CancelledError:
        with validation_lock:
            cancelled = True
            if discard_prepared is not None:
                discard_prepared()
                discard_prepared = None
        raise
    except FabricDelegationDenied:
        logger.info("data_agent_delegation_check_denied")
        return _failure(request, ErrorCode.FORBIDDEN, "Delegation check was denied")
    except FabricDelegationUnavailable:
        logger.error("data_agent_delegation_check_not_configured")
        return _failure(
            request, ErrorCode.PROVIDER_UNAVAILABLE, "Delegation check is unavailable"
        )
    with validation_lock:
        discard_prepared = None
    if delegation is None:
        logger.warning("data_agent_delegation_check_validation_busy")
        return _failure(
            request, ErrorCode.PROVIDER_UNAVAILABLE, "Delegation check is unavailable"
        )

    def proceed() -> bool:
        return (before_network is None or before_network()) and (
            before_exchange is None or before_exchange()
        )

    try:
        token = await _exchange_token(delegation, proceed=proceed)
    except _ExchangeBusy:
        logger.warning("data_agent_delegation_check_busy")
        return _failure(
            request, ErrorCode.PROVIDER_UNAVAILABLE, "Delegation check is unavailable"
        )
    except FabricDelegationInteractionRequired as error:
        if not delegation.challenge_capable:
            logger.info("data_agent_delegation_check_interaction_unavailable")
            return _failure(
                request, ErrorCode.PROVIDER_UNAVAILABLE, "Delegation check is unavailable"
            )
        tenant = delegation.audit_identity.tenant_id
        claims = base64.b64encode(error.claims.encode("utf-8")).decode("ascii")
        challenge = (
            f'Bearer realm="{tenant}", '
            f'authorization_uri="https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize", '
            f'error="insufficient_claims", claims="{claims}"'
        )
        return _failure(
            request,
            ErrorCode.UNAUTHENTICATED,
            "Additional authentication is required",
            headers={"WWW-Authenticate": challenge},
        )
    except (FabricDelegationUnavailable, TimeoutError):
        logger.warning("data_agent_delegation_check_unavailable")
        return _failure(
            request, ErrorCode.PROVIDER_UNAVAILABLE, "Delegation check is unavailable"
        )
    if token is None or (before_network is not None and not before_network()):
        return _failure(
            request, ErrorCode.PROVIDER_UNAVAILABLE, "Fabric Data Agent query is unavailable"
        )
    if on_exchange is not None:
        exchanged = _ExchangedDelegation(token)
        token = ""
        try:
            return await on_exchange(exchanged)
        finally:
            exchanged.close()
    return Response(status_code=204, headers=_NO_STORE)


@router.post(
    "/query",
    summary="Ask the configured Fabric Data Agent",
    responses={
        401: {
            "model": ErrorModel,
            "description": "Authentication or an additional user interaction is required",
            "headers": {
                "WWW-Authenticate": {
                    "description": "A tenant-bound claims challenge when supported",
                    "schema": {"type": "string"},
                }
            },
        }
    },
    openapi_extra={
        "parameters": [
            {
                "name": "X-AIops-Data-Agent-Authorization",
                "in": "header",
                "required": True,
                "description": "Dedicated API assertion for the same signed-in user",
                "schema": {"type": "string"},
            }
        ]
    },
)
async def query(
    payload: DataAgentQueryRequest,
    request: Request,
    context: Context,
    principal: CurrentPrincipal,
    scope: ReadScope,
) -> Response:
    """Return a user's Fabric answer without promoting it to Copilot evidence."""
    return await _query(payload, request, context, principal, scope)


async def _query(
    payload: DataAgentQueryRequest,
    request: Request,
    context: Context,
    principal: CurrentPrincipal,
    scope: ReadScope,
    *,
    before_exchange: Callable[[], bool] | None = None,
    single_attempt: bool = False,
    before_network: Callable[[], bool] | None = None,
) -> Response:
    workspace_id = os.environ.get("FABRIC_WORKSPACE_ID", "").strip()
    agent_id = os.environ.get("FABRIC_GOLD_GROUNDING_AGENT_ID", "").strip()
    tool_name = os.environ.get("FABRIC_GOLD_GROUNDING_TOOL_NAME", "").strip()
    if not workspace_id or not agent_id or not tool_name:
        logger.error("data_agent_query_target_not_configured")
        return _failure(
            request, ErrorCode.PROVIDER_UNAVAILABLE, "Fabric Data Agent is not configured"
        )
    # Refuse before any delegation is built or exchanged.
    if not await run_in_threadpool(data_agent_switch_on, context.settings_store):
        logger.info("data_agent_query_switched_off")
        return _failure(
            request,
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Fabric Data Agent is switched off in Settings",
        )

    # The agent's instructions filter by AUTHORIZED_SCOPE and return degraded or no
    # findings without it.
    subscriptions = await run_in_threadpool(live_subscription_ids, context, scope, default_all=True)
    question = payload.question
    if subscriptions:
        question += f"\n\nAUTHORIZED_SCOPE: {json.dumps({'subscription': sorted(subscriptions)})}"

    async def execute(delegation: _ExchangedDelegation) -> Response:
        try:
            result = await query_data_agent(
                workspace_id=workspace_id,
                data_agent_id=agent_id,
                tool_name=tool_name,
                question=question,
                delegation=delegation,
                effective_scope=scope,
                timeout_seconds=_QUERY_TIMEOUT_SECONDS,
                **({"before_network": before_network} if before_network is not None else {}),
            )
        except DataAgentMcpUnavailable as error:
            reason = str(error)
            if reason == "Fabric Data Agent access denied (HTTP 403)":
                logger.info("data_agent_query_denied")
                return _failure(
                    request, ErrorCode.FORBIDDEN, "Fabric Data Agent access was denied"
                )
            logger.warning("data_agent_query_unavailable")
            message = (
                "Fabric Data Agent capacity is inactive"
                if reason == "Fabric Data Agent capacity is inactive"
                else "Fabric Data Agent query is unavailable"
            )
            return _failure(request, ErrorCode.PROVIDER_UNAVAILABLE, message)

        content = result.get("content")
        if not isinstance(content, list):
            logger.warning("data_agent_query_invalid_response")
            return _failure(
                request, ErrorCode.PROVIDER_UNAVAILABLE, "Fabric Data Agent returned no answer"
            )
        text = "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ).strip()
        if not text or len(text.encode("utf-8")) > _MAX_ANSWER_BYTES:
            logger.warning("data_agent_query_invalid_answer")
            return _failure(
                request,
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Fabric Data Agent returned no usable answer",
            )
        warnings = ["Fabric Data Agent output is not verified Copilot evidence."]
        if any(isinstance(block, dict) and block.get("type") != "text" for block in content):
            warnings.append("Non-text Data Agent output was omitted.")
        return JSONResponse(
            content=envelope(
                {"answer": text, "source": "Fabric Data Agent"},
                scope=scope.to_dict(),
                warnings=warnings,
            ),
            headers=_NO_STORE,
        )

    return await _run_delegated(
        request, context, principal, scope, on_exchange=execute,
        before_exchange=before_exchange, single_attempt=single_attempt,
        before_network=before_network,
    )
