"""Identity and acquisition bindings for combined inventory generations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from storage.datasets import source_run_binding

INVENTORY_SOURCE_PROVENANCE_CONTRACT = "inventory-source-provenance/v1"


def validate_connection_identities(
    connection_ids: Sequence[str], identities: Mapping[str, Mapping[str, str]]
) -> dict[str, dict[str, str]]:
    """Validate non-secret tenant/subscription identities for a selected scope."""
    if (
        not isinstance(identities, Mapping)
        or not connection_ids
        or any(not isinstance(value, str) or not value.strip() for value in connection_ids)
        or len({value.casefold() for value in connection_ids}) != len(connection_ids)
        or set(identities) != set(connection_ids)
    ):
        raise ValueError("Inventory source identities do not match selected connections")
    result = {}
    for connection_id in connection_ids:
        identity = identities[connection_id]
        if (
            not isinstance(identity, Mapping)
            or set(identity) != {"tenantId", "subscriptionId"}
            or any(
                not isinstance(identity[field], str)
                or not identity[field].strip()
                or identity[field] != identity[field].strip()
                for field in ("tenantId", "subscriptionId")
            )
        ):
            raise ValueError("Inventory source identity is invalid")
        result[connection_id] = dict(identity)
    return result


def validate_inventory_source_provenance(
    manifest: Mapping[str, Any],
    identities: Mapping[str, Mapping[str, str]],
) -> None:
    """Validate a verified combined manifest against current connection identities."""
    ids = manifest.get("sourceConnectionIds")
    runs = manifest.get("sourceRunIds")
    if (
        not isinstance(ids, list)
        or not isinstance(runs, list)
        or len(runs) != len(ids)
        or any(not isinstance(run, str) or not run.strip() for run in runs)
    ):
        raise ValueError("Inventory source provenance scope is invalid")
    expected = validate_connection_identities(ids, identities)
    provenance = manifest.get("inventorySourceProvenance")
    if (
        not isinstance(provenance, Mapping)
        or set(provenance) != {"contract", "sources"}
        or provenance["contract"] != INVENTORY_SOURCE_PROVENANCE_CONTRACT
        or not isinstance(provenance["sources"], list)
        or len(provenance["sources"]) != len(ids)
    ):
        raise ValueError("Inventory source provenance is missing or invalid")
    observed: set[str] = set()
    observed_runs = []
    for source in provenance["sources"]:
        if not isinstance(source, Mapping) or set(source) != {
            "connectionId", "tenantId", "subscriptionId", "runId", "manifestIntegrityHash"
        }:
            raise ValueError("Inventory source provenance entry is invalid")
        connection_id = source["connectionId"]
        if not isinstance(connection_id, str) or connection_id not in expected or connection_id in observed:
            raise ValueError("Inventory source provenance connection is invalid")
        run, _ = source_run_binding({
            "runId": source["runId"],
            "integrityHash": source["manifestIntegrityHash"],
        })
        for field in ("tenantId", "subscriptionId"):
            value = source[field]
            if (
                not isinstance(value, str)
                or not value.strip()
                or value != value.strip()
                or value.casefold() != expected[connection_id][field].casefold()
            ):
                raise ValueError("Inventory source provenance identity does not match active scope")
        observed.add(connection_id)
        observed_runs.append(run)
    if observed != set(ids) or sorted(observed_runs) != sorted(runs):
        raise ValueError("Inventory source provenance acquisition bindings are invalid")
