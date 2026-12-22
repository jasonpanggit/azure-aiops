"""Availability reporting for the not-yet-admitted Data Agent integration."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable

_LOGGER = logging.getLogger("aiops.api.data_agent")
_UNAVAILABLE_WARNING = (
    "Fabric Data Agent enrichment is unavailable because its evidence "
    "admission and audit controls are not configured."
)


def data_agent_unavailable_warnings() -> tuple[str, ...]:
    """Report a requested rollout without treating the flag as approval."""
    value = os.environ.get("AIOPS_ENABLE_DATA_AGENT_GROUNDING", "").strip().casefold()
    if value in {"1", "true", "yes", "on"}:
        return (_UNAVAILABLE_WARNING,)
    if value not in {"", "0", "false", "no", "off"}:
        _LOGGER.error(
            "invalid AIOPS_ENABLE_DATA_AGENT_GROUNDING value; enrichment disabled"
        )
    return ()


def merge_warnings(warnings: Iterable[str], additions: Iterable[str]) -> list[str]:
    """Append additional warnings without duplicating existing messages."""
    result = list(warnings)
    for warning in additions:
        if warning not in result:
            result.append(warning)
    return result
