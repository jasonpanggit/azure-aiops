"""Validated user bindings for internal investigation ledger builders."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import operations.autonomous_investigation as autonomous
import operations.orchestration_service as orchestration
from api.delegated_identity import (
    DelegatedFabricUserIdentity,
    delegated_user_fingerprint,
)
from api.rbac import Grant, Principal
from api.routers import copilot, multi_agent
from api.scope import Scope
from operations.autonomous_investigation import (
    InvestigationLedgerStore,
    public_ledger,
)
from operations.gold_grounding_audit import persist_gold_audit
from operations.investigation_thread_store import (
    InvestigationThreadStore,
    ThreadNotFound,
)
from operations.page_context import PageSnapshot
from operations.tools import ToolResult
from storage.onelake_documents import OneLakeDocumentStore

_SUBJECT = "operator@example.com"
_SCOPE = Scope.unrestricted()
_USER = DelegatedFabricUserIdentity(
    principal_subject=_SUBJECT,
    tenant_id="11111111-1111-4111-8111-111111111111",
    object_id="22222222-2222-4222-8222-222222222222",
)
_OTHER_USER = DelegatedFabricUserIdentity(
    principal_subject=_SUBJECT,
    tenant_id=_USER.tenant_id,
    object_id="33333333-3333-4333-8333-333333333333",
)
_PRINCIPAL = Principal(subject=_SUBJECT, grants=(Grant("admin"),))
_RESOURCE = (
    "/subscriptions/sub-a/resourceGroups/rg/"
    "providers/Microsoft.Compute/virtualMachines/vm-a"
)


def _snapshot() -> PageSnapshot:
    return PageSnapshot.model_validate({
        "page_kind": "network",
        "page_id": "network",
        "question": "Explain the network view",
    })


def _evidence() -> dict[str, Any]:
    return {
        "findings": [{
            "finding_id": "finding-1",
            "resource_ids": [_RESOURCE],
            "citations": [{
                "gold_table": "ontology_entities",
                "row_key": _RESOURCE,
                "as_of": "2026-11-09T00:00:00+00:00",
                "confidence": 1.0,
            }],
            "scope_ok": True,
            "degraded": False,
            "degraded_reason": "",
            "summary": "A test observation.",
        }]
    }


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[OneLakeDocumentStore, InvestigationLedgerStore, InvestigationThreadStore]:
    documents = OneLakeDocumentStore(tmp_path)
    ledgers = InvestigationLedgerStore(documents=documents)
    threads = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(orchestration, "investigation_thread_store", lambda: threads)
    monkeypatch.setattr(multi_agent, "ledger_store", lambda: ledgers)
    monkeypatch.setattr(
        autonomous, "_agent_run",
        lambda agent, *_args, **_kwargs: autonomous._failed_run(agent, "offline"),
    )
    monkeypatch.setattr(
        autonomous, "_resolve_context_narrator", lambda *_args, **_kwargs: (None, "")
    )
    monkeypatch.setattr(
        autonomous, "_resolve_foundry_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        autonomous, "call_tool", lambda *_args, **_kwargs: ToolResult(status="empty")
    )
    monkeypatch.setattr(
        copilot, "call_tool", lambda *_args, **_kwargs: ToolResult(status="empty")
    )
    return documents, ledgers, threads


def _create_ledger(
    kind: str,
    *,
    ledgers: InvestigationLedgerStore,
    delegated_user: DelegatedFabricUserIdentity | None,
) -> dict[str, Any]:
    if kind == "legacy_autonomous":
        ledger = autonomous.run_autonomous_investigation(
            "Explain this view", context=object(), scope=_SCOPE,
            principal=_PRINCIPAL, delegated_user=delegated_user,
        )
    elif kind == "legacy_context":
        ledger = autonomous.run_context_investigation(
            _snapshot(), context=object(), scope=_SCOPE,
            principal=_PRINCIPAL, delegated_user=delegated_user,
        )
    elif kind == "canonical_context":
        ledger = copilot._run_context_via_canonical(
            _snapshot(), context=object(), scope=_SCOPE,
            principal=_PRINCIPAL, delegated_user=delegated_user,
        )
    elif kind == "canonical_autonomous":
        response = multi_agent._create_investigation_canonical(
            multi_agent.InvestigationCreateRequest(objective="Explain this view"),
            context=object(), scope=_SCOPE, principal=_PRINCIPAL,
            delegated_user=delegated_user,
        )
        return response["data"]
    else:
        raise AssertionError(f"Unknown test builder: {kind}")
    ledgers.add(ledger)
    return public_ledger(ledger)


@pytest.mark.parametrize(
    "kind",
    ["legacy_autonomous", "legacy_context", "canonical_context", "canonical_autonomous"],
)
def test_ledger_builders_bind_validated_user_without_exposing_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    documents, ledgers, threads = _setup(tmp_path, monkeypatch)
    public = _create_ledger(kind, ledgers=ledgers, delegated_user=_USER)
    fingerprint = delegated_user_fingerprint(_USER)
    restarted = InvestigationLedgerStore(documents=documents)
    ledger_id = public["ledger_id"]

    assert fingerprint not in json.dumps(public)
    assert _USER.object_id not in json.dumps(public)
    assert restarted.get(ledger_id, _SUBJECT) is None
    assert restarted.get(
        ledger_id, _SUBJECT, delegated_user_sha256=delegated_user_fingerprint(_OTHER_USER)
    ) is None
    stored = restarted.get(ledger_id, _SUBJECT, delegated_user_sha256=fingerprint)
    assert stored is not None
    assert stored["delegated_identity_version"] == 1
    if kind.startswith("canonical"):
        assert threads.history(
            public["thread_id"], _SUBJECT, _SCOPE, delegated_user_sha256=fingerprint
        )
        with pytest.raises(ThreadNotFound):
            threads.history(
                public["thread_id"], _SUBJECT, _SCOPE,
                delegated_user_sha256=delegated_user_fingerprint(_OTHER_USER),
            )

    receipt = persist_gold_audit(
        documents=documents,
        owner_id=ledger_id,
        delegated_user=_USER,
        effective_scope=_SCOPE,
        generation_id="test-generation",
        item_version="test-version",
        source_observed_at=datetime(2026, 11, 9, tzinfo=UTC),
        evidence=_evidence(),
        max_owner_document_bytes=1_000_000,
        max_audit_document_bytes=64_000,
    )
    assert receipt.evidence_snapshot() == _evidence()


@pytest.mark.parametrize(
    "kind",
    ["legacy_autonomous", "legacy_context", "canonical_context", "canonical_autonomous"],
)
@pytest.mark.parametrize(
    "user",
    [
        DelegatedFabricUserIdentity(
            principal_subject="other@example.com",
            tenant_id=_USER.tenant_id,
            object_id=_USER.object_id,
        ),
        DelegatedFabricUserIdentity(
            principal_subject=_SUBJECT,
            tenant_id=_USER.tenant_id,
            object_id="00000000-0000-0000-0000-000000000000",
        ),
    ],
)
def test_invalid_user_fails_before_ledger_or_thread_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    user: DelegatedFabricUserIdentity,
) -> None:
    _documents, ledgers, _threads = _setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        _create_ledger(kind, ledgers=ledgers, delegated_user=user)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "kind",
    ["legacy_autonomous", "legacy_context", "canonical_context", "canonical_autonomous"],
)
def test_legacy_builder_without_delegation_keeps_existing_owner_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    documents, ledgers, _threads = _setup(tmp_path, monkeypatch)
    public = _create_ledger(kind, ledgers=ledgers, delegated_user=None)
    stored = InvestigationLedgerStore(documents=documents).get(public["ledger_id"], _SUBJECT)
    assert stored is not None
    assert "delegated_user_sha256" not in stored
    assert "delegated_identity_version" not in stored
