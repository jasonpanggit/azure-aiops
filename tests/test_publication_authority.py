"""Offline qualification of exact publication policy, not deployed access proof."""

import copy
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ontology_discovery.maintenance_release import (
    PURPOSE_LIVE,
    MaintenanceDenied,
    MaintenanceRelease,
    TrustContext,
    digest,
)
from ontology_discovery.publication_authority import PublicationAuthorityIssuer
from ontology_discovery.sql_publication_control import (
    SqlPublicationAuthority,
    SqlPublicationError,
)

TARGET_ID = "191c9b47-2839-4983-97e8-2d8c6f1889eb"
OWNER = "38666bd3-5d4d-4d24-9fe3-fe279785ca93"
SESSION = "0c757db0-50c7-4e42-923c-1d674c9d4961"
ATTEMPT = "18655a3e-83af-46ce-a0c2-4659f1831ad5"


@pytest.fixture
def scenario(tmp_path):
    now = datetime(2026, 10, 30, 8, tzinfo=UTC)
    target = {
        "tenant_id": "262a3a77-7d74-4684-8937-897d98d2a17a",
        "subscription_id": "890c9bfc-d09c-4143-9ce5-465e75e3eecc",
        "connection_id": "demo", "workspace_id": "2c1fea36-104d-4c26-86db-12e09e432b41",
        "item_id": TARGET_ID, "definition_fingerprint": "sha256:" + "1" * 64,
    }
    release = MaintenanceRelease(
        release_id="qualified-release", attestation_digest="a" * 64,
        purpose=PURPOSE_LIVE, revocation_revision=4, **target,
        sources=("inventory", "monitor"), pair=("app", "uses", "app"),
        lineage={"model": "pinned"}, ontology_version="v2",
        operations=frozenset({"admit", "restore"}), max_model_edges=1,
        expires_at=now + timedelta(minutes=5),
    )
    trust = TrustContext(
        purpose=PURPOSE_LIVE, environment="dev", implementation_digest="i",
        identity_digest="id", template_digest="t", root_capability_digest="r",
        artifact_root=tmp_path,
    )
    catalog = '{"candidate":{"generation_id":"actual-sealed-attempt"}}'
    payload = {
        "version": "publication-authority-policy/v2", "environment": "dev",
        "implementation_digest": "i", "identity_digest": "id",
        "template_digest": "t", "root_capability_digest": "r",
        "target_id": TARGET_ID, "target": target, "owner_id": OWNER,
        "session_id": SESSION, "epoch": 1, "attempt_id": ATTEMPT,
        "catalog_digest": hashlib.sha256(catalog.encode()).hexdigest(),
        "operation": "admit", "release_binding": release.authorization_binding(),
        "evidence_digest": "e" * 64, "issued_at": now.isoformat(),
        "valid_from": now.isoformat(), "valid_until": (now + timedelta(minutes=1)).isoformat(),
    }
    control = Mock()
    control.read_control.return_value = {
        "target_id": TARGET_ID, "owner_id": OWNER, "session_id": SESSION,
        "epoch": 1, "session_deadline": (now + timedelta(minutes=3)).isoformat(),
    }
    control.read_attempt.return_value = {"catalog_json": catalog}
    authority = Mock(spec=SqlPublicationAuthority)
    reader = Mock()
    reader.read.return_value = release
    envelope = {"payload": copy.deepcopy(payload)}

    def update():
        envelope.clear()
        envelope.update(payload=copy.deepcopy(payload))

    clock = Mock(return_value=now)
    issuer = PublicationAuthorityIssuer(
        trust=trust, release_reader=reader, control=control, authority=authority,
        target_id=TARGET_ID, expected_target=target, review_source=lambda: envelope,
        clock=clock,
    )
    return SimpleNamespace(
        issuer=issuer, payload=payload, envelope=envelope, update=update,
        reader=reader, control=control, authority=authority, release=release,
        now=now, clock=clock, trust=trust,
    )


@pytest.mark.parametrize("operation", ["admit", "restore"])
def test_authorized_unsigned_exact_policy_records_one_grant(scenario, operation):
    s = scenario
    s.payload["operation"] = operation
    s.update()
    assert s.issuer.issue(operation) == digest(s.envelope)
    assert s.authority.authorize.call_count == 2
    s.authority.record_grant.assert_called_once_with(
        TARGET_ID, SESSION, 1, catalog_digest=s.payload["catalog_digest"],
        operation=operation, authority_digest=digest(s.envelope),
        evidence_digest=s.payload["evidence_digest"],
        valid_from=s.now, valid_until=s.now + timedelta(minutes=1),
    )
    assert s.control.read_control.call_count == 2
    assert s.reader.read.call_count == 2


def test_reader_diagnostic_cannot_issue(scenario):
    s = scenario
    issuer = PublicationAuthorityIssuer(
        trust=s.trust, release_reader=s.reader, control=s.control,
        target_id=TARGET_ID, expected_target=s.payload["target"],
        review_source=lambda: s.envelope, clock=s.clock,
    )
    assert issuer.validate("admit") == digest(s.envelope)
    with pytest.raises(MaintenanceDenied, match="authority_client_unavailable"):
        issuer.issue("admit")
    assert not s.authority.mock_calls


def test_unauthorized_identity_never_reaches_grant(scenario):
    s = scenario
    s.authority.authorize.side_effect = SqlPublicationError("authority_identity_required")
    with pytest.raises(SqlPublicationError, match="authority_identity_required"):
        s.issuer.issue("admit")
    s.authority.record_grant.assert_not_called()
    s.reader.read.assert_not_called()


@pytest.mark.parametrize(("field", "value"), [
    ("version", "publication-authority-review/v1"), ("environment", "prod"),
    ("implementation_digest", "changed"), ("target_id", SESSION), ("target", {}),
    ("session_id", "not-a-uuid"), ("epoch", True), ("epoch", 0),
    ("catalog_digest", "F" * 64), ("evidence_digest", ""),
    ("operation", "restore"), ("release_binding", {}),
    ("valid_from", "2026-10-31T00:00:00+00:00"),
    ("valid_until", "2026-10-30T07:59:59+00:00"),
    ("issued_at", "2026-10-30T08:01:00+00:00"),
    ("valid_until", "2026-10-30T08:01:00"),
])
def test_wrong_policy_binding_never_reaches_grant(scenario, field, value):
    s = scenario
    s.payload[field] = value
    s.update()
    with pytest.raises(MaintenanceDenied):
        s.issuer.issue("admit")
    s.authority.record_grant.assert_not_called()


@pytest.mark.parametrize("field", [
    "tenant_id", "subscription_id", "connection_id", "workspace_id", "item_id",
    "definition_fingerprint",
])
def test_each_wrong_scope_is_denied(scenario, field):
    scenario.envelope["payload"]["target"][field] = "wrong"
    with pytest.raises(MaintenanceDenied, match="binding_mismatch"):
        scenario.issuer.issue("admit")
    scenario.authority.record_grant.assert_not_called()


@pytest.mark.parametrize("field", ["issuer", "approvals", "signature", "caller_identity"])
def test_request_cannot_supply_identity_or_legacy_signature(scenario, field):
    scenario.envelope["payload"][field] = "not authority"
    with pytest.raises(MaintenanceDenied, match="payload_invalid"):
        scenario.issuer.issue("admit")
    scenario.authority.record_grant.assert_not_called()


@pytest.mark.parametrize("change", ["release", "session", "expiry", "kill", "identity", "policy"])
def test_fresh_checks_deny_changes_before_write(scenario, change):
    s = scenario
    if change == "release":
        changed = copy.copy(s.release)
        object.__setattr__(changed, "attestation_digest", "f" * 64)
        s.reader.read.side_effect = [s.release, changed]
    elif change == "session":
        original = copy.deepcopy(s.control.read_control.return_value)
        s.control.read_control.side_effect = [original, {**original, "epoch": 2}]
    elif change == "expiry":
        s.clock.side_effect = [s.now, s.now + timedelta(minutes=2)]
    elif change == "identity":
        s.authority.authorize.side_effect = [None, SqlPublicationError("revoked")]
    elif change == "policy":
        def mutate_policy(*args):
            s.envelope.clear()
            return s.control.read_attempt.return_value
        s.control.read_attempt.side_effect = mutate_policy
    else:
        s.reader.read.side_effect = [s.release, MaintenanceDenied("kill_switch_engaged")]
    with pytest.raises((MaintenanceDenied, SqlPublicationError)):
        s.issuer.issue("admit")
    s.authority.record_grant.assert_not_called()


def test_uncertain_sql_write_not_retried(scenario):
    scenario.authority.record_grant.side_effect = TimeoutError("uncertain write")
    with pytest.raises(TimeoutError):
        scenario.issuer.issue("admit")
    assert scenario.authority.record_grant.call_count == 1


@pytest.mark.parametrize("change", ["catalog", "session", "release", "expiry"])
def test_read_only_validation_preserves_non_signature_gates(scenario, change):
    s = scenario
    if change == "catalog":
        s.control.read_attempt.return_value = {"catalog_json": "{}"}
    elif change == "session":
        s.control.read_control.return_value["epoch"] = 2
    elif change == "release":
        s.reader.read.side_effect = MaintenanceDenied("prerequisite_incomplete")
    else:
        s.clock.return_value = s.now + timedelta(minutes=2)
    with pytest.raises(MaintenanceDenied):
        s.issuer.validate("admit")
    assert not s.authority.mock_calls


def test_sql_datetime2_deadline_remains_utc(scenario):
    s = scenario
    s.control.read_control.return_value["session_deadline"] = (
        (s.now + timedelta(minutes=3)).replace(tzinfo=None).isoformat()
    )
    s.issuer.issue("admit")
    s.authority.record_grant.assert_called_once()
