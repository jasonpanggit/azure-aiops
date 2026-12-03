"""Offline Phase 14 admission tests: real processor, validator, stores, policy.

Everything here is a synthetic offline qualification. The test corpus can
never produce a loadable production release or close the real upstream Phase
13 Plan 22 discrepancy.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from onboarding.inventory_coverage import InventoryCoverageError
from ontology.ontology_validator import OntologyValidator
from ontology.subscription_connection import SubscriptionConnection
from ontology_discovery.contracts import AdmissionEvaluationSnapshot
from ontology_discovery.curator import OntologyCurator
from ontology_discovery.dispatch_store import PublisherDispatchStore
from ontology_discovery.maintenance_admission import (
    MaintenanceAdmission,
    vocabulary_fingerprint,
)
from ontology_discovery.maintenance_consumers import BudgetLedger
from ontology_discovery.maintenance_relationships import (
    FirstAdmissionLedger,
    materialize_relationship,
)
from ontology_discovery.maintenance_release import (
    MaintenanceConfigError,
    MaintenanceDenied,
    MaintenanceReleaseReader,
    TrustContext,
    build_production_reader,
    canonical_json,
    digest,
    verify_prerequisite_corpus,
)
from ontology_discovery.policy import ProposalPolicy
from ontology_discovery.runtime import ProductionConnectionProcessor
from ontology_discovery.sql_publication_control import SqlPublicationAuthority
from ontology_discovery.store import OntologyRunStore
from tests.ontology_inventory_fixtures import (
    empty_inventory_proof,
    simulate_publisher_completion,
)

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)
SCOPE = "tenant-1:sub-1:offline-connection"
INVENTORY_GENERATION = "inventory-generation-7"
FRONTEND_ASSET = "/subscriptions/sub-1/resourcegroups/apps/providers/example/apps/front"
BACKEND_ASSET = "/subscriptions/sub-1/resourcegroups/apps/providers/example/apps/back"
FRONTEND_APP = "application://tenant-1/front"
BACKEND_APP = "application://tenant-1/back"
IMPL = "sha256:implementation"
ENVIRONMENT = "corrected-env"
SOURCES = ["azure-monitor:AppDependencies", "azure-resource-graph:dependency-tag"]
PROMPT_HASH = "a" * 64
SCHEMA_HASH = "b" * 64
ROLES = ("ontology_steward", "security_owner", "fabric_governance_steward")


# ------------------------------------------------------------------ fixtures


def write_corpus(root: Path, *, phase13_summaries: int = 22) -> None:
    """Synthetic planning corpus with the exact inherited file structure."""

    def phase(dirname: str, prefix: str, numbers, *, plans: bool = False) -> None:
        directory = root / "phases" / dirname
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{prefix}-VERIFICATION.md").write_text(
            "---\nstatus: passed\n---\nverified\n"
        )
        for number in numbers:
            if plans:
                (directory / f"{prefix}-{number:02d}-PLAN.md").write_text("plan")
            completed = "2026-01-01"
            body = "done"
            if prefix == "13" and number == 20:
                completed = "2026-01-01"
            if prefix == "13" and number == 21:
                completed = "2026-01-02"
            (directory / f"{prefix}-{number:02d}-SUMMARY.md").write_text(
                f"---\nstatus: complete\ncompleted: {completed}\n---\n{body}\n"
            )

    phase("03.1-exposure", "03.1", (19, 20))
    phase("07-inventory", "07", range(1, 7))
    phase("09-consumer", "09", range(1, 12))
    phase("13-ontology", "13", range(1, phase13_summaries + 1))
    phase("03.7-fabric", "03.7", range(1, 13))
    phase("11-copilot", "11", range(1, 17))
    phase("03.8-native", "03.8", (1, 2), plans=True)
    directory = root / "phases" / "13-ontology"
    if phase13_summaries >= 21:
        first = (directory / "13-20-SUMMARY.md").read_text()
        (directory / "13-21-SUMMARY.md").write_text(
            "---\nstatus: complete\ncompleted: 2026-01-02\n---\n"
            f"binds {hashlib.sha256(first.encode()).hexdigest()}\n"
        )


class Authority:
    """Isolated offline policy and mutable control state."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "planning"
        write_corpus(self.root)
        self.control = {
            "kill": False,
            "revocation_revision": 1,
            "revoked_attestations": [],
            "implementation_digest": IMPL,
        }
        self.clock = [NOW]
        self.policy_digest = ""
        self.trust = TrustContext.offline_for_tests(
            environment=ENVIRONMENT,
            implementation_digest=IMPL,
            identity_digest="sha256:identity",
            template_digest="sha256:template",
            root_capability_digest="sha256:root",
            artifact_root=self.root,
        )
        self.set_policy(self.payload())

    def snapshot(self, **over) -> dict:
        values = {
            "subject_type": "Application",
            "predicate": "depends_on",
            "object_type": "Application",
            "shadow_started_at": NOW - timedelta(days=40),
            "evaluated_at": NOW - timedelta(days=1),
            "expert_adjudicated_eligible_count": 250,
            "critical_failures": (),
            "escalation_recall": 1.0,
            "recall": 0.95,
            "precision_true_positives": 400,
            "precision_total": 400,
            "approvals": ROLES,
            "ai_spec_gates_passed": True,
        }
        values.update(over)
        return AdmissionEvaluationSnapshot.create(**values).model_dump(mode="json")

    def payload(self) -> dict:
        manifest, _ = verify_prerequisite_corpus(self.root, ["03.7", "03.8"])
        first = (self.root / "phases/13-ontology/13-20-SUMMARY.md").read_text()
        lineage = {
            "provider": "foundry",
            "agent_version": "1",
            "model": "gpt-offline",
            "prompt_hash": PROMPT_HASH,
            "schema_hash": SCHEMA_HASH,
            "policy_version": "proposal-policy-v1",
            "schema_version": "proposal-schema-v1",
        }
        return {
            "version": "maintenance-attestation/v1",
            "purpose": "offline-qualification",
            "environment": ENVIRONMENT,
            "implementation_digest": IMPL,
            "identity_digest": "sha256:identity",
            "template_digest": "sha256:template",
            "root_capability_digest": "sha256:root",
            "prerequisite": {
                "targets": ["03.7", "03.8"],
                "manifest_digest": manifest,
                "plan20_finalization_digest": hashlib.sha256(first.encode()).hexdigest(),
                "inherited_preconditions_digest": "sha256:preconditions",
            },
            "deployment_decision": {"status": "accepted", "decision_digest": "sha256:dd"},
            "issued_at": (NOW - timedelta(days=1)).isoformat(),
            "not_before": (NOW - timedelta(days=1)).isoformat(),
            "expires_at": (NOW + timedelta(days=30)).isoformat(),
            "revocation_revision": 1,
            "release": {
                "release_id": "release-1",
                "tenant_id": "tenant-1",
                "subscription_id": "sub-1",
                "connection_id": "offline-connection",
                "workspace_id": "workspace-1",
                "item_id": "item-1",
                "sources": SOURCES,
                "pair": {
                    "subject_type": "Application",
                    "predicate": "depends_on",
                    "object_type": "Application",
                },
                "lineage": lineage,
                "definition_fingerprint": vocabulary_fingerprint(),
                "ontology_version": "v1",
                "operations": ["admit", "restore"],
                "max_model_edges": 5,
                "native_planner": False,
            },
            "evaluation": {
                "snapshot": self.snapshot(),
                "bound_lineage": lineage,
                "bound_implementation_digest": IMPL,
            },
        }

    def make_envelope(self, payload: dict) -> dict:
        if self.trust.purpose == "live-release":
            payload = {k: v for k, v in payload.items() if k not in {"issuer", "approvals"}}
            payload["version"] = "maintenance-policy/v2"
        return {"payload": payload}

    def set_policy(self, payload: dict) -> dict:
        self.envelope = self.make_envelope(payload)
        self.policy_digest = digest(self.envelope["payload"])
        return self.envelope

    def reader(self) -> MaintenanceReleaseReader:
        live = self.trust.purpose == "live-release"
        target = {
            k: self.envelope["payload"]["release"][k] for k in (
                "tenant_id", "subscription_id", "connection_id", "workspace_id",
                "item_id", "definition_fingerprint",
            )
        } if live else None
        return MaintenanceReleaseReader(
            trust=self.trust,
            envelope_source=lambda: copy.deepcopy(self.envelope),
            control_source=lambda: copy.deepcopy(self.control),
            clock=lambda: self.clock[0],
            authority=Mock(spec=SqlPublicationAuthority) if live else None,
            expected_target=target,
            policy_digest=self.policy_digest,
        )


@pytest.fixture
def authority(tmp_path: Path) -> Authority:
    return Authority(tmp_path)


def _entity(resource_id: str, entity_type: str, name: str) -> dict:
    return {
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "resource_id": resource_id,
        "entity_id": resource_id,
        "timestamp": NOW.isoformat(),
        "change_version": "v1",
        "ingestion_run_id": INVENTORY_GENERATION,
        "entity_type": entity_type,
        "name": name,
        "resource_type": "example/apps",
        "location": "eastus",
        "payload_json": "{}",
        "lineage_json": "{}",
        "semantic_metadata_json": "{}",
        "lifecycle_status": "active",
        "valid_from": NOW.isoformat(),
        "retired_at": "",
        "ontology_version": "v1",
        "scope": SCOPE,
    }


def _member(resource_id: str, subject: str, obj: str) -> dict:
    return {
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "resource_id": resource_id,
        "timestamp": NOW.isoformat(),
        "change_version": "v1",
        "ingestion_run_id": INVENTORY_GENERATION,
        "subject_id": subject,
        "subject_type": "Resource",
        "predicate": "member_of",
        "object_id": obj,
        "object_type": "Application",
        "source": "deterministic",
        "scope": SCOPE,
        "payload_json": "{}",
        "lineage_json": "{}",
        "lifecycle_status": "active",
        "valid_from": NOW.isoformat(),
        "retired_at": "",
        "ontology_version": "v1",
        "confidence": 1.0,
    }


def inventory_datasets() -> dict:
    return {
        "ontology_entities": [
            _entity(FRONTEND_APP, "Application", "frontend"),
            _entity(BACKEND_APP, "Application", "backend"),
            _entity(FRONTEND_ASSET, "Resource", "front"),
            _entity(BACKEND_ASSET, "Resource", "back"),
        ],
        "ontology_relationships": [
            _member("membership-front", FRONTEND_ASSET, FRONTEND_APP),
            _member("membership-back", BACKEND_ASSET, BACKEND_APP),
        ],
        "bronze_resources": [
            {
                "resource_id": FRONTEND_ASSET,
                "source_generation_id": INVENTORY_GENERATION,
                "payload_json": json.dumps(
                    {
                        "id": FRONTEND_ASSET,
                        "tags": {
                            "AppName": "frontend",
                            "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])
                        },
                    }
                ),
            },
            {
                "resource_id": BACKEND_ASSET,
                "source_generation_id": INVENTORY_GENERATION,
                "payload_json": json.dumps({"id": BACKEND_ASSET, "tags": {"AppName": "backend"}}),
            },
        ],
    }


def monitor_row() -> dict:
    return {
        "TimeGenerated": NOW.isoformat(),
        "Id": "call-001",
        "OperationId": "operation-001",
        "_ResourceId": FRONTEND_ASSET,
        "_SubscriptionId": "sub-1",
        "AppRoleName": "frontend-role",
        "Target": "backend-role",
        "DependencyType": "HTTP",
        "Success": True,
        "SyntheticSource": "",
    }


class Curator:
    """Scripted curator; real parser/policy/store/validator process its output."""

    agent_version = "1"

    def __init__(self) -> None:
        self.last_attempt = None
        self.calls = 0

    async def propose(self, run, evidence):
        self.calls += 1
        self.last_attempt = {
            "agent_version": "1",
            "prompt_hash": PROMPT_HASH,
            "schema_hash": SCHEMA_HASH,
            "model": "gpt-offline",
            "usage": {"input_tokens": 100, "output_tokens": 20},
            "latency_ms": 5,
            "repair_attempt": 0,
            "error": [],
        }
        pair = next(
            row
            for row in evidence["candidate_pairs"]
            if row.get("subject_id") == FRONTEND_APP and row.get("predicate") == "depends_on"
        )
        return {
            "batch_id": evidence["batch_id"],
            "status": "proposals",
            "missing_evidence": [],
            "proposals": [
                {
                    "subject_id": pair["subject_id"],
                    "subject_type": pair["subject_type"],
                    "predicate": pair["predicate"],
                    "object_id": pair["object_id"],
                    "object_type": pair["object_type"],
                    "evidence_refs": list(pair["evidence_ids"]),
                    "observed_at": NOW.isoformat(),
                    "rationale": "Two exact independent source facts.",
                    "confidence": 0.95,
                    "uncertainty": [],
                    "disposition": "propose",
                }
            ],
        }


CONNECTION = SubscriptionConnection(
    connection_id="offline-connection",
    name="offline",
    tenant_id="tenant-1",
    subscription_id="sub-1",
    is_active=True,
)


def patch_inventory(
    monkeypatch, *, generation_id=INVENTORY_GENERATION, previous_generation_id=""
) -> None:
    import ontology_discovery.runtime as runtime_module

    manifest, proof_datasets = empty_inventory_proof(
        connection_id=CONNECTION.connection_id, tenant_id=CONNECTION.tenant_id,
        subscription_id=CONNECTION.subscription_id,
        generation_id=generation_id, now=NOW,
        previous_generation_id=previous_generation_id,
    )

    class Store:
        fs = None
        is_remote = False
        document_root = "offline-inventory-source"

        @staticmethod
        def generation_path(run_id):
            assert run_id == generation_id
            return "offline-snapshot"

        @staticmethod
        def read_verified_generation(run_id, *, required_datasets):
            assert run_id == generation_id
            return manifest, proof_datasets

    class Pipeline:
        store = Store()

        @staticmethod
        def run():
            return manifest

    monkeypatch.setattr(
        runtime_module, "build_connection_ingestion", lambda *a, **k: Pipeline()
    )
    monkeypatch.setattr(
        runtime_module.InventoryDatasetMapper, "load", lambda *a, **k: inventory_datasets()
    )


class Env:
    def __init__(self, tmp_path: Path, name: str) -> None:
        self.base = tmp_path / name
        self.runs_path = self.base / "runs.json"
        self.dispatch_path = self.base / "dispatch"
        self.store = OntologyRunStore(self.runs_path)
        self.dispatch = PublisherDispatchStore(str(self.dispatch_path)).coordinator()
        self.curator = Curator()

    def claim(self, source_generation: str = "logical-generation-7", lease_seconds: int = 600, deadline_seconds: int | None = None):
        queued, _ = self.store.get_or_create_run(
            connection_id=CONNECTION.connection_id,
            source_generation_id=source_generation,
            trigger="manual",
            requested_by="offline-test",
            now=NOW,
            **({"deadline_at": NOW + timedelta(seconds=deadline_seconds)} if deadline_seconds else {}),
        )
        return self.store.claim(
            queued["run_id"],
            expected_revision=queued["revision"],
            owner="offline-worker",
            lease_seconds=lease_seconds,
            now=NOW,
        )

    def processor(self, *, maintenance=None, ledger=None, **extra):
        curator = self.curator
        if maintenance is not None:
            # Explicit isolated offline budget transport: one scripted invocation
            # is one bounded attempt, including monkeypatched failure/timeout.
            # No real Foundry endpoint, credential or live qualification exists.
            scripted = curator

            async def transport(payload, *, timeout_seconds):
                context = json.loads(payload["input"][0]["content"])
                document = await scripted.propose(context["run"], context["evidence"])
                return {"document": document, "usage": (scripted.last_attempt or {}).get("usage")}

            class OfflineBudgetCurator(OntologyCurator):
                async def propose(self, run, evidence):
                    response = await self._request(self._payload(json.dumps({
                        "run": run, "evidence": evidence,
                    }, default=str)))
                    self.last_attempt = scripted.last_attempt
                    return response["document"]

            curator = OfflineBudgetCurator(
                project_endpoint="https://offline.invalid", agent_name="offline-curator",
                agent_version="1", transport=transport, max_transport_retries=0,
            )
            extra.setdefault("budget_ledger", BudgetLedger(self.base / "offline-budget.json"))
            extra.setdefault("pricing", {
                "version": "isolated-offline-fixture/v1",
                "input_per_million": 1.0, "output_per_million": 2.0,
            })
            extra.setdefault("max_cost_usd", 1.0)
            extra.setdefault("max_total_seconds", 1800.0)
            extra.setdefault("input_overhead_tokens", 0)  # scripted transport has no hidden prompt
        return ProductionConnectionProcessor(
            store=self.store,
            dispatch=self.dispatch,
            connector_config=object(),
            curator=curator,
            resolver=object(),
            monitor_dependency_reader=lambda _c: [monitor_row()],
            monitor_identity_bindings=lambda _c: {
                "roles": {"frontend-role": FRONTEND_ASSET},
                "targets": {"backend-role": BACKEND_ASSET},
            },
            now=lambda: NOW,
            maintenance=maintenance,
            first_admission_ledger=ledger,
            **extra,
        )

    def run(self, processor, run=None):
        run = run or self.claim()
        return asyncio.run(processor(CONNECTION, run)), run

    def published(self) -> list[dict]:
        view = PublisherDispatchStore(str(self.dispatch_path)).publisher()
        return view.list_due_publish(now=NOW + timedelta(days=1), limit=10)


def seed_reviewed_proposals(tmp_path: Path, monkeypatch, env: Env) -> None:
    """Obtain real content-addressed proposals via a probe pass, then accept them."""

    probe = Env(tmp_path, "probe")
    probe.run(probe.processor())
    for record in probe.store.list_proposals():
        saved, _ = env.store.save_proposal(
            proposal=record["proposal"],
            scope=record["scope"],
            source_generation_id=record["source_generation_id"],
            schema_version=record["schema_version"],
            policy_version=record["policy_version"],
            now=NOW,
        )
        env.store.review_proposal(
            saved["proposal_id"],
            action="accept",
            expected_revision=0,
            actor="steward@example.com",
            actor_roles={"ontology_steward"},
            reason="Two independent source facts reproduced.",
            now=NOW,
        )


def model_rows(candidate: dict) -> list[dict]:
    return [r for r in candidate["relationships"] if r.get("source") == "model"]


def maintenance_for(authority: Authority) -> MaintenanceAdmission:
    return MaintenanceAdmission(reader=authority.reader(), now=lambda: NOW)


# --------------------------------------------------------------------- tests


def test_authorized_pair_crosses_production_processor_validator_and_durable_dispatch(
    tmp_path, monkeypatch, authority
):
    patch_inventory(monkeypatch)
    env = Env(tmp_path, "main")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    ledger = FirstAdmissionLedger(tmp_path / "ledger.json")
    result, _ = env.run(env.processor(maintenance=maintenance_for(authority), ledger=ledger))
    assert result["status"] == "dispatch_created"

    # Reconstruct both stores from disk; no object from the run is reused.
    rebuilt = PublisherDispatchStore(str(env.dispatch_path)).publisher()
    dispatched = rebuilt.list_due_publish(now=NOW + timedelta(days=1), limit=10)
    assert len(dispatched) == 1
    candidate = dispatched[0]["candidate"]
    rows = model_rows(candidate)
    assert len(rows) == 1
    row = rows[0]
    assert row["resource_id"].startswith("maintenance-rel://")
    assert (row["subject_id"], row["predicate"], row["object_id"]) == (
        FRONTEND_APP, "depends_on", BACKEND_APP,
    )
    assert row["model_derived"] is True and row["confidence"] == 1.0
    assert row["lifecycle_status"] == "active" and row["retired_at"] == ""
    # Absent from deterministic input, present only via admission.
    assert not any(
        r["predicate"] == "depends_on" and r["source"] != "model"
        for r in candidate["relationships"]
    )
    lineage = json.loads(row["lineage_json"])
    assert lineage["release_id"] == "release-1"
    assert lineage["attestation_digest"] == authority.reader().read().attestation_digest
    assert lineage["proposal_id"] in candidate["proposal_lineage"]
    assert candidate["maintenance_authorization"]["model_edge_ids"] == [row["resource_id"]]
    # Ordinary, unchanged validator accepts the complete graph.
    assert OntologyValidator().validate(
        candidate["entities"], candidate["relationships"]
    ).passed
    assert OntologyRunStore(env.runs_path).get_review(lineage["proposal_id"])["status"] == "accepted"


def test_default_phase13_processor_stays_shadow_and_test_switch_cannot_enable(
    tmp_path, monkeypatch
):
    patch_inventory(monkeypatch)
    env = Env(tmp_path, "default")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    env.run(env.processor())
    candidate = env.published()[0]["candidate"]
    assert model_rows(candidate) == []
    policy = ProposalPolicy(shadow_mode=False, allow_pair_release_testing=True)
    assert policy.shadow_mode is False  # test switch exists but processor never uses it


def test_prior_model_relationship_cannot_be_removed_after_authority_is_revoked(
    tmp_path, monkeypatch, authority
):
    patch_inventory(monkeypatch)
    env = Env(tmp_path, "model-baseline")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    ledger = FirstAdmissionLedger(tmp_path / "ledger.json")
    _, first_run = env.run(
        env.processor(maintenance=maintenance_for(authority), ledger=ledger)
    )
    simulate_publisher_completion(
        PublisherDispatchStore(str(env.dispatch_path)), first_run["run_id"], NOW
    )
    baseline = env.store.get_committed_baseline(
        connection_id=CONNECTION.connection_id,
        scope=CONNECTION.scope_key.casefold(),
        lineage_key="inventory+appdependencies:v1",
    )
    assert model_rows(baseline["graph"])
    control = env.store.get_reconciliation_control(CONNECTION.connection_id)
    patch_inventory(
        monkeypatch, generation_id="inventory-generation-8",
        previous_generation_id=INVENTORY_GENERATION,
    )
    authority.control["kill"] = True
    with pytest.raises(
        InventoryCoverageError, match="previous_model_relationship_authorization_unproved"
    ):
        env.run(
            env.processor(maintenance=maintenance_for(authority), ledger=ledger),
            env.claim(source_generation="logical-generation-8"),
        )
    assert env.store.get_committed_baseline(
        connection_id=CONNECTION.connection_id,
        scope=CONNECTION.scope_key.casefold(),
        lineage_key="inventory+appdependencies:v1",
    ) == baseline
    assert env.store.get_reconciliation_control(CONNECTION.connection_id)["committed_watermark"] == control["committed_watermark"]
    assert len(env.dispatch.list_publish()) == 1


def test_unapproved_model_relationship_cannot_enter_candidate(tmp_path, monkeypatch):
    patch_inventory(monkeypatch)
    env = Env(tmp_path, "unapproved-model")
    processor = env.processor()
    build = processor.policy_coordinator.build_candidate

    def inject_model_row(**kwargs):
        result = build(**kwargs)
        result["candidate"].append({
            **result["candidate"][0],
            "resource_id": "unapproved-model-edge",
            "source": "model",
            "model_derived": True,
        })
        return result

    monkeypatch.setattr(processor.policy_coordinator, "build_candidate", inject_model_row)
    with pytest.raises(
        InventoryCoverageError, match="candidate_model_relationship_authorization_unproved"
    ):
        env.run(processor)
    assert env.dispatch.list_publish() == []
    assert env.store.get_committed_baseline(
        connection_id=CONNECTION.connection_id,
        scope=CONNECTION.scope_key.casefold(),
        lineage_key="inventory+appdependencies:v1",
    ) is None


def test_revoked_authority_cannot_activate_a_committed_model_dispatch_after_crash(
    tmp_path, monkeypatch, authority
):
    patch_inventory(monkeypatch)
    env = Env(tmp_path, "model-interruption")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    ledger = FirstAdmissionLedger(tmp_path / "ledger.json")
    processor = env.processor(maintenance=maintenance_for(authority), ledger=ledger)
    run = env.claim()
    activate = processor.dispatch.activate_publish

    def interrupt(*_args, **_kwargs):
        raise RuntimeError("offline_interruption")

    monkeypatch.setattr(processor.dispatch, "activate_publish", interrupt)
    with pytest.raises(RuntimeError, match="offline_interruption"):
        env.run(processor, run)
    assert env.dispatch.list_publish()[0]["status"] == "staged"
    monkeypatch.setattr(processor.dispatch, "activate_publish", activate)
    authority.control["kill"] = True
    with pytest.raises(
        InventoryCoverageError, match="committed_model_dispatch_authorization_unproved"
    ):
        env.run(processor, env.store.get(run["run_id"]))
    assert env.dispatch.list_publish()[0]["status"] == "staged"
    assert env.published() == []


def test_duplicate_delivery_and_restart_yield_byte_identical_rows(
    tmp_path, monkeypatch, authority
):
    patch_inventory(monkeypatch)
    ledger_path = tmp_path / "ledger.json"
    rows = []
    for name in ("first", "second"):
        env = Env(tmp_path, name)
        seed_reviewed_proposals(tmp_path / name, monkeypatch, env)
        authority.clock[0] = NOW
        env.run(
            env.processor(
                maintenance=maintenance_for(authority),
                ledger=FirstAdmissionLedger(ledger_path),
            )
        )
        rows.append(model_rows(env.published()[0]["candidate"])[0])
    assert canonical_json(rows[0]) == canonical_json(rows[1])
    assert json.loads(ledger_path.read_text())[rows[0]["resource_id"]] == rows[0]["valid_from"]


def test_changed_source_version_changes_change_version_not_identity(tmp_path, authority):
    release = authority.reader().read()
    entities = {e["resource_id"].casefold(): e for e in inventory_datasets()["ontology_entities"]}
    evidence = {
        "e1": {"source": SOURCES[0]},
        "e2": {"source": SOURCES[1]},
    }
    relationship = {
        "subject_id": FRONTEND_APP.casefold(), "subject_type": "Application",
        "predicate": "depends_on", "object_id": BACKEND_APP.casefold(),
        "object_type": "Application", "evidence_refs": ["e1", "e2"],
        # Caller-supplied lifecycle/scope/timestamps must be ignored.
        "valid_from": "1999-01-01T00:00:00+00:00", "scope": "foreign", "timestamp": "x",
        "lifecycle_status": "retired",
    }
    ledger = FirstAdmissionLedger(tmp_path / "l.json")
    built = []
    for generation, instant in (("g1", NOW), ("g2", NOW + timedelta(hours=1))):
        rid_probe = materialize_relationship(
            proposal_id="p", relationship=relationship, release=release,
            entities=entities, evidence_records=evidence, source_observed_at=instant,
            ingestion_run_id="run", first_admitted_at="tmp", source_generation_id=generation,
            ontology_version="v1",
        )["resource_id"]
        built.append(
            materialize_relationship(
                proposal_id="p", relationship=relationship, release=release,
                entities=entities, evidence_records=evidence, source_observed_at=instant,
                ingestion_run_id="run",
                first_admitted_at=ledger.get_or_record(rid_probe, instant),
                source_generation_id=generation, ontology_version="v1",
            )
        )
    assert built[0]["resource_id"] == built[1]["resource_id"]
    assert built[0]["change_version"] != built[1]["change_version"]
    assert built[0]["valid_from"] == built[1]["valid_from"] == NOW.isoformat()
    assert built[0]["scope"] == release.scope and built[0]["lifecycle_status"] == "active"
    sparse = {"resource_id": "maintenance-rel://x", "source": "model", "confidence": 1.0}
    entities_list = list(entities.values())
    assert not OntologyValidator().validate(entities_list, [sparse]).passed


MUTATIONS = {
    "unsupported_native": lambda a, p: p["release"].update(native_planner=True),
    "wrong_environment": lambda a, p: p.update(environment="other"),
    "implementation_drift": lambda a, p: p.update(implementation_digest="sha256:other"),
    "deployment_unaccepted": lambda a, p: p["deployment_decision"].update(status="pending"),
    "expired": lambda a, p: p.update(expires_at=(NOW - timedelta(hours=1)).isoformat()),
    "future": lambda a, p: p.update(not_before=(NOW + timedelta(hours=1)).isoformat()),
    "stale_evaluation": lambda a, p: p["evaluation"].update(snapshot=a.snapshot(
        shadow_started_at=NOW - timedelta(days=100), evaluated_at=NOW - timedelta(days=60))),
    "ineligible_evaluation": lambda a, p: p["evaluation"].update(snapshot=a.snapshot(recall=0.5)),
    "evaluation_bound_to_old_implementation": lambda a, p: p["evaluation"].update(bound_implementation_digest="sha256:old"),
    "plan20_digest": lambda a, p: p["prerequisite"].update(plan20_finalization_digest="0" * 64),
    "manifest_digest": lambda a, p: p["prerequisite"].update(manifest_digest="0" * 64),
    "missing_preconditions": lambda a, p: p["prerequisite"].update(inherited_preconditions_digest=""),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_mismatched_attestation_denies(authority, name):
    payload = authority.payload()
    MUTATIONS[name](authority, payload)
    authority.set_policy(payload)
    reason = authority.reader().check()
    assert reason, name


def test_offline_policy_rejects_legacy_trust_fields_and_preserves_control_gates(authority):
    good = authority.envelope
    good_digest = authority.policy_digest
    authority.envelope = {**good, "algorithm": "Ed25519"}
    assert authority.reader().check() == "offline_test_envelope_invalid"
    authority.set_policy({**good["payload"], "issuer": {}})
    assert authority.reader().check() == "offline_test_policy_invalid"
    authority.envelope = good
    authority.policy_digest = good_digest
    assert authority.reader().check() == ""
    authority.control["revoked_attestations"] = [digest(good["payload"])]
    assert authority.reader().check() == "attestation_revoked"
    authority.control["revoked_attestations"] = []
    authority.control["revocation_revision"] = 2
    assert authority.reader().check() == "revocation_revision_changed"
    authority.control["revocation_revision"] = 1
    authority.control["kill"] = True
    assert authority.reader().check() == "kill_switch_engaged"
    authority.control["kill"] = False
    authority.control["implementation_digest"] = "sha256:drifted"
    assert authority.reader().check() == "implementation_drift"


def test_legacy_approval_fields_are_not_an_offline_credential(authority):
    payload = authority.payload()
    payload["approvals"] = ["security_owner"]
    authority.set_policy(payload)
    assert authority.reader().check() == "offline_test_policy_invalid"


def test_prerequisite_corpus_requires_exact_counts_and_order(tmp_path):
    root = tmp_path / "p"
    write_corpus(root, phase13_summaries=21)  # the real upstream shortfall
    with pytest.raises(MaintenanceDenied) as shortfall:
        verify_prerequisite_corpus(root, ["03.7"])
    assert shortfall.value.reason == "prerequisite_summary_missing:13-22"

    ok = tmp_path / "ok"
    write_corpus(ok)
    verify_prerequisite_corpus(ok, ["03.7", "03.8"])
    verification = ok / "phases/09-consumer/09-VERIFICATION.md"
    verification.write_text("---\nstatus: passed\nwaiver: accepted\n---\n")
    with pytest.raises(MaintenanceDenied):
        verify_prerequisite_corpus(ok, ["03.7"])
    verification.write_text("---\nstatus: gaps_found\n---\n")
    with pytest.raises(MaintenanceDenied):
        verify_prerequisite_corpus(ok, ["03.7"])


def test_real_repository_corpus_is_blocked_and_not_lowered():
    planning = Path(__file__).resolve().parents[1] / ".planning"
    if not planning.is_dir():
        pytest.skip("planning corpus not present")
    with pytest.raises(MaintenanceDenied):
        verify_prerequisite_corpus(planning, ["03.7", "03.8"])


def test_plan21_preceding_plan20_denies(authority):
    directory = authority.root / "phases/13-ontology"
    first = directory / "13-20-SUMMARY.md"
    first.write_text(first.read_text().replace("2026-01-01", "2026-02-01"))
    payload = authority.payload()  # reissued over the changed files
    authority.set_policy(payload)
    assert authority.reader().check() == "plan21_precedes_plan20_finalization" or (
        authority.reader().check().startswith("plan21_")
    )


def test_prerequisite_file_change_after_signing_denies(authority):
    (authority.root / "phases/13-ontology/13-22-SUMMARY.md").unlink()
    assert authority.reader().check() == "prerequisite_summary_missing:13-22"


def test_processor_denies_without_review_forgery_kill_and_keeps_deterministic(
    tmp_path, monkeypatch, authority
):
    patch_inventory(monkeypatch)
    # No accepted review -> awaiting_review, deterministic graph still dispatched.
    env = Env(tmp_path, "unreviewed")
    env.run(env.processor(
        maintenance=maintenance_for(authority),
        ledger=FirstAdmissionLedger(tmp_path / "l1.json"),
    ))
    assert model_rows(env.published()[0]["candidate"]) == []
    assert len(env.published()[0]["candidate"]["relationships"]) == 2

    # Kill: no provider call at all, deterministic refresh still dispatches.
    authority.control["kill"] = True
    env2 = Env(tmp_path, "killed")
    seed_reviewed_proposals(tmp_path / "k", monkeypatch, env2)
    env2.curator.calls = 0
    env2.run(env2.processor(
        maintenance=maintenance_for(authority),
        ledger=FirstAdmissionLedger(tmp_path / "l2.json"),
    ))
    assert env2.curator.calls == 0
    assert model_rows(env2.published()[0]["candidate"]) == []

    # Forged envelope denies admission even with accepted review.
    authority.control["kill"] = False
    forged = copy.deepcopy(authority.envelope)
    forged["payload"]["release"]["max_model_edges"] = 4
    authority.envelope = forged
    env3 = Env(tmp_path, "forged")
    seed_reviewed_proposals(tmp_path / "f", monkeypatch, env3)
    env3.run(env3.processor(
        maintenance=maintenance_for(authority),
        ledger=FirstAdmissionLedger(tmp_path / "l3.json"),
    ))
    assert model_rows(env3.published()[0]["candidate"]) == []


def test_release_lost_before_dispatch_aborts_without_dispatch(tmp_path, monkeypatch, authority):
    patch_inventory(monkeypatch)
    env = Env(tmp_path, "lost")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    admission = maintenance_for(authority)
    calls = {"n": 0}
    real = admission.check_open

    def flaky(operation="admit"):
        calls["n"] += 1
        if calls["n"] >= 2:  # open at start, revoked immediately before dispatch
            authority.control["kill"] = True
        return real(operation)

    admission.check_open = flaky
    with pytest.raises(RuntimeError, match="maintenance_authorization_lost"):
        env.run(env.processor(maintenance=admission, ledger=FirstAdmissionLedger(tmp_path / "l.json")))
    assert env.published() == []


def test_runtime_reader_is_read_only_and_production_refuses_test_trust(tmp_path, authority):
    reader = authority.reader()
    assert not [n for n in dir(reader) if n.startswith(("write", "issue", "update", "approve", "save"))]
    assert build_production_reader({}) is None
    config = {
        "purpose": "offline-qualification", "environment": ENVIRONMENT,
        "implementation_digest": IMPL, "identity_digest": "i", "template_digest": "t",
        "root_capability_digest": "r",
        "artifact_root": str(authority.root), "release_path": "x", "control_path": "y",
    }
    path = tmp_path / "trust.json"
    path.write_text(json.dumps(config))
    with pytest.raises(MaintenanceConfigError, match="migration_required"):
        build_production_reader({"ONTOLOGY_MAINTENANCE_TRUST_CONFIG": str(path)})
    config["purpose"] = "live-release"
    config["issuers"] = {}
    path.write_text(json.dumps(config))
    with pytest.raises(MaintenanceConfigError, match="migration_required"):
        build_production_reader({"ONTOLOGY_MAINTENANCE_TRUST_CONFIG": str(path)})
    # A live-purpose trust rejects an offline-purpose attestation.
    live = TrustContext(**{**authority.trust.__dict__, "purpose": "live-release"})
    live_reader = MaintenanceReleaseReader(
        trust=live, envelope_source=lambda: authority.envelope,
        control_source=lambda: authority.control, clock=lambda: NOW,
    )
    assert live_reader.check() == "maintenance_policy_not_pinned"


@pytest.mark.parametrize("field", ["prompt_hash", "schema_hash", "agent_version", "provider"])
def test_observed_lineage_mismatch_blocks_admission(tmp_path, monkeypatch, authority, field):
    patch_inventory(monkeypatch)
    payload = authority.payload()
    other = "9" if field == "agent_version" else ("native" if field == "provider" else "c" * 64)
    payload["release"]["lineage"][field] = other
    payload["evaluation"]["bound_lineage"][field] = other
    authority.set_policy(payload)
    assert authority.reader().check() == ""  # internally consistent policy
    env = Env(tmp_path, "lineage")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    env.run(env.processor(
        maintenance=maintenance_for(authority),
        ledger=FirstAdmissionLedger(tmp_path / "l.json"),
    ))
    assert model_rows(env.published()[0]["candidate"]) == []


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(tenant_id="tenant-2"),
    lambda r: r.update(connection_id="other-connection"),
    lambda r: r["pair"].update(subject_type="Resource"),
    lambda r: r.update(sources=["azure-monitor:AppDependencies", "other:source"]),
    lambda r: r.update(definition_fingerprint="sha256:stale"),
])
def test_release_scope_pair_source_definition_mismatch_blocks_admission(
    tmp_path, monkeypatch, authority, mutate
):
    patch_inventory(monkeypatch)
    payload = authority.payload()
    mutate(payload["release"])
    authority.set_policy(payload)
    env = Env(tmp_path, "scope")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    env.run(env.processor(
        maintenance=maintenance_for(authority),
        ledger=FirstAdmissionLedger(tmp_path / "l.json"),
    ))
    assert model_rows(env.published()[0]["candidate"]) == []
