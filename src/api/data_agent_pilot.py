"""Stateless, single-user API for the separately staged Data Agent pilot."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import urllib.request
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from threading import Lock
from time import monotonic
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from uuid import UUID

import jwt
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import field_validator
from starlette.types import ASGIApp, Message, Receive, Send
from starlette.types import Scope as ASGIScope

from .auth import EntraJwtAuthenticator
from .dependencies import Context, CurrentPrincipal, ReadScope
from .errors import ApiError, ErrorCode
from .grants import grants_resolver
from .models import ApiModel
from .rbac import ACTION_READ, Authorizer, Principal
from .scope import Scope

_LOG = logging.getLogger("aiops.data_agent_pilot")
_POLICY_ENV = "AIOPS_DATA_AGENT_PILOT_CLAIMS_POLICY"
_GRANTS_ENV = "AIOPS_API_GATEWAY_GRANTS"
_TOOL_NAME = "DataAgent_AI_Ops_Data_Agent"
_SUBMIT_DEADLINE = "AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC"
_POLL_DEADLINE = "AIOPS_DATA_AGENT_PILOT_POLL_NOT_AFTER_UTC"
_DISPATCH_DEADLINE = "AIOPS_DATA_AGENT_PILOT_NOT_AFTER_UTC"
_MAX_QUERY_BODY_BYTES = 4096
PILOT_QUESTION = (
    "How many rows are in the ontology_entities table in the current context lakehouse?"
)


class PilotQueryRequest(ApiModel):
    """The one exact question authorized for the isolated pilot."""

    question: str

    @field_validator("question")
    @classmethod
    def fixed_question(cls, value: str) -> str:
        if value != PILOT_QUESTION:
            raise ValueError("Invalid pilot question")
        return value


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _deadline(raw: str) -> datetime:
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)",
        raw,
    ):
        raise ValueError("Invalid pilot deadline")
    return datetime.fromisoformat(raw)


class _SingleUseAdmission:
    def __init__(self, submit_deadline: datetime) -> None:
        self._lock = Lock()
        self._used = False
        self._closed = False
        self._submit_deadline = submit_deadline
        self._monotonic_cutoff = monotonic() + max(
            0.0, (submit_deadline - _utc_now()).total_seconds()
        )

    def submission_open(self) -> bool:
        with self._lock:
            return self._submission_open_locked()

    def _submission_open_locked(self) -> bool:
        if (
            self._closed
            or _utc_now() >= self._submit_deadline
            or monotonic() >= self._monotonic_cutoff
        ):
            self._closed = True
            return False
        return True

    def consume(self) -> bool:
        with self._lock:
            if self._used or not self._submission_open_locked():
                return False
            self._used = True
            return True


class _LimitQueryBody:
    def __init__(self, app: ASGIApp, *, path: str) -> None:
        self._app = app
        self._path = path

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] != self._path
        ):
            await self._app(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > _MAX_QUERY_BODY_BYTES:
                    raise HTTPException(status_code=413, detail="Request body is too large")
            return message

        await self._app(scope, limited_receive, send)


class _AttemptDeadline:
    def __init__(self, cutoff: datetime, *, max_duration_seconds: float) -> None:
        self._cutoff = cutoff
        self._loop = asyncio.get_running_loop()
        self._closed = False
        self._monotonic_cutoff = self._loop.time() + min(
            max_duration_seconds, max(0.0, (cutoff - _utc_now()).total_seconds())
        )

    def remaining(self) -> float:
        if self._closed:
            return 0.0
        remaining = min(
            (self._cutoff - _utc_now()).total_seconds(),
            self._monotonic_cutoff - self._loop.time(),
        )
        if remaining <= 0:
            self._closed = True
            return 0.0
        return remaining

    def open(self) -> bool:
        return self.remaining() > 0


_ATTEMPT: ContextVar[_AttemptDeadline | None] = ContextVar("pilot_attempt", default=None)


class _NoJwksRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PilotJwksClient(jwt.PyJWKClient):
    def fetch_data(self):
        opener = urllib.request.build_opener(
            _NoJwksRedirect(),
            urllib.request.HTTPSHandler(context=self.ssl_context),
        )
        request = urllib.request.Request(url=self.uri, headers=self.headers)
        attempt = _ATTEMPT.get()
        remaining = attempt.remaining() if attempt is not None else 0
        if remaining <= 0:
            raise jwt.PyJWKClientConnectionError("Pilot request deadline exceeded")
        try:
            with opener.open(request, timeout=min(self.timeout, remaining)) as response:
                jwk_set = json.load(response)
        except (URLError, TimeoutError) as exc:
            if isinstance(exc, HTTPError):
                exc.close()
            raise jwt.PyJWKClientConnectionError("Pilot JWKS fetch failed") from exc
        if self.jwk_set_cache is not None:
            self.jwk_set_cache.put(jwk_set)
        return jwk_set


def _uuid(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Invalid identifier")
    parsed = UUID(value)
    if not parsed.int:
        raise ValueError("Invalid identifier")
    return str(parsed)


def _json_object(raw: str) -> dict[str, Any]:
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    value = json.loads(raw, object_pairs_hook=unique_pairs)
    if not isinstance(value, dict):
        raise TypeError("Expected a JSON object")
    return value


def _origin(value: str) -> str:
    if not re.fullmatch(r"https://[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]{1,5})?", value):
        raise ValueError("Pilot CORS origin must be a single HTTPS origin")
    parsed = urlsplit(value)
    if not parsed.hostname or (parsed.port is not None and not 1 <= parsed.port <= 65535):
        raise ValueError("Pilot CORS origin must be a single HTTPS origin")
    return value


def _claims_policy(tenant_id: str, raw: str, grant_subject: str):
    try:
        payload = _json_object(raw)
        if set(payload) != {"oid", "tid"}:
            raise ValueError("Invalid pilot policy")
        object_id = _uuid(payload["oid"])
        policy_tenant = _uuid(payload["tid"])
        if policy_tenant != _uuid(tenant_id):
            raise ValueError("Invalid pilot policy")
    except (TypeError, ValueError, RecursionError):
        raise RuntimeError("Pilot claims policy is invalid or missing") from None

    def enforce(claims: Mapping[str, Any]) -> None:
        try:
            subject = claims.get("preferred_username") or claims.get("upn")
            matches = (
                _uuid(claims.get("oid")) == object_id
                and _uuid(claims.get("tid")) == policy_tenant
                and isinstance(subject, str)
                and subject.strip().casefold() == grant_subject.casefold()
            )
        except (TypeError, ValueError):
            matches = False
        if not matches:
            raise ApiError(ErrorCode.FORBIDDEN, "Pilot access is denied")

    return enforce


def _pilot_grants(raw: str):
    try:
        payload = _json_object(raw)
        if len(payload) != 1:
            raise ValueError("Invalid grants")
        keys = list(payload)
        if any(
            not isinstance(key, str)
            or not key
            or key != key.strip()
            or len(key) > 320
            or re.fullmatch(r"[^@\s]+@[^@\s]+", key) is None
            or any(ord(char) < 33 or ord(char) == 127 for char in key)
            for key in keys
        ):
            raise ValueError("Invalid grants")
        expected_grants = None
        for key in keys:
            spec = payload[key]
            if (
                not isinstance(spec, list)
                or len(spec) != 1
                or not all(isinstance(grant, dict) for grant in spec)
                or any(
                    set(grant) - {"role", "scope", "mcp_specialist_id"}
                    or not isinstance(grant.get("role"), str)
                    or ("scope" in grant and grant["scope"] != {})
                    for grant in spec
                )
            ):
                raise ValueError("Invalid grants")
            principal = Principal.from_mapping({"subject": key, "grants": spec})
            if not principal.grants or any(
                not grant.scope.is_unrestricted()
                or grant.role not in {"reader", "operator", "approver", "admin"}
                or grant.mcp_specialist_id
                for grant in principal.grants
            ):
                raise ValueError("Invalid grants")
            if not Authorizer().effective_scope(
                principal, ACTION_READ, Scope.unrestricted()
            ).is_unrestricted():
                raise ValueError("Invalid grants")
            if expected_grants is not None and principal.grants != expected_grants:
                raise ValueError("Invalid grants")
            expected_grants = principal.grants
        return grants_resolver(payload), keys[0]
    except (ApiError, TypeError, ValueError, RecursionError):
        raise RuntimeError("Pilot grants are invalid or missing") from None


def create_app() -> FastAPI:
    """Create the isolated pilot API; fail startup on incomplete configuration."""
    from .fabric_iq_auth import (
        FabricDelegationUnavailable,
        _configured_dedicated_audience,
    )
    from .routers.fabric_data_agent import (
        _QUERY_TIMEOUT_SECONDS,
        QUERY_PATH,
        DataAgentQueryRequest,
        _query,
    )

    env = os.environ
    try:
        if env.get("AIOPS_API_AUTH", "").strip().casefold() != "entra":
            raise ValueError("Invalid auth mode")
        tenant = _uuid(env.get("AIOPS_ENTRA_TENANT_ID"))
        audience = env.get("AIOPS_ENTRA_AUDIENCE", "")
        client_id = _uuid(audience.removeprefix("api://"))
        if audience not in {client_id, f"api://{client_id}"}:
            raise ValueError("Invalid audience")
        identity = _uuid(env.get("AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID"))
        shared_identity = env.get("AZURE_CLIENT_ID", "")
        if shared_identity and _uuid(shared_identity) == identity:
            raise ValueError("Invalid OBO identity")
        _uuid(env.get("FABRIC_WORKSPACE_ID"))
        _uuid(env.get("FABRIC_GOLD_GROUNDING_AGENT_ID"))
        if env.get("FABRIC_GOLD_GROUNDING_TOOL_NAME") != _TOOL_NAME:
            raise ValueError("Invalid tool")
        if _configured_dedicated_audience(env, primary_client_id=client_id) is None:
            raise ValueError("Missing dedicated audience")
        scope = env.get("AIOPS_ENTRA_REQUIRED_USER_SCOPE", "")
        if not scope:
            raise ValueError("Missing delegated scope")
        origin = _origin(env.get("AIOPS_API_CORS_ORIGINS", ""))
        submit_deadline = _deadline(env.get(_SUBMIT_DEADLINE, ""))
        poll_deadline = _deadline(env.get(_POLL_DEADLINE, ""))
        dispatch_deadline = _deadline(env.get(_DISPATCH_DEADLINE, ""))
        if (
            submit_deadline <= _utc_now()
            or poll_deadline - submit_deadline != timedelta(minutes=9)
            or dispatch_deadline - poll_deadline != timedelta(minutes=16)
        ):
            raise ValueError("Invalid pilot deadlines")
    except (FabricDelegationUnavailable, TypeError, ValueError):
        raise RuntimeError("Pilot configuration is invalid or incomplete") from None

    resolver, grant_subject = _pilot_grants(env.get(_GRANTS_ENV, ""))
    policy = _claims_policy(tenant, env.get(_POLICY_ENV, ""), grant_subject)
    try:
        authenticator = EntraJwtAuthenticator(
            tenant_id=tenant,
            audience=audience,
            grants_resolver=resolver,
            required_user_scope=scope,
            claims_policy=policy,
        )
        authenticator.jwks = _PilotJwksClient(authenticator.jwks.uri)
    except ValueError:
        raise RuntimeError("Pilot configuration is invalid or incomplete") from None

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    admission = _SingleUseAdmission(submit_deadline)
    app.state.context = SimpleNamespace(
        authenticator=authenticator,
        authorizer=Authorizer(),
    )
    app.add_middleware(_LimitQueryBody, path=QUERY_PATH)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "X-AIops-Data-Agent-Authorization"],
        expose_headers=["WWW-Authenticate"],
    )

    @app.middleware("http")
    async def private_responses(request: Request, call_next):
        unavailable = False
        try:
            if request.method == "POST" and request.url.path == QUERY_PATH:
                if not admission.submission_open():
                    raise TimeoutError
                attempt = _AttemptDeadline(
                    poll_deadline, max_duration_seconds=_QUERY_TIMEOUT_SECONDS
                )
                request.state.pilot_attempt = attempt
                context_token = _ATTEMPT.set(attempt)
                try:
                    async with asyncio.timeout(attempt.remaining()):
                        response = await call_next(request)
                        if not attempt.open():
                            raise TimeoutError
                finally:
                    _ATTEMPT.reset(context_token)
            else:
                response = await call_next(request)
        except TimeoutError:
            unavailable = True
            error = ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE, "Fabric Data Agent query is unavailable"
            )
            response = JSONResponse(status_code=error.status_code, content=error.to_dict())
        except Exception:  # noqa: BLE001
            _LOG.error("pilot_request_failed")
            unavailable = True
            response = JSONResponse(
                status_code=500,
                content=ApiError(ErrorCode.INTERNAL, "Request failed").to_dict(),
            )
        if unavailable and request.headers.get("origin") == origin:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApiError)
    async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
        safe = ApiError(exc.code, "Request was denied" if exc.status_code < 500 else "Request failed")
        return JSONResponse(status_code=exc.status_code, content=safe.to_dict())

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        error = ApiError(ErrorCode.INVALID_REQUEST, "Request is invalid")
        return JSONResponse(status_code=error.status_code, content=error.to_dict())

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(QUERY_PATH)
    async def pilot_query(
        payload: PilotQueryRequest,
        request: Request,
        context: Context,
        principal: CurrentPrincipal,
        scope: ReadScope,
    ):
        if not admission.submission_open():
            raise ApiError(ErrorCode.PROVIDER_UNAVAILABLE, "Fabric Data Agent query is unavailable")
        attempt = getattr(request.state, "pilot_attempt", None)
        if not isinstance(attempt, _AttemptDeadline) or not attempt.open():
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE, "Fabric Data Agent query is unavailable"
            ) from None
        try:
            async with asyncio.timeout(attempt.remaining()):
                response = await _query(
                    DataAgentQueryRequest(question=payload.question),
                    request,
                    context,
                    principal,
                    scope,
                    before_exchange=admission.consume,
                    single_attempt=True,
                    before_network=attempt.open,
                )
                if not attempt.open():
                    raise TimeoutError
                return response
        except TimeoutError:
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE, "Fabric Data Agent query is unavailable"
            ) from None

    return app
