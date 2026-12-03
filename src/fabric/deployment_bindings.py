from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from .auth import validate_setup_fabric_auth
from .fabric_client import canonical_fabric_id

if TYPE_CHECKING:
    from .config import FabricRuntimeConfig


class FabricDeploymentBindingError(ValueError):
    """A Fabric runtime binding is invalid for the selected deployment."""


def validate_setup_fabric_targets(
    workspace_id: str,
    *,
    lakehouse_id: str | None = None,
    gold_grounding_agent_id: str | None = None,
    gold_grounding_tool_name: str | None = None,
    subscription_id: str | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Reject consumed Fabric targets that conflict with deployment bindings."""
    environment = os.environ if env is None else env
    for configured, label, variable in (
        (workspace_id, "fabric.workspace_id", "FABRIC_WORKSPACE_ID"),
        (lakehouse_id, "fabric.lakehouse_id", "FABRIC_LAKEHOUSE_ID"),
        (
            gold_grounding_agent_id,
            "fabric.gold_grounding_agent.item_id",
            "FABRIC_GOLD_GROUNDING_AGENT_ID",
        ),
        (
            subscription_id,
            "fabric.capacity.subscription_id",
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        ),
        (subscription_id, "fabric.capacity.subscription_id", "AZURE_SUBSCRIPTION_ID"),
    ):
        if configured is None:
            continue
        expected = environment.get(variable, "").strip()
        if expected and canonical_fabric_id(configured, label) != canonical_fabric_id(
            expected, variable
        ):
            raise ValueError(f"{label} does not match {variable}")

    expected_tool = environment.get("FABRIC_GOLD_GROUNDING_TOOL_NAME", "").strip()
    if gold_grounding_tool_name is not None and expected_tool:
        if not isinstance(gold_grounding_tool_name, str):
            raise TypeError("fabric.gold_grounding_agent.tool_name must be a string")
        if gold_grounding_tool_name != expected_tool:
            raise ValueError(
                "fabric.gold_grounding_agent.tool_name does not match "
                "FABRIC_GOLD_GROUNDING_TOOL_NAME"
            )


def validate_setup_fabric_runtime(
    config: FabricRuntimeConfig,
    *,
    subscription_id: str | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Reject remote Fabric runtime settings that conflict with setup bindings."""
    try:
        validate_setup_fabric_auth(config.auth, env, validate_managed_identity=True)
        validate_setup_fabric_targets(
            config.workspace_id,
            lakehouse_id=config.lakehouse_id,
            subscription_id=subscription_id or config.capacity.subscription_id or None,
            env=env,
        )
    except ValueError as exc:
        raise FabricDeploymentBindingError(str(exc)) from exc
