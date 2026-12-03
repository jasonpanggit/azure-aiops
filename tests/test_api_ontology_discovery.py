"""Scope, authority, and CAS contracts for ontology discovery APIs."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.governance_snapshot import GovernanceSnapshot
from api.rbac import Authorizer, Grant, Principal
from api.routers.ontology_discovery import OntologyDiscoveryApi
from api.runtime import _ontology_api_roots, build_context
from api.scope import Scope
from api.telemetry import ApiTelemetry
from onboarding.service import SubscriptionOnboardingService
from ontology.subscription_connection import SubscriptionConnection
from ontology_discovery.command_intake import (
    CommandIntakeService,
    CoordinatorCommandConsumer,
)
from ontology_discovery.runtime import CoordinatorIntakeAdapter
from ontology_discovery.store import OntologyRunStore

NOW = datetime(2026, 9, 7, 1, 0, tzinfo=UTC)
SUB_A = "11111111-1111-1111-1111-111111111111"
SUB_B = "22222222-2222-2222-2222-222222222222"
TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CLIENT = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
TOKENS = {
    "reader": "ontology-reader-token",
    "operator": "ontology-operator-token",
    "approver": "ontology-approver-token",
    "admin": "ontology-admin-token",
    "maintainer": "ontology-maintainer-token",
}


class _GenerationReader:
    def __init__(self) -> None:
        self.selection = SimpleNamespace(
            active_generation="/safe/generations/generation-2",
            active_generation_uri="abfss://safe/generations/generation-2",
            prior_generation="/safe/generations/generation-1",
            pointer_etag="etag-2",
            source_generation="source-2",
            generation_id="generation-2",
        )

    def resolve(self) -> Any:
        return self.selection

    def read_metadata(self, name: str, *, selection: Any = None) -> dict[str, Any]:
        assert selection is self.selection
        return {
            "manifest.json": {
                "generation_id": "generation-2",
                "source_generation": "source-2",
                "fence": 7,
                "complete": True,
            },
            "validation.json": {
                "passed": True,
                "errors": [],
                "model_derived_relationships": 0,
            },
            "compatibility.json": {"all_consumers_compatible": True},
            "audit-intent.json": {"outcome": "promotion_authorized"},
            "audit-result.json": {"outcome": "promoted", "pointer_etag": "etag-2"},
        }.get(name, {})


@pytest.fixture
def api_fixture(tmp_path: Path) -> dict[str, Any]:
    run_store = OntologyRunStore(tmp_path / "ontology-runs.json")
    onboarding = SubscriptionOnboardingService(
        tmp_path / "aiops",
        ontology_run_store=run_store,
        clock=lambda: NOW,
    )
    for connection_id, subscription_id in (("conn-a", SUB_A), ("conn-b", SUB_B)):
        onboarding.add(
            connection_id=connection_id,
            name=connection_id,
            tenant_id=TENANT,
            subscription_id=subscription_id,
            client_id=CLIENT,
            secret_ref="kv://test/credential",
            metadata={"environment": "validation"},
        )

    run_a, _ = run_store.get_or_create_run(
        connection_id="conn-a",
        source_generation_id="source-a",
        trigger="scheduled",
        requested_by="scheduler-principal",
        now=NOW,
        metadata={"trace_payload": "must-not-cross-api"},
    )
    run_b, _ = run_store.get_or_create_run(
        connection_id="conn-b",
        source_generation_id="source-b",
        trigger="scheduled",
        requested_by="other-principal",
        now=NOW,
    )
    proposal_a, _ = run_store.save_proposal(
        proposal={
            "subject_id": "vm-a",
            "subject_type": "VirtualMachine",
            "predicate": "member_of",
            "object_id": "app-a",
            "object_type": "Application",
            "rationale": "Corroborated relationship",
            "evidence_refs": ["opaque-evidence-1"],
            "raw_evidence": "must-not-cross-api",
        },
        scope=f"{TENANT}/{SUB_A}",
        source_generation_id="source-a",
        schema_version="proposal-v1",
        policy_version="policy-v1",
        now=NOW,
    )
    proposal_b, _ = run_store.save_proposal(
        proposal={
            "subject_id": "vm-b",
            "subject_type": "VirtualMachine",
            "predicate": "member_of",
            "object_id": "app-b",
            "object_type": "Application",
        },
        scope=f"{TENANT}/{SUB_B}",
        source_generation_id="source-b",
        schema_version="proposal-v1",
        policy_version="policy-v1",
        now=NOW,
    )
    collision_proposal, _ = run_store.save_proposal(
        proposal={
            "subject_id": "vm-collision",
            "subject_type": "VirtualMachine",
            "predicate": "member_of",
            "object_id": "app-collision",
            "object_type": "Application",
        },
        scope=f"{TENANT}/{SUB_A}0",
        source_generation_id="source-collision",
        schema_version="proposal-v1",
        policy_version="policy-v1",
        now=NOW,
    )
    rollback_calls: list[dict[str, Any]] = []

    def rollback_action(**kwargs: Any) -> dict[str, Any]:
        rollback_calls.append(kwargs)
        return {
            "active_generation": kwargs["generation_id"],
            "prior_generation": "generation-2",
            "pointer_etag": "etag-3",
            "status": "rolled_back",
        }

    provider = OntologyDiscoveryApi(
        onboarding=onboarding,
        run_store=run_store,
        generation_resolver_factory=lambda connection_id: (
            _GenerationReader() if connection_id == "conn-a" else None
        ),
        rollback_action=rollback_action,
        clock=lambda: NOW,
    )
    scoped_a = Scope.from_mapping({"subscription": [SUB_A]})
    context = ApiContext(
        onboarding=onboarding,
        authenticator=StaticTokenAuthenticator(
            {
                TOKENS["reader"]: Principal(
                    "reader@example.com", grants=(Grant("reader", scoped_a),)
                ),
                TOKENS["operator"]: Principal(
                    "operator@example.com", grants=(Grant("operator", scoped_a),)
                ),
                TOKENS["approver"]: Principal(
                    "steward@example.com",
                    grants=(Grant("approver", scoped_a),),
                    org_roles=("ontology_steward",),
                ),
                TOKENS["admin"]: Principal(
                    "admin@example.com",
                    grants=(Grant("admin"),),
                    org_roles=("ontology_steward",),
                ),
                TOKENS["maintainer"]: Principal(
                    "maintainer@example.com",
                    grants=(Grant("ontology_maintainer", scoped_a),),
                ),
            }
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        ontology_discovery_provider=lambda: provider,
    )
    return {
        "client": TestClient(create_app(context), raise_server_exceptions=False),
        "context": context,
        "provider": provider,
        "run_store": run_store,
        "run_a": run_a,
        "run_b": run_b,
        "proposal_a": proposal_a,
        "proposal_b": proposal_b,
        "collision_proposal": collision_proposal,
        "rollback_calls": rollback_calls,
        "tmp_path": tmp_path,
    }


def _headers(role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[role]}"}


def _scope(connection_id: str = "conn-a", subscription: str = SUB_A) -> dict[str, str]:
    return {
        "connection_id": connection_id,
        "subscription": subscription,
    }


def test_status_and_history_are_bounded_scoped_and_server_projected(
    api_fixture: dict[str, Any],
) -> None:
    client = api_fixture["client"]
    response = client.get(
        "/api/v1/ontology-discovery/status",
        params=_scope(),
        headers=_headers("reader"),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == {"subscription": [SUB_A]}
    assert body["data"]["scheduler"]["owner"] == "external_job"
    assert body["data"]["scheduler"]["api_owned"] is False
    assert body["data"]["current_run"]["run_id"] == api_fixture["run_a"]["run_id"]
    assert body["data"]["current_run"]["can_cancel"] is True
    assert body["data"]["current_run"]["disabled_reasons"]["cancel"] == ""
    assert "requested_by" not in body["data"]["current_run"]
    assert "metadata" not in body["data"]["current_run"]
    assert body["data"]["generation"]["active_generation"] == "generation-2"
    assert body["data"]["generation"]["can_rollback"] is True

    history = client.get(
        "/api/v1/ontology-discovery/runs",
        params={**_scope(), "limit": 1},
        headers=_headers("reader"),
    )
    assert history.status_code == 200
    history_body = history.json()
    assert [row["run_id"] for row in history_body["data"]] == [
        api_fixture["run_a"]["run_id"]
    ]
    assert history_body["pagination"]["total"] == 1


def test_out_of_scope_ids_are_not_found_without_disclosure(
    api_fixture: dict[str, Any],
) -> None:
    client = api_fixture["client"]
    run_response = client.get(
        f"/api/v1/ontology-discovery/runs/{api_fixture['run_b']['run_id']}",
        params=_scope(),
        headers=_headers("reader"),
    )
    proposal_response = client.get(
        f"/api/v1/ontology-discovery/proposals/{api_fixture['proposal_b']['proposal_id']}",
        params=_scope(),
        headers=_headers("reader"),
    )
    collision_response = client.get(
        f"/api/v1/ontology-discovery/proposals/{api_fixture['collision_proposal']['proposal_id']}",
        params=_scope(),
        headers=_headers("reader"),
    )
    connection_response = client.get(
        "/api/v1/ontology-discovery/status",
        params=_scope("conn-b", SUB_A),
        headers=_headers("reader"),
    )

    assert run_response.status_code == 404
    assert proposal_response.status_code == 404
    assert collision_response.status_code == 404
    assert connection_response.status_code == 404
    assert "conn-b" not in connection_response.text


def test_proposal_review_requires_approve_and_enforces_revision(
    api_fixture: dict[str, Any],
) -> None:
    client = api_fixture["client"]
    proposal_id = api_fixture["proposal_a"]["proposal_id"]
    payload = {
        "action": "accept",
        "expected_revision": 0,
        "reason": "Evidence reproduced.",
    }

    assert client.post(
        f"/api/v1/ontology-discovery/proposals/{proposal_id}/review",
        params=_scope(),
        headers=_headers("operator"),
        json=payload,
    ).status_code == 403

    accepted = client.post(
        f"/api/v1/ontology-discovery/proposals/{proposal_id}/review",
        params=_scope(),
        headers=_headers("approver"),
        json=payload,
    )
    assert accepted.status_code == 200
    decision = accepted.json()["data"]
    assert decision["status"] == "accepted"
    assert decision["revision"] == 1
    assert all("actor" not in event for event in decision["events"])

    stale = client.post(
        f"/api/v1/ontology-discovery/proposals/{proposal_id}/review",
        params=_scope(),
        headers=_headers("approver"),
        json={**payload, "action": "reject"},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["details"]["current_revision"] == "1"


def test_run_actions_require_operate_and_use_server_eligibility(
    api_fixture: dict[str, Any],
) -> None:
    client = api_fixture["client"]
    run_id = api_fixture["run_a"]["run_id"]

    denied = client.post(
        f"/api/v1/ontology-discovery/runs/{run_id}/cancel",
        params=_scope(),
        headers=_headers("approver"),
        json={"expected_revision": 0, "reason": "operator requested"},
    )
    assert denied.status_code == 403

    cancelled = client.post(
        f"/api/v1/ontology-discovery/runs/{run_id}/cancel",
        params=_scope(),
        headers=_headers("operator"),
        json={"expected_revision": 0, "reason": "operator requested"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["data"]["status"] == "cancelled"
    assert cancelled.json()["data"]["can_retry"] is True

    stale = client.post(
        f"/api/v1/ontology-discovery/runs/{run_id}/retry",
        params=_scope(),
        headers=_headers("operator"),
        json={
            "expected_revision": 0,
            "reason": "retry from durable checkpoint",
            "idempotency_key": "retry-1",
        },
    )
    assert stale.status_code == 409

    retried = client.post(
        f"/api/v1/ontology-discovery/runs/{run_id}/retry",
        params=_scope(),
        headers=_headers("operator"),
        json={
            "expected_revision": 1,
            "reason": "retry from durable checkpoint",
            "idempotency_key": "retry-1",
        },
    )
    assert retried.status_code == 200
    assert retried.json()["data"]["status"] == "retrying"
    assert retried.json()["data"]["can_retry"] is False


def test_generation_rollback_requires_operate_and_delegates_etag(
    api_fixture: dict[str, Any],
) -> None:
    client = api_fixture["client"]
    payload = {
        "expected_etag": "etag-2",
        "reason": "Restore known-compatible generation",
        "idempotency_key": "rollback-generation-1",
    }
    denied = client.post(
        "/api/v1/ontology-discovery/generations/generation-1/rollback",
        params=_scope(),
        headers=_headers("approver"),
        json=payload,
    )
    assert denied.status_code == 403

    stale = client.post(
        "/api/v1/ontology-discovery/generations/generation-1/rollback",
        params=_scope(),
        headers=_headers("operator"),
        json={**payload, "expected_etag": "stale-etag"},
    )
    assert stale.status_code == 409

    response = client.post(
        "/api/v1/ontology-discovery/generations/generation-1/rollback",
        params=_scope(),
        headers=_headers("operator"),
        json=payload,
    )
    assert response.status_code == 200
    assert response.json()["data"]["active_generation"] == "generation-1"
    assert api_fixture["rollback_calls"] == [
        {
            "connection_id": "conn-a",
            "generation_id": "generation-1",
            "expected_etag": "etag-2",
            "actor": "operator@example.com",
            "reason": "Restore known-compatible generation",
            "idempotency_key": "rollback-generation-1",
        }
    ]


def test_mutation_payloads_reject_unknown_fields(api_fixture: dict[str, Any]) -> None:
    response = api_fixture["client"].post(
        f"/api/v1/ontology-discovery/runs/{api_fixture['run_a']['run_id']}/cancel",
        params=_scope(),
        headers=_headers("operator"),
        json={"expected_revision": 0, "reason": "stop", "can_cancel": True},
    )
    assert response.status_code == 400


def test_governance_export_resolves_one_request_scoped_snapshot(
    api_fixture: dict[str, Any],
) -> None:
    calls: list[Scope] = []

    def generation_provider(scope: Scope) -> GovernanceSnapshot:
        calls.append(scope)
        return GovernanceSnapshot(
            [],
            observed_at="2026-09-07T01:00:00+00:00",
            connections=[],
        )

    api_fixture["context"].governance_generation_provider = generation_provider
    response = api_fixture["client"].get(
        "/api/v1/governance/exports/identity",
        params={
            "subscription": SUB_A,
            "subscription_connection": "conn-a",
        },
        headers=_headers("reader"),
    )

    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0].to_dict() == {
        "subscription": [SUB_A],
        "subscription_connection": ["conn-a"],
    }
    assert response.json()["data"]["kind"] == "identity"


def test_default_runtime_registers_read_action_facade_without_publisher_authority(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    home = tmp_path / "runtime"
    monkeypatch.setenv("AIOPS_HOME", str(home))
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv(
        "AIOPS_API_TOKENS",
        json.dumps(
            {
                TOKENS["admin"]: {
                    "subject": "admin@example.com",
                    "grants": [{"role": "admin", "scope": {}}],
                }
            }
        ),
    )
    context = build_context()

    assert context.ontology_discovery_provider is not None
    provider = context.ontology_discovery_provider()
    assert isinstance(provider, OntologyDiscoveryApi)
    assert provider._rollback_action is None
    assert not hasattr(provider, "publisher_identity")
    assert not hasattr(provider, "stage_generation")
    assert not hasattr(provider, "conditional_promote")

    app = create_app(context)
    assert not hasattr(app.state, "ontology_scheduler_thread")
    assert not hasattr(app.state, "ontology_publisher")


def test_default_runtime_degrades_missing_sections_without_hiding_durable_runs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    home = tmp_path / "runtime"
    monkeypatch.setenv("AIOPS_HOME", str(home))
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv(
        "AIOPS_API_TOKENS",
        json.dumps(
            {
                TOKENS["admin"]: {
                    "subject": "admin@example.com",
                    "grants": [{"role": "admin", "scope": {}}],
                }
            }
        ),
    )
    context = build_context()
    context.onboarding.add(
        connection_id="conn-a",
        name="Connection A",
        tenant_id=TENANT,
        subscription_id=SUB_A,
        client_id=CLIENT,
        secret_ref="kv://test/credential",
    )
    created = context.ontology_discovery_provider().run_now(
        "conn-a",
        actor="admin@example.com",
        idempotency_key="manual-command-degraded-sections",
        reason="exercise durable command intake",
    )
    client = TestClient(create_app(context), raise_server_exceptions=False)

    response = client.get(
        "/api/v1/ontology-discovery/status",
        params={"connection_id": "conn-a"},
        headers=_headers("admin"),
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert created["type"] == "manual_run"
    assert created["status"] == "pending"
    assert data["current_run"] is None
    assert data["generation"]["status"] == "unavailable"
    assert data["generation"]["rollback_disabled_reason"]
    assert data["evaluation"]["status"] == "missing"
    assert data["evaluation"]["release_eligible"] is False


def test_production_api_requires_exact_distinct_onelake_capability_roots() -> None:
    roots = {
        "AIOPS_RUNTIME_MODE": "production",
        "AIOPS_CONNECTION_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/connections"
        ),
        "AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/"
            "validation-lake/Files/connections"
        ),
        "AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/"
            "validation-lake/Files/fixture-control"
        ),
        "AIOPS_ONTOLOGY_STATE_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state"
        ),
        "AIOPS_ONTOLOGY_PUBLICATION_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/publication"
        ),
        "AIOPS_ONTOLOGY_COMMAND_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/commands"
        ),
    }

    assert _ontology_api_roots(roots) == {
        "connection": roots["AIOPS_CONNECTION_HOME"],
        "validation_connection": roots[
            "AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME"
        ],
        "validation_fixture": roots[
            "AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME"
        ],
        "state": roots["AIOPS_ONTOLOGY_STATE_HOME"],
        "publication": roots["AIOPS_ONTOLOGY_PUBLICATION_HOME"],
        "command": roots["AIOPS_ONTOLOGY_COMMAND_HOME"],
    }
    for missing in tuple(roots)[1:]:
        invalid = dict(roots)
        invalid.pop(missing)
        with pytest.raises(ValueError, match=missing):
            _ontology_api_roots(invalid)
    aliased = dict(roots)
    aliased["AIOPS_ONTOLOGY_COMMAND_HOME"] = roots["AIOPS_ONTOLOGY_STATE_HOME"]
    with pytest.raises(ValueError, match="pairwise distinct"):
        _ontology_api_roots(aliased)
    nested = dict(roots)
    nested["AIOPS_ONTOLOGY_COMMAND_HOME"] = (
        roots["AIOPS_ONTOLOGY_STATE_HOME"] + "/commands"
    )
    with pytest.raises(ValueError, match="pairwise distinct"):
        _ontology_api_roots(nested)
    encoded = dict(roots)
    encoded["AIOPS_ONTOLOGY_COMMAND_HOME"] = (
        roots["AIOPS_ONTOLOGY_STATE_HOME"].replace("/state", "/st%61te/commands")
    )
    with pytest.raises(ValueError, match="pairwise distinct"):
        _ontology_api_roots(encoded)


def test_validation_api_rejects_equal_literal_encoded_root_variants(tmp_path: Path) -> None:
    roots = {
        "AIOPS_RUNTIME_MODE": "validation",
        "AIOPS_HOME": str(tmp_path),
        "AIOPS_ONTOLOGY_STATE_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state/%2e%2e/../x"
        ),
        "AIOPS_ONTOLOGY_COMMAND_HOME": (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state/x"
        ),
    }

    with pytest.raises(ValueError, match="pairwise distinct"):
        _ontology_api_roots(roots)


def test_default_runtime_enqueues_manual_and_rollback_commands_without_authority(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    home = tmp_path / "runtime"
    monkeypatch.setenv("AIOPS_HOME", str(home))
    monkeypatch.setenv("AIOPS_RUNTIME_MODE", "demo")
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv(
        "AIOPS_API_TOKENS",
        json.dumps(
            {
                TOKENS["admin"]: {
                    "subject": "admin@example.com",
                    "grants": [{"role": "admin", "scope": {}}],
                }
            }
        ),
    )
    context = build_context()
    context.onboarding.add(
        connection_id="conn-a",
        name="Connection A",
        tenant_id=TENANT,
        subscription_id=SUB_A,
        client_id=CLIENT,
        secret_ref="kv://test/credential",
    )
    provider = context.ontology_discovery_provider()
    assert provider.command_intake is not None
    assert not hasattr(provider, "publisher_identity")
    assert not hasattr(provider, "stage_generation")
    assert not hasattr(provider, "conditional_promote")
    assert not hasattr(provider, "allocate_fence")

    manual = provider.run_now(
        "conn-a",
        actor="admin@example.com",
        idempotency_key="manual-command-1",
        reason="operator requested",
    )
    duplicate = provider.run_now(
        "conn-a",
        actor="admin@example.com",
        idempotency_key="manual-command-1",
        reason="operator requested",
    )
    assert manual == duplicate
    assert manual["type"] == "manual_run"
    assert manual["status"] == "pending"

    provider._generation_resolver_factory = lambda _connection_id: _GenerationReader()
    rollback = provider.rollback(
        "conn-a",
        "generation-1",
        expected_etag="etag-2",
        actor="admin@example.com",
        reason="restore prior generation",
        idempotency_key="rollback-command-1",
    )
    assert rollback is not None
    assert rollback["type"] == "rollback"
    assert rollback["status"] == "pending"

    rebuilt = build_context().ontology_discovery_provider()
    assert rebuilt.command(manual["command_id"]) == manual
    assert rebuilt.command(rollback["command_id"]) == rollback


def test_maintenance_command_requires_distinct_authority_and_coordinator_cas(
    api_fixture: dict[str, Any],
) -> None:
    provider = api_fixture["provider"]
    command_root = api_fixture["tmp_path"] / "maintenance-commands"
    provider.command_intake = CommandIntakeService(str(command_root))
    client = api_fixture["client"]
    payload = {
        "expected_revision": 0,
        "reason": "force one full validation reconciliation",
        "idempotency_key": "maintenance-command-1",
        "cadence_seconds": 3600,
    }
    path = (
        "/api/v1/ontology-discovery/connections/conn-a/"
        "maintenance/full-reconciliation-due"
    )

    assert client.post(
        path,
        params={"subscription": SUB_A},
        headers=_headers("operator"),
        json=payload,
    ).status_code == 403
    response = client.post(
        path,
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
        json=payload,
    )
    assert response.status_code == 200, response.text
    command = response.json()["data"]
    assert command["type"] == "mark_full_reconciliation_due"
    assert command["status"] == "pending"
    duplicate = client.post(
        path,
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
        json=payload,
    )
    assert duplicate.json()["data"] == command
    assert api_fixture["run_store"].get_reconciliation_control("conn-a") is None

    consumer = CoordinatorCommandConsumer(str(command_root))
    adapter = CoordinatorIntakeAdapter(
        registry=api_fixture["context"].onboarding.registry,
        commands=consumer,
        run_store=api_fixture["run_store"],
        source_generation=lambda _connection: "source-next",
        environment="validation",
        now=lambda: NOW,
    )
    assert adapter.process_one() == {
        "accepted": 1,
        "denied": 0,
        "contended": 0,
    }
    control = api_fixture["run_store"].get_reconciliation_control("conn-a")
    assert control is not None
    assert control["force_full"] is True
    assert control["revision"] == 1


@pytest.mark.parametrize(
    "head_connection_id", ["ontology-fixture-active-head-change", "demo"]
)
def test_validation_maintenance_is_limited_to_active_validation_fixture(
    api_fixture: dict[str, Any],
    head_connection_id: str,
) -> None:
    provider = api_fixture["provider"]
    command_root = api_fixture["tmp_path"] / "validation-maintenance-commands"
    provider.command_intake = CommandIntakeService(str(command_root))
    expiry = "2026-09-07T03:00:00+00:00"
    drill_hash = "a" * 64
    owner_hash = "b" * 64
    validation_rows = {
        (
            head_connection_id
            if role == "head-change"
            else f"ontology-fixture-active-{role}"
        ): SubscriptionConnection(
            connection_id=(
                head_connection_id
                if role == "head-change"
                else f"ontology-fixture-active-{role}"
            ),
            name=f"Fixture {role}",
            tenant_id=TENANT,
            subscription_id=SUB_A,
            metadata={
                "environment": "validation",
                "fixture_role": role,
                "fixture_drill_hash": drill_hash,
                "fixture_owner_hash": owner_hash,
                "fixture_fence": 3,
            },
        )
        for role in ("head-change", "retry-rotation", "later-restart")
    }
    provider._validation_connection_reader = validation_rows.__getitem__
    provider._validation_connection_lister = lambda: list(validation_rows.values())
    connection_ids = [
        head_connection_id,
        "ontology-fixture-active-retry-rotation",
        "ontology-fixture-active-later-restart",
    ]
    fixture_control: dict[str, Any] = {
        "last_fence": 3,
        "drills": [
            {
                "drill_hash": drill_hash,
                "owner_hash": owner_hash,
                "fence": 3,
                "status": "prepared",
                "expires_at": expiry,
                "connection_ids": connection_ids,
                "connection_set_hash": hashlib.sha256(
                    json.dumps(
                        connection_ids,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
            }
        ],
    }
    provider._validation_fixture_control_reader = lambda: fixture_control
    client = api_fixture["client"]

    denied = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("operator"),
    )
    assert denied.status_code == 403

    target_response = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
    )
    assert target_response.status_code == 200, target_response.text
    target = target_response.json()["data"]
    assert target["connection_id"] == head_connection_id
    assert target["expected_revision"] == 0
    for status in ("cleaning", "preparing"):
        fixture_control["drills"].append({"status": status})
        blocked = client.get(
            "/api/v1/ontology-discovery/validation/maintenance-target",
            params={"subscription": SUB_A},
            headers=_headers("maintainer"),
        )
        assert blocked.status_code == 409
        fixture_control["drills"].pop()
    fixture_control["last_fence"] = "3"
    malformed = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
    )
    assert malformed.status_code == 409
    fixture_control["last_fence"] = 3
    fixture_control["prepare_intent"] = {}
    unknown_field = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
    )
    assert unknown_field.status_code == 409
    del fixture_control["prepare_intent"]
    drills = fixture_control["drills"]
    fixture_control["drills"] = None
    malformed_drills = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
    )
    assert malformed_drills.status_code == 409
    fixture_control["drills"] = drills
    fixture_control["drills"][0]["status"] = "cleaned"
    stale = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
    )
    assert stale.status_code == 409
    fixture_control["drills"][0]["status"] = "prepared"

    fixture_control["drills"][0]["fence"] = 4
    mismatched = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
    )
    assert mismatched.status_code == 409
    fixture_control["drills"][0]["fence"] = 3

    response = client.post(
        "/api/v1/ontology-discovery/validation/connections/"
        f"{head_connection_id}/maintenance/"
        "full-reconciliation-due",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
        json={
            "expected_revision": target["expected_revision"],
            "reason": "force one full validation reconciliation",
            "idempotency_key": "validation-maintenance-command-1",
            "cadence_seconds": 3600,
        },
    )
    assert response.status_code == 200, response.text
    command = response.json()["data"]
    assert command["connection_id"] == target["connection_id"]
    assert command["type"] == "mark_full_reconciliation_due"

    provider._validation_connection_lister = list
    unavailable = client.get(
        "/api/v1/ontology-discovery/validation/maintenance-target",
        params={"subscription": SUB_A},
        headers=_headers("maintainer"),
    )
    assert unavailable.status_code == 409


def test_maintenance_command_accepts_non_production_environment_from_registry_metadata(
    tmp_path: Path,
) -> None:
    run_store = OntologyRunStore(tmp_path / "ontology-runs.json")
    onboarding = SubscriptionOnboardingService(
        tmp_path / "aiops",
        ontology_run_store=run_store,
        clock=lambda: NOW,
    )
    onboarding.add(
        connection_id="conn-a",
        name="conn-a",
        tenant_id=TENANT,
        subscription_id=SUB_A,
        client_id=CLIENT,
        secret_ref="kv://test/credential",
        metadata={"environment": "development"},
    )
    provider = OntologyDiscoveryApi(
        onboarding=onboarding,
        run_store=run_store,
        command_intake=CommandIntakeService(str(tmp_path / "maintenance-commands")),
        connection_reader=onboarding.registry.get,
        clock=lambda: NOW,
    )

    command = provider.request_full_reconciliation(
        "conn-a",
        expected_revision=0,
        actor="maintainer@example.com",
        reason="verify metadata environment path",
        idempotency_key="maintenance-command-metadata-env",
        cadence_seconds=3600,
    )

    assert command["type"] == "mark_full_reconciliation_due"
    assert command["status"] == "pending"
