"""FastAPI MCP server for centralized Azure tool execution with per-subscription SPN management."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

import httpx
from azure.core.exceptions import AzureError
from azure.identity import ManagedIdentityCredential
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from api.errors import ApiError
from api.workload_identity import (
    WORKLOAD_HEADER,
    ManagedIdentityVerifier,
    _configured_uuid,
)
from onboarding.credentials import KeyVaultSecretProvider, SecretNotFoundError
from onboarding.log_redaction import install_log_redaction, log_ref
from onboarding.registry import ConnectionRegistry

install_log_redaction()

logger = logging.getLogger(__name__)
UPSTREAM_MCP_URL_ENV = "AIOPS_OPERATIONS_MCP_URL"
_RELAY_HEADERS = (
    "x-correlation-id",
    "x-ms-client-principal-name",
    "x-ms-client-principal-roles",
)

app = FastAPI(
    title="Azure MCP Server",
    description="Centralized MCP server for specialist agents with per-subscription SPN management",
    version="1.0.0",
)


@dataclass
class MpcServerConfig:
    """Configuration for MCP server startup."""

    aiops_home: str
    akv_name: str
    subscription_ids: list[str] | None = None


class MCPToolRequest(BaseModel):
    """Request to execute an MCP tool."""

    subscription_id: str = Field(..., description="Azure subscription ID")
    tool_name: str = Field(..., description="Name of the MCP tool to execute")
    arguments: dict[str, Any] = Field(default_factory=dict, description="Tool arguments")


class MCPToolResponse(BaseModel):
    """Response from executing an MCP tool."""

    success: bool
    result: Any = None
    error: str | None = None


class SubscriptionNotOnboardedError(Exception):
    """Raised when a subscription is not in the connection registry."""



class MCPServerState:
    """Runtime state for the MCP server."""

    def __init__(self, config: MpcServerConfig):
        self.config = config
        self.registry = ConnectionRegistry(config.aiops_home)
        # KeyVaultSecretProvider uses the vault name from the secret_ref
        # (e.g., akv://vault-name/secrets/...), so we don't pass it here
        self.secret_provider = KeyVaultSecretProvider()
        self._load_connections()

    def _load_connections(self) -> None:
        """Load subscription connections from registry."""
        try:
            connections = self.registry.load()
            self.connections = connections
            logger.info(f"Loaded {len(connections)} subscription connections from registry")
            for conn_id in connections:
                logger.debug("  connection=%s", log_ref(conn_id))
        except Exception as e:
            logger.error(f"Failed to load subscription connections: {e}")
            raise

    def resolve_credential(self, subscription_id: str) -> str:
        """Resolve the SPN credential for a subscription.

        Args:
            subscription_id: Azure subscription ID

        Returns:
            Resolved SPN credential (JSON string or raw secret value)

        Raises:
            SubscriptionNotOnboardedError: If subscription not in registry
            SecretNotFoundError: If credential cannot be resolved from AKV
        """
        # Find connection by subscription_id
        connection = None
        for conn in self.connections.values():
            if conn.subscription_id.casefold() == subscription_id.casefold():
                connection = conn
                break

        if not connection:
            raise SubscriptionNotOnboardedError(
                f"Subscription '{subscription_id}' is not onboarded. "
                f"Available subscriptions: {', '.join(c.subscription_id for c in self.connections.values())}"
            )

        # Resolve secret_ref via KeyVaultSecretProvider
        try:
            secret_ref = connection.credential.secret_ref
            if not self.secret_provider.supports(secret_ref):
                raise SecretNotFoundError(
                    f"Secret provider does not support reference type: {secret_ref}"
                )
            credential = self.secret_provider.resolve(secret_ref)
            return credential
        except SecretNotFoundError as e:
            logger.error(f"Failed to resolve credential for {subscription_id}: {e}")
            raise


# Global state (initialized on startup)
_state: MCPServerState | None = None


def get_state() -> MCPServerState:
    """Get the global MCP server state."""
    if _state is None:
        raise RuntimeError("MCP server state not initialized")
    return _state


def init_state(config: MpcServerConfig) -> None:
    """Initialize global MCP server state."""
    global _state
    _state = MCPServerState(config)


@app.on_event("startup")
async def startup() -> None:
    """Initialize server on startup."""
    mode = os.environ.get("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity").strip().casefold()
    if mode != "managed_identity":
        raise RuntimeError("AIOPS_WORKLOAD_AUTH_MODE must be managed_identity")
    _configured_managed_identity()
    config = MpcServerConfig(
        aiops_home=os.getenv("AIOPS_HOME", "/app/data"),
        akv_name=os.getenv("AIOPS_AKV_NAME", "aiopsdevcpkh"),
        subscription_ids=os.getenv("AIOPS_SUBSCRIPTION_IDS", "").split(",")
        if os.getenv("AIOPS_SUBSCRIPTION_IDS")
        else None,
    )
    logger.info(
        "Initializing MCP server: aiops_home=%s vault=%s subscriptions=%d",
        config.aiops_home,
        log_ref(config.akv_name),
        len(config.subscription_ids or []),
    )
    init_state(config)


@app.get("/health")
async def health() -> dict[str, Any]:
    """Health check endpoint."""
    try:
        state = get_state()
        return {
            "status": "healthy",
            "connections_loaded": len(state.connections),
            "vault": state.config.akv_name,
        }
    except Exception as e:  # noqa: BLE001 - health endpoint must report any failure
        raise HTTPException(status_code=503, detail=f"Service unavailable: {e}")


@app.post("/tool")
async def execute_tool(request: MCPToolRequest) -> MCPToolResponse:
    """Execute an MCP tool for a subscription.

    This endpoint is typically called by APIM proxy, which forwards requests
    from specialist Foundry agents.

    Args:
        request: Tool request with subscription_id, tool_name, and arguments

    Returns:
        MCPToolResponse with success/error result

    Raises:
        HTTPException: On validation or execution failures
    """
    state = get_state()

    # Validate subscription and resolve credential
    try:
        state.resolve_credential(request.subscription_id)
    except SubscriptionNotOnboardedError as e:
        logger.warning(f"Subscription not onboarded: {e}")
        raise HTTPException(
            status_code=400,
            detail=str(e),
        ) from e
    except SecretNotFoundError as e:
        logger.error(f"Failed to resolve credential: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Unable to resolve credential for subscription: {e}",
        ) from e

    # TODO: Dispatch tool call to azure-mcp-server library with resolved credential
    # For now, return a placeholder that shows the contract works
    logger.info("Tool request: tool=%s argument_count=%d", request.tool_name, len(request.arguments or {}))

    try:
        # Placeholder: actual tool dispatch will be implemented
        result = {
            "tool_name": request.tool_name,
            "subscription_id": request.subscription_id,
            "status": "dispatch_not_yet_implemented",
        }
        return MCPToolResponse(success=True, result=result)
    except Exception as e:  # noqa: BLE001 - tool dispatch must report any failure
        return MCPToolResponse(success=False, error=str(e))


@app.get("/subscriptions")
async def list_subscriptions() -> dict[str, Any]:
    """List onboarded subscriptions and their connection details.

    Redacts secret_ref for security (only shows vault name, not secret name).
    """
    state = get_state()
    subscriptions = []
    for conn_id, conn in state.connections.items():
        subscriptions.append(
            {
                "connection_id": conn_id,
                "subscription_id": conn.subscription_id,
                "tenant_id": conn.tenant_id,
                "vault_name": state.config.akv_name,
                "is_active": conn.is_active,
            }
        )
    return {"count": len(subscriptions), "subscriptions": subscriptions}


def _upstream_headers(request: Request) -> dict[str, str]:
    """Build the bounded identity context sent to the governed MCP executor."""
    headers = {
        name: value
        for name in _RELAY_HEADERS
        if (value := request.headers.get(name))
    }
    return headers


@lru_cache(maxsize=1)
def _managed_identity_config(
    tenant: str, audience: str, client: str, object_id: str, relay_client: str
) -> tuple[ManagedIdentityVerifier, ManagedIdentityCredential, str]:
    verifier = ManagedIdentityVerifier(
        tenant_id=tenant, audience=audience, client_id=client, object_id=object_id
    )
    relay_client_id = _configured_uuid(relay_client, "Relay managed identity client ID")
    credential = ManagedIdentityCredential(client_id=relay_client_id)
    scope = f"api://{verifier.audiences[0]}/.default"
    return verifier, credential, scope


def _configured_managed_identity() -> tuple[
    ManagedIdentityVerifier, ManagedIdentityCredential, str
]:
    return _managed_identity_config(
        os.environ.get("AIOPS_WORKLOAD_TENANT_ID", ""),
        os.environ.get("AIOPS_WORKLOAD_AUDIENCE", ""),
        os.environ.get("AIOPS_WORKLOAD_ALLOWED_CLIENT_ID", ""),
        os.environ.get("AIOPS_WORKLOAD_ALLOWED_OBJECT_ID", ""),
        os.environ.get("AIOPS_RELAY_MANAGED_IDENTITY_CLIENT_ID", ""),
    )


async def _post_upstream(
    url: str, body: bytes, headers: dict[str, str]
) -> httpx.Response:
    """Send one MCP request to the governed Operations MCP executor."""
    # Outlasts the API's 100 s budget for one graph answer.
    async with httpx.AsyncClient(timeout=110.0) as client:
        return await client.post(url, content=body, headers=headers)


async def _relay_mcp(request: Request) -> Response:
    """Relay APIM-authenticated MCP JSON-RPC to the governed tool executor."""
    mode = os.environ.get("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity").strip().casefold()
    try:
        if mode != "managed_identity":
            raise ValueError("AIOPS_WORKLOAD_AUTH_MODE must be managed_identity")
        verifier, credential, scope = _configured_managed_identity()
        await asyncio.to_thread(verifier.verify, request.headers)
    except ApiError:
        logger.warning("Rejected MCP request with invalid gateway authentication")
        return JSONResponse(
            status_code=401,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32001, "message": "Invalid gateway authentication"},
            },
        )
    except ValueError:
        logger.error("MCP workload identity configuration is invalid")
        return JSONResponse(
            status_code=503,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32003, "message": "MCP upstream is unavailable"},
            },
        )

    upstream_url = os.getenv(UPSTREAM_MCP_URL_ENV, "").strip()
    if not upstream_url:
        logger.error("%s is not configured", UPSTREAM_MCP_URL_ENV)
        return JSONResponse(
            status_code=503,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32003, "message": "MCP upstream is unavailable"},
            },
        )

    try:
        upstream = urlsplit(upstream_url)
        valid_upstream = (
            upstream.scheme == "https"
            and bool(upstream.hostname)
            and upstream.username is None
            and upstream.password is None
            and not upstream.fragment
        )
    except ValueError:
        valid_upstream = False
    if not valid_upstream:
        logger.error("MCP upstream URL must be an HTTPS URL without credentials")
        return JSONResponse(
            status_code=503,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32003, "message": "MCP upstream is unavailable"},
            },
        )
    try:
        token = await asyncio.to_thread(credential.get_token, scope)
    except AzureError as exc:
        logger.error("MCP managed identity token acquisition failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32003, "message": "MCP upstream is unavailable"},
            },
        )
    headers = _upstream_headers(request)
    headers[WORKLOAD_HEADER] = f"Bearer {token.token}"
    headers["Content-Type"] = "application/json"

    try:
        upstream_response = await _post_upstream(
            upstream_url, await request.body(), headers
        )
    except httpx.RequestError as exc:
        logger.error("MCP upstream request failed: %s", exc)
        return JSONResponse(
            status_code=502,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32003, "message": "MCP upstream is unavailable"},
            },
        )

    return Response(
        content=upstream_response.content,
        status_code=upstream_response.status_code,
        media_type=upstream_response.headers.get("content-type", "application/json"),
    )


@app.post("/")
@app.post("/mcp")
async def mcp_handler(request: Request) -> Response:
    """Serve the native MCP endpoint consumed by APIM and Foundry agents."""
    return await _relay_mcp(request)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        log_level="info",
        access_log=False,  # raw paths and query strings can carry identifiers
    )
