"""Configuration for API-owned Azure subscription discovery."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import UUID

import yaml

from storage.fs import is_onelake_uri


@dataclass(frozen=True)
class ConnectorConfig:
    """Validated configuration shared by discovery and inventory services."""

    output_dir: Path | str
    subscriptions: tuple[str, ...] = field(default_factory=tuple)
    management_groups: tuple[str, ...] = field(default_factory=tuple)
    tenant_id: str = ""
    azure_mcp_command: tuple[str, ...] = ("azmcp",)
    page_size: int = 1000
    max_pages: int = 1000
    command_timeout_seconds: int = 60
    change_overlap_minutes: int = 10
    retain_raw_queries: bool = False
    max_query_workers: int = 5
    connection_context: Mapping[str, str] = field(default_factory=dict)
    cost_management_enabled: bool = True
    cost_management_lookback_days: int = 30
    identity_source: str = "arg"
    publish_timeout_seconds: int = 120

    def __post_init__(self) -> None:
        if is_onelake_uri(self.output_dir):
            object.__setattr__(self, "output_dir", str(self.output_dir).rstrip("/"))
        else:
            object.__setattr__(
                self, "output_dir", Path(self.output_dir).expanduser().resolve()
            )
        object.__setattr__(
            self,
            "connection_context",
            MappingProxyType(
                {
                    str(key): str(value)
                    for key, value in dict(self.connection_context or {}).items()
                    if str(value or "").strip()
                }
            ),
        )
        if not 1 <= self.page_size <= 1000:
            raise ValueError("page_size must be between 1 and 1000")
        if self.max_pages < 1:
            raise ValueError("max_pages must be positive")
        if self.cost_management_lookback_days < 1:
            raise ValueError("cost_management_lookback_days must be positive")
        if self.identity_source not in ("arg", "inventory"):
            raise ValueError("identity_source must be 'arg' or 'inventory'")

    @classmethod
    def load(
        cls, path: str | Path, *, env: Mapping[str, str] | None = None
    ) -> ConnectorConfig:
        """Load configuration using the supplied environment or the process environment."""
        values = os.environ if env is None else env
        config_path = Path(path).expanduser().resolve()
        payload: dict[str, Any] = yaml.safe_load(config_path.read_text()) or {}
        azure = payload.get("azure") or {}
        use_deployment_scope = azure.get("use_deployment_scope", False)
        if not isinstance(use_deployment_scope, bool):
            raise TypeError("azure.use_deployment_scope must be boolean")
        subscriptions = tuple(str(x) for x in (azure.get("subscriptions") or []))
        management_groups = tuple(
            str(x) for x in (azure.get("management_groups") or [])
        )
        tenant_id = str(azure.get("tenant_id") or "")
        if use_deployment_scope:
            if tenant_id or subscriptions or management_groups:
                raise ValueError(
                    "azure.use_deployment_scope cannot be combined with a "
                    "configured tenant, subscription, or management group"
                )
            resolved: list[str] = []
            for name in (
                "AIOPS_DEPLOYMENT_TENANT_ID",
                "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
            ):
                value = str(values.get(name) or "").strip()
                try:
                    identifier = UUID(value)
                except ValueError as exc:
                    raise ValueError(f"{name} must be a nonzero UUID") from exc
                if not identifier.int:
                    raise ValueError(f"{name} must be a nonzero UUID")
                resolved.append(str(identifier))
            tenant_id, subscription_id = resolved
            subscriptions = (subscription_id,)
        cost = azure.get("cost_management") or {}
        storage = payload.get("storage") or {}
        # A scoped connector override takes precedence; otherwise AIOPS_HOME
        # keeps refresh output aligned with the API's connection registry.
        raw_output_dir = str(
            values.get("AIOPS_CONNECTOR_OUTPUT_DIR")
            or storage.get("output_dir")
            or values.get("AIOPS_HOME")
            or "./data"
        )
        if is_onelake_uri(raw_output_dir):
            output_dir: Path | str = raw_output_dir
        else:
            output_path = Path(raw_output_dir).expanduser()
            output_dir = (
                output_path
                if output_path.is_absolute()
                else config_path.parent / output_path
            )
        return cls(
            output_dir=output_dir,
            subscriptions=subscriptions,
            management_groups=management_groups,
            tenant_id=tenant_id,
            azure_mcp_command=tuple(
                str(item) for item in (azure.get("mcp_command") or ["azmcp"])
            ),
            page_size=int(azure.get("page_size") or 1000),
            max_pages=int(azure.get("max_pages") or 1000),
            command_timeout_seconds=int(azure.get("command_timeout_seconds") or 60),
            change_overlap_minutes=int(azure.get("change_overlap_minutes") or 10),
            retain_raw_queries=bool(storage.get("retain_raw_queries", False)),
            max_query_workers=int(azure.get("max_query_workers") or 5),
            cost_management_enabled=bool(cost.get("enabled", True)),
            cost_management_lookback_days=int(cost.get("lookback_days") or 30),
            identity_source=str(
                values.get("AIOPS_IDENTITY_SOURCE") or azure.get("identity_source") or "arg"
            ),
            publish_timeout_seconds=int(azure.get("publish_timeout_seconds", 120)),
        )

    @property
    def cost_management_lookback(self) -> timedelta:
        return timedelta(days=self.cost_management_lookback_days)
