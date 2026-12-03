"""Setup-bound target validation for the Data Agent transport."""

from __future__ import annotations

import os
import uuid
from collections.abc import Mapping


def canonical_fabric_id(value: object, label: str) -> str:
    """Return a canonical nonzero Fabric UUID or raise a validation error."""
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a nonzero UUID")
    try:
        identifier = uuid.UUID(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a nonzero UUID") from exc
    if not identifier.int:
        raise ValueError(f"{label} must be a nonzero UUID")
    return str(identifier)


def validate_setup_fabric_targets(
    workspace_id: str,
    *,
    gold_grounding_agent_id: str | None = None,
    gold_grounding_tool_name: str | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Reject Data Agent targets that conflict with deployment bindings."""
    environment = os.environ if env is None else env
    for configured, label, variable in (
        (workspace_id, "fabric.workspace_id", "FABRIC_WORKSPACE_ID"),
        (
            gold_grounding_agent_id,
            "fabric.gold_grounding_agent.item_id",
            "FABRIC_GOLD_GROUNDING_AGENT_ID",
        ),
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
