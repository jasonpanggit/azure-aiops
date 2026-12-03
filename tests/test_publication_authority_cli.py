import json
from types import SimpleNamespace
from unittest.mock import Mock

import pyodbc
import pytest

import ontology_discovery.publication_authority_cli as authority_cli

CLIENT_ID = "4318b70e-9626-4866-abfd-b10dfc0a9d66"
WORKSPACE_ID = "4938f885-3e79-41b1-810a-80b55c01dbb7"
ITEM_ID = "b003a6fb-eb2a-4226-b079-6033be2ff354"
SERVER = "o45cujtupwcencjxrf6zruvbpi-qx4dqslzh2yudaikqc2vyao3w4.database.fabric.microsoft.com"
DATABASE = "aiops_publication_control_dev-b003a6fb-eb2a-4226-b079-6033be2ff354"


def test_authority_composition_uses_only_exact_dedicated_identity_and_sql_item(
    tmp_path, monkeypatch,
):
    review_path = tmp_path / "review.json"
    review_path.write_text("{}")
    policy_path = tmp_path / "maintenance-policy.json"
    expected_target = {
        "tenant_id": "262a3a77-7d74-4684-8937-897d98d2a17a",
        "subscription_id": "890c9bfc-d09c-4143-9ce5-465e75e3eecc",
        "connection_id": "demo",
        "workspace_id": WORKSPACE_ID,
        "item_id": ITEM_ID,
        "definition_fingerprint": "sha256:" + "1" * 64,
    }
    policy_path.write_text(json.dumps({"expected_target": expected_target}))
    config_path = tmp_path / "authority.json"
    config_path.write_text(json.dumps({
        "authority_client_id": CLIENT_ID,
        "target_id": "191c9b47-2839-4983-97e8-2d8c6f1889eb",
        "review_path": str(review_path),
        "control_database": {
            "workspace_id": WORKSPACE_ID,
            "item_id": ITEM_ID,
            "server": SERVER,
            "database": DATABASE,
            "fabric_item": {
                "type": "SQLDatabase",
                "id": ITEM_ID,
                "workspaceId": WORKSPACE_ID,
                "properties": {
                    "databaseName": DATABASE,
                    "serverFqdn": SERVER + ",1433",
                },
            },
        },
    }))
    env = {
        "ONTOLOGY_PUBLICATION_AUTHORITY_CONFIG": str(config_path),
        "ONTOLOGY_MAINTENANCE_POLICY_CONFIG": str(policy_path),
        "ONTOLOGY_PUBLICATION_AUTHORITY_CLIENT_ID": CLIENT_ID,
        "AZURE_CLIENT_ID": CLIENT_ID,
    }
    credential = object()
    reader = SimpleNamespace(trust_context=object())
    build_reader = Mock(return_value=reader)
    issuer = object()
    issuer_ctor = Mock(return_value=issuer)
    control_ctor = Mock()
    sql_authority_ctor = Mock()
    monkeypatch.setattr(authority_cli, "build_production_reader", build_reader)
    monkeypatch.setattr(authority_cli, "PublicationAuthorityIssuer", issuer_ctor)
    monkeypatch.setattr(authority_cli, "SqlPublicationControl", control_ctor)
    monkeypatch.setattr(authority_cli, "SqlPublicationAuthority", sql_authority_ctor)

    result = authority_cli.build_publication_authority_issuer(
        env, credential_factory=lambda client_id: (assert_client_id(client_id), credential)[1],
    )

    assert result is issuer
    assert pyodbc.pooling is False
    assert control_ctor.call_args.kwargs["expected_client_id"] == CLIENT_ID
    assert sql_authority_ctor.call_args.kwargs["expected_client_id"] == CLIENT_ID
    assert build_reader.call_args.args[0] == env
    assert build_reader.call_args.kwargs["authority"] is sql_authority_ctor.return_value
    assert issuer_ctor.call_args.kwargs["target_id"] == "191c9b47-2839-4983-97e8-2d8c6f1889eb"
    assert issuer_ctor.call_args.kwargs["expected_target"] == expected_target
    assert issuer_ctor.call_args.kwargs["authority"] is sql_authority_ctor.return_value


def assert_client_id(value):
    assert value == CLIENT_ID


@pytest.mark.parametrize("configured_id", ["", "00000000-0000-0000-0000-000000000001"])
def test_authority_composition_rejects_nonmatching_process_identity(tmp_path, configured_id):
    config_path = tmp_path / "authority.json"
    config_path.write_text(json.dumps({
        "authority_client_id": CLIENT_ID,
        "target_id": "191c9b47-2839-4983-97e8-2d8c6f1889eb",
        "review_path": str(tmp_path / "review.json"),
        "control_database": {},
    }))
    with pytest.raises(authority_cli.MaintenanceConfigError, match="identity_required"):
        authority_cli.build_publication_authority_issuer({
            "ONTOLOGY_PUBLICATION_AUTHORITY_CONFIG": str(config_path),
            "ONTOLOGY_MAINTENANCE_POLICY_CONFIG": str(tmp_path / "policy.json"),
            "ONTOLOGY_PUBLICATION_AUTHORITY_CLIENT_ID": CLIENT_ID,
            "AZURE_CLIENT_ID": configured_id,
        }, credential_factory=lambda _: pytest.fail("credential must not be created"))


def test_authority_cli_issues_only_selected_operation(capsys):
    issuer = Mock()
    issuer.issue.return_value = "a" * 64

    assert authority_cli.main(
        ["restore"],
        environ={},
        issuer_factory=lambda _: issuer,
    ) == 0

    issuer.issue.assert_called_once_with("restore")
    assert capsys.readouterr().out.strip() == "a" * 64


def test_authority_cli_returns_fail_closed_error(capsys):
    def denied(_):
        raise authority_cli.MaintenanceConfigError("publication_authority_identity_required")

    assert authority_cli.main(["admit"], environ={}, issuer_factory=denied) == 2
    assert "publication_authority_identity_required" in capsys.readouterr().err
