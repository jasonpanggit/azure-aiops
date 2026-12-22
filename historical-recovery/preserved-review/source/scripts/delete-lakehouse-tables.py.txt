#!/usr/bin/env .venv/bin/python3
"""Delete classified tables from Fabric lakehouse to prepare for regeneration test.

Usage:
    .venv/bin/python scripts/delete-lakehouse-tables.py \
        --fabric-config <setup-config> --classification-file <reviewed-classification>

The config may instead be selected with AIOPS_FABRIC_CONFIG. Set
AZURE_TENANT_ID or AIOPS_DEPLOYMENT_TENANT_ID, FABRIC_WORKSPACE_ID, and
FABRIC_LAKEHOUSE_ID from the selected deployment. Service-principal auth
also requires AZURE_CLIENT_ID and the configured secret environment variable.
For a user-assigned managed identity, AZURE_CLIENT_ID must match the configured
managed_identity_client_id; leave both unset for a system-assigned identity.
The classification must include a target object with matching tenant_id,
workspace_id, and lakehouse_id.

Deletes the reviewed classification's ontology-derivative and unknown-table
selections. Review the classification and target before running the script.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fabric.auth import FabricAuthConfig, build_credential, validate_setup_fabric_auth
from fabric.deployment_bindings import validate_setup_fabric_targets
from fabric.fabric_client import canonical_fabric_id
from storage.onelake_writer import OneLakeWriter


def main() -> int:
    """Delete classified tables only from an explicitly bound deployment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fabric-config", default=os.environ.get("AIOPS_FABRIC_CONFIG", ""))
    parser.add_argument("--classification-file", default="")
    args = parser.parse_args()
    if not args.fabric_config.strip():
        print(
            "error: set --fabric-config or AIOPS_FABRIC_CONFIG to the deployment config",
            file=sys.stderr,
        )
        return 1
    config_path = Path(args.fabric_config)
    if not config_path.is_file():
        print(f"error: {config_path} not found", file=sys.stderr)
        return 1
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        print(f"error: unable to read Fabric config ({type(exc).__name__})", file=sys.stderr)
        return 1
    if not isinstance(raw, dict) or not isinstance(raw.get("fabric"), dict):
        print("error: Fabric config must contain a fabric mapping", file=sys.stderr)
        return 1
    fabric_cfg = raw["fabric"]
    raw_auth = fabric_cfg.get("auth")
    if raw_auth is not None and not isinstance(raw_auth, dict):
        print("error: fabric.auth must be a mapping", file=sys.stderr)
        return 1
    auth_cfg = FabricAuthConfig.from_mapping(raw_auth or {})
    try:
        workspace_id = canonical_fabric_id(fabric_cfg.get("workspace_id"), "fabric.workspace_id")
        lakehouse_id = canonical_fabric_id(fabric_cfg.get("lakehouse_id"), "fabric.lakehouse_id")
        tenant_variables = ("AZURE_TENANT_ID", "AIOPS_DEPLOYMENT_TENANT_ID")
        tenant_bindings = {
            name: canonical_fabric_id(value, name)
            for name in tenant_variables
            if (value := os.environ.get(name, "").strip())
        }
        if not tenant_bindings:
            raise ValueError("AZURE_TENANT_ID or AIOPS_DEPLOYMENT_TENANT_ID must be set")
        if auth_cfg.mode not in {"service_principal", "managed_identity"}:
            raise ValueError("fabric.auth.mode must be service_principal or managed_identity")
        if auth_cfg.mode == "service_principal":
            client_id = os.environ.get("AZURE_CLIENT_ID", "").strip()
            if not client_id:
                raise ValueError("AZURE_CLIENT_ID must be set for service-principal auth")
            canonical_fabric_id(client_id, "AZURE_CLIENT_ID")
        else:
            client_id = os.environ.get("AZURE_CLIENT_ID", "").strip()
            configured_client = auth_cfg.managed_identity_client_id.strip()
            if bool(client_id) != bool(configured_client) or (
                client_id
                and canonical_fabric_id(client_id, "AZURE_CLIENT_ID")
                != canonical_fabric_id(
                    configured_client, "fabric.auth.managed_identity_client_id"
                )
            ):
                raise ValueError(
                    "fabric.auth.managed_identity_client_id must match AZURE_CLIENT_ID"
                )
        for name in ("FABRIC_WORKSPACE_ID", "FABRIC_LAKEHOUSE_ID"):
            if not os.environ.get(name, "").strip():
                raise ValueError(f"{name} must be set")
        validate_setup_fabric_auth(auth_cfg)
        validate_setup_fabric_targets(workspace_id, lakehouse_id=lakehouse_id)
        if auth_cfg.mode == "managed_identity" and auth_cfg.tenant_id:
            configured_tenant = canonical_fabric_id(auth_cfg.tenant_id, "fabric.auth.tenant_id")
            for name, tenant in tenant_bindings.items():
                if configured_tenant != tenant:
                    raise ValueError(f"fabric.auth.tenant_id does not match {name}")
    except (TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    lakehouse_name = fabric_cfg.get("lakehouse_name", "operational_context_graph")

    if not args.classification_file.strip():
        print("error: set --classification-file to a reviewed classification", file=sys.stderr)
        return 1
    classification_path = Path(args.classification_file)
    if not classification_path.is_file():
        print(f"error: {classification_path} not found", file=sys.stderr)
        return 1
    try:
        classification = json.loads(classification_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"error: unable to read classification ({type(exc).__name__})", file=sys.stderr)
        return 1

    try:
        target = classification.get("target") if isinstance(classification, dict) else None
        if not isinstance(target, dict):
            raise TypeError("classification.target must be a mapping")
        classified_tenant = canonical_fabric_id(target.get("tenant_id"), "classification.target.tenant_id")
        classified_workspace = canonical_fabric_id(
            target.get("workspace_id"), "classification.target.workspace_id"
        )
        classified_lakehouse = canonical_fabric_id(
            target.get("lakehouse_id"), "classification.target.lakehouse_id"
        )
        for name, tenant in tenant_bindings.items():
            if classified_tenant != tenant:
                raise ValueError(f"classification.target.tenant_id does not match {name}")
        if classified_workspace != workspace_id or classified_lakehouse != lakehouse_id:
            raise ValueError("classification.target does not match the selected Fabric targets")
        analysis = classification.get("deletion_analysis")
        if not isinstance(analysis, dict):
            raise TypeError("classification.deletion_analysis must be a mapping")
        derivatives = analysis.get("safe_to_delete_ontology_derivatives")
        unknown = analysis.get("safe_to_delete_unknown")
        if not isinstance(derivatives, list) or not isinstance(unknown, list):
            raise TypeError("classification table selections must be lists")
        tables_to_delete = derivatives + unknown
        if any(
            not isinstance(table, str) or re.fullmatch(r"[A-Za-z0-9_]+", table) is None
            for table in tables_to_delete
        ):
            raise ValueError("classification contains an invalid table name")
        if len(set(tables_to_delete)) != len(tables_to_delete):
            raise ValueError("classification contains duplicate table names")
    except (TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Preparing to delete {len(tables_to_delete)} tables")
    print(f"  Workspace: {workspace_id}")
    print(f"  Lakehouse: {lakehouse_name}")
    print()

    # Build credential
    try:
        credential = build_credential(auth_cfg)
        print("✓ Credential configured")
    except Exception as e:
        print(f"✗ Authentication failed: {e}")
        return 1

    # Initialize OneLakeWriter
    try:
        onelake = OneLakeWriter(
            workspace_id=workspace_id,
            lakehouse_id=lakehouse_id,
            workspace_name=fabric_cfg.get("workspace_name", ""),
            lakehouse_name=lakehouse_name,
            credential=credential,
        )
        print(f"✓ OneLakeWriter initialized")
    except Exception as e:
        print(f"✗ OneLakeWriter initialization failed: {e}")
        return 1

    # Delete tables
    deleted_count = 0
    failed_count = 0
    failed_tables = []

    print(f"\nDeleting {len(tables_to_delete)} tables...")
    for i, table_name in enumerate(sorted(tables_to_delete), 1):
        try:
            file_system = onelake.service.get_file_system_client(workspace_id)
            table_path = str(PurePosixPath(lakehouse_id) / "Tables" / table_name)
            directory = file_system.get_directory_client(table_path)

            directory.delete_directory()
            deleted_count += 1
            if i % 20 == 0 or i == len(tables_to_delete):
                print(f"  [{i:3d}/{len(tables_to_delete)}] ✓ {table_name}")
        except Exception as e:
            error_str = str(e)
            if "ResourceNotFoundError" in error_str or "ResourceNotFound" in error_str:
                # Table doesn't exist, still count as success
                deleted_count += 1
            else:
                failed_count += 1
                failed_tables.append((table_name, error_str))

    print(f"\n" + "=" * 70)
    print(f"DELETION COMPLETE")
    print(f"=" * 70)
    print(f"Successfully deleted/not found: {deleted_count}/{len(tables_to_delete)}")
    print(f"Failed (actual errors): {failed_count}")

    if failed_tables:
        print(f"\nFailed tables (sample):")
        for tbl, err in failed_tables[:5]:
            print(f"  - {tbl}: {err[:80]}")
        if len(failed_tables) > 5:
            print(f"  ... +{len(failed_tables) - 5} more")

    # Save results
    results = {
        "tables_to_delete": len(tables_to_delete),
        "deleted": deleted_count,
        "failed": failed_count,
        "reduction": len(tables_to_delete) if failed_count == 0 else deleted_count,
    }

    with open(".planning/deletion-results.json", "w") as f:
        json.dump(results, f, indent=2)

    print(f"\nResults saved to: .planning/deletion-results.json")

    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
