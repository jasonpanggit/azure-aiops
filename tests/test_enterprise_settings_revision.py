"""Reviewed settings CAS, legacy migration and global authorization boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from threading import Barrier
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from test_governance import ADMIN_TOKEN, READER_TOKEN, _client, _headers

from api import runtime
from api.auth import StaticTokenAuthenticator
from api.rbac import Grant, Principal
from api.scope import Scope
from intelligence.governance import settings as settings_module
from intelligence.governance.settings import (
    MAX_SETTINGS_BYTES,
    MAX_SETTINGS_REVISION,
    SETTINGS_DOCUMENT,
    EnterpriseSettingsStore,
    SettingsChange,
    SettingsValidationError,
)
from ontology.subscription_connection import CredentialReference, SubscriptionConnection
from operations.patching.adapters import PatchExecutionUnavailable
from operations.patching.models import (
    OPERATION_INSTALL_PATCHES,
    OPERATION_NODE_IMAGE_UPGRADE,
    TARGET_KIND_ARC_SERVER,
    PatchRun,
    PatchTarget,
)
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore


def _write(store, changes=None, revision=0):
    return store.update(
        changes or {"retention_policy": {"audit_log_days": 30}},
        expected_revision=revision, reason="Reviewed retention", actor="admin@example.com",
    )


def test_persisted_settings_survive_a_new_store_and_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "aiops_home", lambda: tmp_path)
    first = runtime._settings_store()
    assert first.read_versioned()["revision"] == 0
    result = _write(first)
    assert result["revision"] == 1
    assert result["persistent"] is True
    assert result["last_change"]["actor"] == "admin@example.com"
    assert result["last_change"]["reason"] == "Reviewed retention"
    assert runtime._settings_store().read_versioned() == result
    assert "revision" not in runtime._settings_store().read()


def test_legacy_partial_settings_keep_defaults_and_revision(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    documents.create_only(SETTINGS_DOCUMENT, {
        "revision": 7, "settings": {"retention_policy": {"audit_log_days": 50}},
    })
    store = EnterpriseSettingsStore(documents)
    assert store.read_versioned()["last_change"] is None
    assert store.read()["retention_policy"]["estate_snapshot_days"] == 365
    assert _write(store, revision=7)["revision"] == 8


@pytest.mark.parametrize("revision", [True, -1, 1.5, "0", MAX_SETTINGS_REVISION])
def test_revision_and_reason_are_strict(revision):
    with pytest.raises(ValidationError):
        SettingsChange(expected_revision=revision, changes={"roles": []}, reason="Review")


@pytest.mark.parametrize("reason", ["", "  ", "a" * 1201])
def test_change_reason_required(reason):
    with pytest.raises(ValidationError):
        SettingsChange(expected_revision=0, changes={"roles": []}, reason=reason)


def test_stale_revision_and_merged_policy_bypass_cannot_write(tmp_path):
    store = EnterpriseSettingsStore(OneLakeDocumentStore(tmp_path))
    _write(store, {"agent_policy": {"allow_autonomous_remediation": True}})
    with pytest.raises(DocumentConflictError):
        _write(store)
    before = (tmp_path / SETTINGS_DOCUMENT).read_bytes()
    with pytest.raises(SettingsValidationError, match="human approval"):
        _write(store, {"agent_policy": {"require_human_approval": False}}, revision=1)
    assert (tmp_path / SETTINGS_DOCUMENT).read_bytes() == before


@pytest.mark.parametrize("payload", [
    {}, {"settings": {}, "revision": True}, {"settings": [], "revision": 0},
    {"settings": {}, "revision": -1}, {"settings": {}, "revision": "0"},
    {"settings": {"agent_policy": None}, "revision": 1},
    {"settings": {"agent_policy": {"require_human_approval": "false"}}, "revision": 1},
    {"settings": {}, "revision": 1, "patch_execution_enabled": "true"},
    {"settings": {}, "revision": 1, "last_change": {"actor": "someone"}},
    {"settings": {}, "revision": MAX_SETTINGS_REVISION + 1},
])
def test_corruption_never_reads_as_defaults_or_gets_overwritten(tmp_path, payload):
    documents = OneLakeDocumentStore(tmp_path)
    documents.create_only(SETTINGS_DOCUMENT, payload)
    before = (tmp_path / SETTINGS_DOCUMENT).read_bytes()
    store = EnterpriseSettingsStore(documents)
    with pytest.raises(RuntimeError):
        store.read()
    with pytest.raises(RuntimeError):
        _write(store)
    assert (tmp_path / SETTINGS_DOCUMENT).read_bytes() == before


@pytest.mark.parametrize("seed", [False, True])
def test_two_readers_only_one_writes_same_revision(tmp_path, seed):
    initial = EnterpriseSettingsStore(OneLakeDocumentStore(tmp_path))
    if seed:
        _write(initial)
    barrier = Barrier(2)

    class RacingDocuments(OneLakeDocumentStore):
        def read_snapshot(self, name):
            snapshot = super().read_snapshot(name)
            barrier.wait(timeout=10)
            return snapshot

    def writer(days):
        try:
            _write(
                EnterpriseSettingsStore(RacingDocuments(tmp_path)),
                {"retention_policy": {"audit_log_days": days}}, revision=int(seed),
            )
            return "saved"
        except DocumentConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(writer, [30, 60])) == ["conflict", "saved"]
    assert initial.read_versioned()["revision"] == int(seed) + 1


def test_nonfinite_and_oversize_writes_are_rejected_without_persistence(tmp_path):
    store = EnterpriseSettingsStore(OneLakeDocumentStore(tmp_path))
    for value in [float("nan"), float("inf"), "x" * MAX_SETTINGS_BYTES]:
        with pytest.raises(SettingsValidationError):
            _write(store, {"agent_policy": {"extension": value}})
    assert not (tmp_path / SETTINGS_DOCUMENT).exists()


def test_exact_serialized_document_limit_including_escaped_unicode(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, tzinfo=UTC)

    monkeypatch.setattr(settings_module, "datetime", Clock)
    store = EnterpriseSettingsStore(OneLakeDocumentStore(tmp_path))
    _write(store, {"report_templates": ["\u4e2d"]})
    path = tmp_path / SETTINGS_DOCUMENT
    payload = json.loads(path.read_text())
    # Revision 1/2/3 and frozen attribution have equal serialized lengths.
    available = MAX_SETTINGS_BYTES - len(path.read_bytes())
    value = "\u4e2d" + "x" * available
    _write(store, {"report_templates": [value]}, revision=1)
    before = path.read_bytes()
    assert len(before) == MAX_SETTINGS_BYTES
    with pytest.raises(SettingsValidationError, match="512 KiB"):
        _write(store, {"report_templates": [value + "x"]}, revision=2)
    assert path.read_bytes() == before
    assert payload["revision"] == 1


def test_etag_guards_against_out_of_band_same_revision_replacement(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    _write(EnterpriseSettingsStore(documents))
    original = documents.read_snapshot

    def changed(name):
        snapshot = original(name)
        payload = json.loads(json.dumps(snapshot.payload))
        payload["settings"]["retention_policy"]["audit_log_days"] = 99
        documents.replace_if_match(name, payload, expected_etag=snapshot.etag)
        return snapshot

    documents.read_snapshot = changed
    with pytest.raises(DocumentConflictError):
        _write(EnterpriseSettingsStore(documents), revision=1)
    assert original(SETTINGS_DOCUMENT).payload["settings"]["retention_policy"]["audit_log_days"] == 99


@pytest.mark.parametrize("operation", ["read_snapshot", "create_only", "replace_if_match"])
def test_storage_failures_are_safe_and_never_reset_the_policy(tmp_path, operation):
    documents = OneLakeDocumentStore(tmp_path)
    seeded = operation == "replace_if_match"
    if seeded:
        _write(EnterpriseSettingsStore(documents))
    path = tmp_path / SETTINGS_DOCUMENT
    before = path.read_bytes() if seeded else None

    def failure(*args, **kwargs):
        raise OSError("Private storage diagnostics")

    setattr(documents, operation, failure)
    client = _client(tmp_path)
    client.app.state.context.settings_store = EnterpriseSettingsStore(documents)
    if operation == "read_snapshot":
        response = client.get("/api/v1/governance/settings", headers=_headers())
        assert response.status_code == 503
        assert "Private" not in response.text
    response = client.patch(
        "/api/v1/governance/settings", headers=_headers(ADMIN_TOKEN),
        json={"expected_revision": int(seeded), "reason": "Review",
              "changes": {"retention_policy": {"audit_log_days": 30}}},
    )
    assert response.status_code == 503
    assert "Private" not in response.text
    assert (path.read_bytes() if path.exists() else None) == before


def test_api_requires_review_and_global_write_grant(tmp_path):
    client = _client(tmp_path)
    body = SettingsChange(
        expected_revision=0, reason="Review", changes={"retention_policy": {"audit_log_days": 30}},
    ).model_dump()
    assert client.patch(
        "/api/v1/governance/settings", headers=_headers(ADMIN_TOKEN),
        json=body["changes"],
    ).status_code == 400
    principal = Principal(subject="scoped", grants=(
        Grant("reader"), Grant("admin", Scope.from_mapping({"subscription": ["sub-a"]})),
    ))
    client.app.state.context.authenticator = StaticTokenAuthenticator({ADMIN_TOKEN: principal})
    client.app.state.context.settings_store = EnterpriseSettingsStore(OneLakeDocumentStore(tmp_path))
    assert client.get(
        "/api/v1/governance/settings", headers=_headers(ADMIN_TOKEN),
    ).json()["data"]["can_write"] is False
    response = client.patch(
        "/api/v1/governance/settings?subscription=sub-a",
        headers=_headers(ADMIN_TOKEN), json=body,
    )
    assert response.status_code == 403
    client.app.state.context.authenticator = StaticTokenAuthenticator({
        ADMIN_TOKEN: Principal(subject="global", grants=(Grant("admin"),)),
    })
    assert client.get(
        "/api/v1/governance/settings", headers=_headers(ADMIN_TOKEN),
    ).json()["data"]["can_write"] is True
    response = client.patch(
        "/api/v1/governance/settings?subscription=sub-a", headers=_headers(ADMIN_TOKEN), json=body,
    )
    assert response.status_code == 200
    assert response.json()["data"]["last_change"]["actor"] == "global"
    assert client.patch(
        "/api/v1/governance/settings", headers=_headers(ADMIN_TOKEN), json=body,
    ).status_code == 409


def test_api_corrupt_or_unavailable_storage_is_safe_503(tmp_path):
    client = _client(tmp_path)
    path = tmp_path / "settings" / SETTINGS_DOCUMENT
    path.parent.mkdir(parents=True)
    path.write_text("bad document with private details")
    client.app.state.context.settings_store = EnterpriseSettingsStore(
        OneLakeDocumentStore(tmp_path / "settings"),
    )
    response = client.get("/api/v1/governance/settings", headers=_headers())
    assert response.status_code == 503
    assert "private" not in response.text
    before = path.read_bytes()
    response = client.patch(
        "/api/v1/governance/settings", headers=_headers(ADMIN_TOKEN),
        json={"expected_revision": 0, "reason": "Review",
              "changes": {"retention_policy": {"audit_log_days": 30}}},
    )
    assert response.status_code == 503
    assert path.read_bytes() == before


def test_missing_settings_store_reads_explicit_nonpersistent_defaults(tmp_path):
    client = _client(tmp_path)
    client.app.state.context.settings_store = None
    response = client.get("/api/v1/governance/settings", headers=_headers())
    assert response.status_code == 200
    assert response.json()["data"]["persistent"] is False
    assert response.json()["warnings"]


def test_exhausted_revision_is_readable_but_not_writable(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    documents.create_only(SETTINGS_DOCUMENT, {"settings": {}, "revision": MAX_SETTINGS_REVISION})
    client = _client(tmp_path)
    client.app.state.context.settings_store = EnterpriseSettingsStore(documents)
    response = client.get("/api/v1/governance/settings", headers=_headers(ADMIN_TOKEN))
    assert response.status_code == 200
    assert response.json()["data"]["can_write"] is False


_PATCH_SUBSCRIPTION = "11111111-2222-4333-8444-555555555555"
_PATCH_TARGET = (
    f"/subscriptions/{_PATCH_SUBSCRIPTION}/resourceGroups/example-dev"
    "/providers/Microsoft.HybridCompute/machines/example-vm"
)
_SETTINGS_URL = "/api/v1/governance/settings"


@pytest.fixture
def patch_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("AIOPS_PATCH_EXECUTION", raising=False)
    home = tmp_path / "policy"
    monkeypatch.setattr(runtime, "aiops_home", lambda: home)
    client = _client(tmp_path)
    client.app.state.context.settings_store = runtime._settings_store()
    return client


def _save_patch_setting(client, enabled, *, revision=0, token=ADMIN_TOKEN):
    return client.patch(_SETTINGS_URL, headers=_headers(token), json={
        "expected_revision": revision, "reason": "Reviewed environment patch setting",
        "changes": {"agent_policy": {"patch_execution_enabled": enabled}},
    })


def test_patch_setting_is_administrator_only_and_records_the_reviewed_change(patch_settings):
    client = patch_settings
    assert client.get(_SETTINGS_URL, headers=_headers(ADMIN_TOKEN)).json()["data"][
        "patch_execution_state"
    ] == "disabled"
    assert _save_patch_setting(client, True, token=READER_TOKEN).status_code == 403
    result = _save_patch_setting(client, True)
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert data["patch_execution_state"] == "enabled"
    assert data["agent_policy"]["patch_execution_enabled"] is True
    change = data["agent_policy"]["patch_execution_toggle_change"]
    assert change["actor"] == "admin@example.com"
    assert change["reason"] == "Reviewed environment patch setting"
    assert change["revision"] == data["revision"] == 1
    assert change["before"] is False
    assert change["after"] is True
    _write(runtime._settings_store(), revision=1)
    assert runtime._settings_store().read()["agent_policy"]["patch_execution_toggle_change"] == change
    persisted = json.loads((runtime.aiops_home() / SETTINGS_DOCUMENT).read_text())
    assert persisted["patch_execution_enabled"] is True
    assert "patch_execution_enabled" not in persisted["settings"]["agent_policy"]
    reader = client.get(_SETTINGS_URL, headers=_headers()).json()["data"]
    assert "patch_execution_state" not in reader
    assert "patch_execution_enabled" not in reader["agent_policy"]
    assert "patch_execution_toggle_change" not in reader["agent_policy"]


def test_patch_setting_rejects_nonbooleans_and_deployment_overrides(patch_settings, monkeypatch):
    client = patch_settings
    for invalid in (1, "true", None, {"enabled": True}):
        response = _save_patch_setting(client, invalid)
        assert response.status_code == 400, response.text
    monkeypatch.setenv("AIOPS_PATCH_EXECUTION", "off")
    for enabled in (True, False):
        assert _save_patch_setting(client, enabled).status_code == 409
    data = client.get(_SETTINGS_URL, headers=_headers(ADMIN_TOKEN)).json()["data"]
    assert data["revision"] == 0
    assert data["patch_execution_state"] == "deployment_managed"


def test_retired_target_policy_is_not_promoted_and_keeps_its_receipt(patch_settings):
    client = patch_settings
    old_policy = {
        "enabled": True, "connection_id": "example-dev", "target_id": _PATCH_TARGET,
        "expires_at": "2099-01-01T00:00:00+00:00",
    }
    legacy = {
        "patch_execution": old_policy,
        "patch_execution_change": {
            "actor": "admin@example.com", "reason": "Approved the old target only",
            "recorded_at": "2026-01-01T00:00:00+00:00", "revision": 1,
            "before": {**old_policy, "enabled": False}, "after": old_policy,
        },
    }
    documents = OneLakeDocumentStore(runtime.aiops_home())
    documents.create_only(SETTINGS_DOCUMENT, {"revision": 1, "settings": {}, **legacy})
    data = client.get(_SETTINGS_URL, headers=_headers(ADMIN_TOKEN)).json()["data"]
    assert data["patch_execution_state"] == "disabled"
    assert "patch_execution" not in data["agent_policy"]
    before = documents.read_snapshot(SETTINGS_DOCUMENT)
    for rejected in (
        {"patch_execution": old_policy},
        {"patch_execution_toggle_change": legacy["patch_execution_change"]},
    ):
        assert client.patch(_SETTINGS_URL, headers=_headers(ADMIN_TOKEN), json={
            "expected_revision": 1, "reason": "Invalid policy change",
            "changes": {"agent_policy": rejected},
        }).status_code == 400
    assert documents.read_snapshot(SETTINGS_DOCUMENT) == before
    _write(runtime._settings_store(), revision=1)
    _write(runtime._settings_store(), revision=2)
    persisted = documents.read_snapshot(SETTINGS_DOCUMENT).payload
    assert persisted["legacy_patch_execution"] == legacy
    assert persisted["patch_execution_enabled"] is False
    assert "patch_execution" not in persisted
    assert "patch_execution_change" not in persisted


def test_legacy_self_approval_switch_cannot_block_or_reconfigure_single_operator_flow(
    patch_settings,
):
    client = patch_settings
    documents = OneLakeDocumentStore(runtime.aiops_home())
    documents.create_only(SETTINGS_DOCUMENT, {
        "revision": 1, "settings": {"agent_policy": {"allow_self_approval": False}},
    })
    data = client.get(_SETTINGS_URL, headers=_headers(ADMIN_TOKEN)).json()["data"]
    assert data["agent_policy"]["allow_self_approval"] is True
    before = documents.read_snapshot(SETTINGS_DOCUMENT)
    for value in (True, False):
        response = client.patch(_SETTINGS_URL, headers=_headers(ADMIN_TOKEN), json={
            "expected_revision": 1, "reason": "Stale editor",
            "changes": {"agent_policy": {"allow_self_approval": value}},
        })
        assert response.status_code == 400
        assert documents.read_snapshot(SETTINGS_DOCUMENT) == before
    _write(runtime._settings_store(), revision=1)
    assert runtime._settings_store().read()["agent_policy"]["allow_self_approval"] is True


def test_runtime_patching_uses_single_operator_approval_without_a_setting(monkeypatch):
    monkeypatch.setattr(runtime, "_onboarding_service", lambda: object())
    monkeypatch.setattr(runtime, "_patch_execution_adapter", lambda _onboarding: object())
    service = runtime._load_patching_service(lambda: object())
    assert service._allow_self_approval() is True


def test_existing_executor_observes_switch_and_dispatches_only_the_approved_run(
    patch_settings, monkeypatch,
):
    client = patch_settings
    onboarding = client.app.state.context.onboarding
    second_subscription = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    for connection_id, subscription_id in (
        ("example-dev", _PATCH_SUBSCRIPTION),
        ("example-test", second_subscription),
    ):
        onboarding.registry.add(SubscriptionConnection(
            connection_id=connection_id,
            name=connection_id,
            tenant_id="example-tenant",
            subscription_id=subscription_id,
            credential=CredentialReference(
                credential_id=f"{connection_id}-credential", tenant_id="example-tenant",
                client_id=f"{connection_id}-client", secret_ref="env://EXAMPLE_AZURE_SECRET",
            ),
        ))
    adapter = runtime._patch_execution_adapter(onboarding)
    credential_connections = []
    submissions = []
    revoke_during_login = False

    class Credential:
        def get_token(self, _scope):
            if revoke_during_login:
                _write(
                    runtime._settings_store(),
                    {"agent_policy": {"patch_execution_enabled": False}},
                    revision=1,
                )
            return SimpleNamespace(token="fixture-token")

    def credential(connection, _resolver):
        credential_connections.append(connection.connection_id)
        return Credential()

    def post(_client, url, *, headers, json):
        submissions.append((httpx.URL(url).path, json["windowsParameters"]))
        return httpx.Response(202)

    monkeypatch.setattr(runtime, "build_connection_credential", credential)
    monkeypatch.setattr(httpx.Client, "post", post)
    target = PatchTarget(
        target_id=_PATCH_TARGET,
        inventory_kind=TARGET_KIND_ARC_SERVER,
        subscription_id=_PATCH_SUBSCRIPTION,
        subscription_connection="example-dev",
    )
    run = PatchRun(
        "example", _PATCH_TARGET, TARGET_KIND_ARC_SERVER, OPERATION_INSTALL_PATCHES, ("KB123456",),
        subscription_id=_PATCH_SUBSCRIPTION, subscription_connection="example-dev",
    )
    with pytest.raises(PatchExecutionUnavailable, match="disabled") as disabled:
        adapter.submit(run, target)
    assert disabled.value.provider_submitted is False

    result = _save_patch_setting(client, True)
    assert result.status_code == 200, result.text
    assert credential_connections == submissions == []
    for mismatched in (
        replace(target, target_id=f"{_PATCH_TARGET}-other"),
        replace(target, subscription_connection="not-the-approved-connection"),
        replace(target, subscription_connection=""),
        replace(target, subscription_id="another-subscription"),
    ):
        with pytest.raises(PatchExecutionUnavailable, match="must match one Azure VM or Arc machine") as denied:
            adapter.submit(run, mismatched)
        assert denied.value.provider_submitted is False
    with pytest.raises(PatchExecutionUnavailable, match="must match one Azure VM or Arc machine"):
        adapter.submit(replace(run, operation=OPERATION_NODE_IMAGE_UPGRADE), target)
    assert credential_connections == submissions == []
    adapter.submit(run, target)
    another = replace(
        target,
        target_id=_PATCH_TARGET.replace(_PATCH_SUBSCRIPTION, second_subscription),
        subscription_id=second_subscription,
        subscription_connection="example-test",
    )
    adapter.submit(replace(
        run, target_id=another.target_id, subscription_id=second_subscription,
        subscription_connection="example-test",
    ), another)
    assert credential_connections == ["example-dev", "example-test"]
    assert submissions == [
        (f"{_PATCH_TARGET}/installPatches", {"kbNumbersToInclude": ["KB123456"]}),
        (f"{another.target_id}/installPatches", {"kbNumbersToInclude": ["KB123456"]}),
    ]

    scoped = runtime._patch_execution_adapter(
        onboarding, Scope.from_mapping({"subscription_connection": ["another-connection"]}),
    )
    with pytest.raises(PatchExecutionUnavailable, match="Exactly one active subscription connection"):
        scoped.submit(run, target)
    revoke_during_login = True
    with pytest.raises(PatchExecutionUnavailable, match="disabled") as revoked:
        adapter.submit(run, target)
    assert revoked.value.provider_submitted is False
    with pytest.raises(PatchExecutionUnavailable, match="disabled"):
        adapter.submit(run, target)
    assert credential_connections == ["example-dev", "example-test", "example-dev"]
    assert len(submissions) == 2
