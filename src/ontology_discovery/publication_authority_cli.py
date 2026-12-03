"""Explicit standalone entry point for the separate SQL publication authority."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from azure.identity import ManagedIdentityCredential

from .maintenance_release import (
    MaintenanceConfigError,
    MaintenanceDenied,
    build_production_reader,
)
from .publication_authority import PublicationAuthorityIssuer
from .sql_publication_control import (
    FabricSqlControlTarget,
    SqlPublicationAuthority,
    SqlPublicationControl,
    SqlPublicationError,
)


def _read_json(path: str) -> Mapping[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise MaintenanceConfigError(
            "publication_authority_config_invalid"
        ) from None
    if not isinstance(value, Mapping):
        raise MaintenanceConfigError("publication_authority_config_invalid")
    return value


def build_publication_authority_issuer(
    environ: Mapping[str, str] | None = None,
    *,
    credential_factory: Callable[[str], Any] | None = None,
) -> PublicationAuthorityIssuer:
    """Build the isolated issuer from deployment-owned config and identity.

    This composition is for a dedicated authority process only. It must not be
    called from the coordinator, publisher, API, or discovery worker.
    """
    env = os.environ if environ is None else environ
    config_path = str(env.get("ONTOLOGY_PUBLICATION_AUTHORITY_CONFIG") or "").strip()
    policy_path = str(env.get("ONTOLOGY_MAINTENANCE_POLICY_CONFIG") or "").strip()
    if (
        not config_path
        or not policy_path
        or not Path(config_path).is_absolute()
        or not Path(policy_path).is_absolute()
    ):
        raise MaintenanceConfigError("publication_authority_config_required")

    config = _read_json(config_path)
    if set(config) != {
        "authority_client_id",
        "target_id",
        "review_path",
        "control_database",
    }:
        raise MaintenanceConfigError("publication_authority_config_invalid")

    client_id = config.get("authority_client_id")
    if (
        type(client_id) is not str
        or not client_id
        or env.get("ONTOLOGY_PUBLICATION_AUTHORITY_CLIENT_ID") != client_id
        or env.get("AZURE_CLIENT_ID") != client_id
    ):
        raise MaintenanceConfigError("publication_authority_identity_required")

    control_target_config = config.get("control_database")
    if not isinstance(control_target_config, Mapping) or set(control_target_config) != {
        "workspace_id",
        "item_id",
        "server",
        "database",
        "fabric_item",
    }:
        raise MaintenanceConfigError("publication_authority_config_invalid")
    if not isinstance(control_target_config.get("fabric_item"), Mapping):
        raise MaintenanceConfigError("publication_authority_target_invalid")
    try:
        target = FabricSqlControlTarget(
            workspace_id=control_target_config["workspace_id"],
            item_id=control_target_config["item_id"],
            server=control_target_config["server"],
            database=control_target_config["database"],
        )
        target.verify_item(control_target_config["fabric_item"])
    except (AttributeError, KeyError, SqlPublicationError, TypeError):
        raise MaintenanceConfigError("publication_authority_target_invalid") from None

    review_path = config.get("review_path")
    if type(review_path) is not str or not Path(review_path).is_absolute():
        raise MaintenanceConfigError("publication_authority_config_invalid")
    policy = _read_json(policy_path)
    expected_target = policy.get("expected_target")
    if not isinstance(expected_target, Mapping):
        raise MaintenanceConfigError("publication_authority_policy_invalid")

    try:
        import pyodbc
    except ImportError:
        raise MaintenanceConfigError("publication_authority_sql_driver_missing") from None
    # This CLI is a fresh, dedicated process. Disable ODBC pooling before its
    # first SQL connection so an access-token session cannot be reused.
    pyodbc.pooling = False
    if pyodbc.pooling is not False:
        raise MaintenanceConfigError("publication_authority_sql_pooling_enabled")

    credential = (
        credential_factory(client_id)
        if credential_factory is not None
        else ManagedIdentityCredential(client_id=client_id)
    )
    control = SqlPublicationControl(
        target, credential, expected_client_id=client_id,
    )
    authority = SqlPublicationAuthority(
        target, credential, expected_client_id=client_id,
    )
    reader = build_production_reader(env, authority=authority)
    if reader is None:
        raise MaintenanceConfigError("publication_authority_policy_required")
    return PublicationAuthorityIssuer(
        trust=reader.trust_context,
        release_reader=reader,
        control=control,
        authority=authority,
        target_id=config["target_id"],
        expected_target=expected_target,
        review_source=lambda: _read_json(review_path),
    )


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    issuer_factory: Callable[..., PublicationAuthorityIssuer] = (
        build_publication_authority_issuer
    ),
) -> int:
    """Issue one explicitly selected admit/restore grant or fail closed."""
    parser = argparse.ArgumentParser(
        prog="aiops-publication-authority",
        description="Issue an exact maintenance grant through the SQL authority.",
    )
    parser.add_argument("operation", choices=("admit", "restore"))
    args = parser.parse_args(argv)
    try:
        issuer = issuer_factory(environ)
        print(issuer.issue(args.operation))
        return 0
    except (MaintenanceConfigError, MaintenanceDenied, SqlPublicationError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
