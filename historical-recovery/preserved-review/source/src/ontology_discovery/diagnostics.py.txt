"""Content-free timing diagnostics for correlated coordinator stages."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager

from onboarding.inventory_coverage import InventoryCoverageError

_INVENTORY_COVERAGE_REASONS = frozenset(
    {
        "inventory_firewall_policy_unresolved",
        "inventory_dns_link_unresolved",
        "inventory_attack_path_graph_unproved",
        "cost_coverage_incomplete",
    }
)


def failure_location(exc: BaseException) -> dict[str, str | int]:
    """Return bounded application traceback metadata, never paths or local values."""
    location: dict[str, str | int] = {
        "module": "unknown", "function": "unknown", "line": 0, "reason": "unclassified",
    }
    traceback = exc.__traceback__
    while traceback is not None:
        frame = traceback.tb_frame
        module = frame.f_globals.get("__name__")
        function = frame.f_code.co_name
        if (
            isinstance(module, str)
            and len(module) <= 128
            and module.split(".", 1)[0] in {
                "ontology_discovery", "onboarding", "fabric", "storage", "intelligence",
            }
            and all(part.isidentifier() for part in module.split("."))
            and len(function) <= 128
            and function.isidentifier()
        ):
            location.update(module=module, function=function, line=traceback.tb_lineno)
        traceback = traceback.tb_next
    reasons = {
        "Patch snapshot tenant identity is required": "patch_snapshot_tenant_missing",
        "Patch snapshot tenant identity is ambiguous": "patch_snapshot_tenant_conflict",
        "Patch snapshot source status requires exactly one subscription": "patch_snapshot_scope_invalid",
        "inventory_manifest.runId must not be empty": "inventory_manifest_run_id_missing",
        "inventory_generation_missing": "inventory_generation_missing",
        "inventory_manifest_missing": "inventory_manifest_missing",
        "Source status connection tenant is required": "source_status_tenant_missing",
        "Source status connection tenant conflicts": "source_status_tenant_conflict",
        "Source status subscription scope is invalid": "source_status_scope_invalid",
        "Source status subscription scope conflicts": "source_status_scope_conflict",
    }
    if type(exc) in (ValueError, RuntimeError, TypeError) and len(exc.args) == 1:
        message = exc.args[0]
        if isinstance(message, str):
            location["reason"] = reasons.get(message, "unclassified")
    elif type(exc) is InventoryCoverageError and len(exc.args) == 1:
        message = exc.args[0]
        if type(message) is str and message in _INVENTORY_COVERAGE_REASONS:
            location["reason"] = message
    return location


def configure_diagnostics() -> None:
    """Enable coordinator INFO events on stderr without enabling SDK HTTP logs."""
    for name in ("ontology_discovery", "aiops.ontology_discovery"):
        logger = logging.getLogger(name)
        if not logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
            logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False


@contextmanager
def timed_stage(
    logger: logging.Logger, stage: str, run_id: str, **counts: int,
) -> Iterator[None]:
    """Log stage duration and interruption without exception or evidence content."""
    started = time.monotonic()
    logger.info(
        "ontology_stage event=start stage=%s run_id=%s counts=%s",
        stage, run_id, counts,
    )
    try:
        yield
    except BaseException as exc:
        location = failure_location(exc)
        logger.warning(
            "ontology_stage event=interrupted stage=%s run_id=%s elapsed_ms=%.1f exception_type=%s "
            "failure_module=%s failure_function=%s failure_line=%s failure_reason=%s",
            stage, run_id, (time.monotonic() - started) * 1000, type(exc).__name__,
            location["module"], location["function"], location["line"], location["reason"],
        )
        raise
    else:
        logger.info(
            "ontology_stage event=complete stage=%s run_id=%s elapsed_ms=%.1f counts=%s",
            stage, run_id, (time.monotonic() - started) * 1000, counts,
        )
