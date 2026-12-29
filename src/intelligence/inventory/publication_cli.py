"""Finite registered-connection inventory publication for Container Apps Jobs."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import httpx

from api.inventory_orchestration import (
    run_inventory_refresh_all_connections,
    validate_inventory_product_receipt,
)
from fabric.domain_refresh import hashed_connections, run_domain_refresh_locked
from fabric.graph_refresh import (
    GraphRefreshAmbiguousError,
    GraphRefresher,
)
from fabric.product_publisher import (
    PreCasRejectionError,
    ProductPublicationSafetyError,
    ProductPublicationUncertainError,
)
from onboarding.config import ConnectorConfig
from onboarding.log_redaction import install_log_redaction, log_ref
from storage.locking import RunLock
from storage.onelake_documents import OneLakeDocumentStore
from storage.renewing_run import renewing_run_lock

_LOGGER = logging.getLogger(__name__)
_SAFE_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")


def _safe_id(value: object) -> str | None:
    return value if isinstance(value, str) and _SAFE_ID.fullmatch(value) else None


def _emit(summary: dict[str, Any], outcome: str, *, generation: object = None, probe: object = None) -> None:
    """Print the single terminal JSON line and log the same classification.

    ``outcome`` is one of ``success``, ``pre_cas_rejection`` (the candidate was refused
    before the pointer moved; the previous generation still serves), ``uncertain_promotion``
    (the pointer may or may not have moved; inspect it before retrying),
    ``downstream_failure`` (the product was promoted but a later step failed),
    ``acquisition_incomplete``, ``blocked`` or ``failure``. Only fixed identifiers appear,
    never exception text or row data.
    """
    generation_id, probe_id = _safe_id(generation), _safe_id(probe)
    print(json.dumps(
        {**summary, "outcome": outcome, "generation": generation_id, "probe": probe_id},
        sort_keys=True,
    ))
    log = _LOGGER.info if outcome == "success" else _LOGGER.warning
    log(
        "inventory_publication_outcome outcome=%s generation=%s probe=%s",
        outcome, generation_id or "none", probe_id or "none",
    )


def _graph_refresher(state_root: str, guard=lambda: None) -> GraphRefresher | None:
    workspace = os.environ.get("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", "").strip()
    graph = os.environ.get("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", "").strip()
    if not workspace and not graph:
        return None
    if not workspace or not graph:
        raise ValueError("Graph refresh requires both workspace and graph model ids")
    from azure.identity import DefaultAzureCredential

    return GraphRefresher(
        DefaultAzureCredential(),
        workspace_id=workspace,
        graph_model_id=graph,
        state_store=OneLakeDocumentStore(state_root),
        guard=guard,
        http_client=httpx.Client(),
    )


def main() -> int:
    """Acquire registered inventory and publish it using the job identity."""
    install_log_redaction()
    names = ("AIOPS_CONFIG_PATH", "AIOPS_FABRIC_CONFIG", "AIOPS_CONNECTION_HOME")
    config = {name: os.environ.get(name, "").strip() for name in names}
    missing = [name for name, value in config.items() if not value]
    if missing:
        raise ValueError("Missing inventory publication configuration: " + ", ".join(missing))
    source_config = ConnectorConfig.load(config["AIOPS_CONFIG_PATH"])
    combined_bootstrap_generation = os.environ.get(
        "AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", ""
    ).strip()
    if combined_bootstrap_generation and source_config.identity_source != "inventory":
        raise ValueError(
            "combined history bootstrap requires inventory identity; "
            "set AIOPS_IDENTITY_SOURCE=inventory"
        )
    with renewing_run_lock(RunLock(source_config.output_dir)) as lock:
        refresher = _graph_refresher(config["AIOPS_CONNECTION_HOME"], lock.assert_held)
        if refresher is not None:
            try:
                refresher.assert_ready()
            except GraphRefreshAmbiguousError as exc:
                _emit({
                    "status": "blocked",
                    "connections": {},
                    "source_generation": None,
                    "publication_status": "not_started",
                    "tables": [],
                    "graph_refresh": {
                        "status": "ambiguous",
                        "operator_review_required": True,
                        "reason": str(exc),
                    },
                }, "blocked")
                return 1
        lock.assert_held()
        failed: dict[str, Any] = {"status": "failed", "connections": {}, "tables": []}
        try:
            result = run_inventory_refresh_all_connections(
                config["AIOPS_CONFIG_PATH"],
                fabric_config_path=config["AIOPS_FABRIC_CONFIG"],
                registry_root=config["AIOPS_CONNECTION_HOME"],
                require_all_connections=True,
                assert_lock_held=lock.assert_held,
            )
        except PreCasRejectionError as exc:
            _emit(failed, "pre_cas_rejection", generation=exc.generation, probe=exc.probe)
            return 1
        except ProductPublicationUncertainError:
            _emit(failed, "uncertain_promotion")
            return 1
        except ProductPublicationSafetyError:
            _emit(failed, "failure")
            return 1
        except Exception:
            _emit(failed, "failure")
            raise
        publication = result.get("fabric_publication") or {}
        published = (
            result["status"] == "completed"
            and publication.get("status") == "completed"
        )
        promoted_generation = (publication.get("inventoryProduct") or {}).get("generationId")
        graph_refresh: dict[str, object] | None = None
        domain_refresh: dict[str, object] | None = None
        if published:
            try:
                combined = result.get("combined_manifest") or {}
                validate_inventory_product_receipt(publication, str(combined.get("runId") or ""))
                domain_refresh = run_domain_refresh_locked(
                    source_config,
                    fabric_config_path=config["AIOPS_FABRIC_CONFIG"],
                    registry_root=config["AIOPS_CONNECTION_HOME"],
                    assert_lock_held=lock.assert_held,
                    graph_refresher=refresher,
                    combined_bootstrap_generation=combined_bootstrap_generation,
                )
                lock.assert_held()
                graph_refresh = domain_refresh.get("graph_refresh")
            except Exception:
                _emit(failed, "downstream_failure", generation=promoted_generation)
                raise
    summary = {
        "status": result["status"],
        "connections": {
            log_ref(key): value["status"]
            for key, value in result["connections"].items()
        },
        "source_generation": publication.get("sourceRunId"),
        "publication_status": publication.get("status"),
        "tables": publication.get("fabricTables") or [],
        "graph_refresh": graph_refresh,
        "domain_refresh": hashed_connections(domain_refresh),
    }
    refresh_ok = graph_refresh is None or graph_refresh.get("status") == "Completed"
    domain_ok = (
        domain_refresh is not None and domain_refresh.get("status") == "completed"
    )
    succeeded = published and domain_ok and refresh_ok
    if succeeded:
        outcome = "success"
    elif published:
        outcome = "downstream_failure"
    else:
        outcome = "acquisition_incomplete"
    _emit(summary, outcome, generation=promoted_generation)
    return 0 if succeeded else 1


if __name__ == "__main__":
    # Only our own loggers go to INFO so the success outcome line is kept. Third-party SDKs stay
    # at WARNING: azure-core's per-request HTTP logging produced ~139k lines in 5 minutes.
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    # "__main__" is this module's logger name when run with `python -m`, as the job does.
    for _name in ("__main__", "intelligence", "fabric", "storage", "ontology", "onboarding"):
        logging.getLogger(_name).setLevel(logging.INFO)
    raise SystemExit(main())
