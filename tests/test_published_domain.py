"""Published-domain qualification must fail closed on missing evidence."""

from __future__ import annotations

import json

import pytest

from api.governance_snapshot import _unpack
from api.published_domain import _verify_projection, read_verified_domain_slice
from api.scope import Scope, scope_attributes
from ontology_discovery.gold_source_provenance import verify_gold_entity_source
from ontology_discovery.publisher import PublicationSafetyError
from tests.test_gold_source_provenance import _arguments
from tests.test_ontology_inventory_coverage import CONNECTION
from tests.test_ontology_source_binding import _local_worker, _produce


def _row(connection="conn-a"):
    source = {
        "id": "/subscriptions/sub-a/providers/test/assignment-a",
        "tenantId": "tenant-a",
        "subscriptionId": "sub-a",
        "connectionId": connection,
        "name": "assignment-a",
        "principalId": "principal-a",
    }
    published = {
        "resource_id": source["id"],
        "tenant_id": "tenant-a",
        "subscription_id": "sub-a",
        "entity_type": "RoleAssignment",
        "name": "assignment-a",
        "resource_type": "",
        "location": "",
        "timestamp": "1970-01-01T00:00:00Z",
        "lifecycle_status": "active",
        "payload_json": json.dumps(source),
    }
    return source, published


def _scope():
    return Scope.from_mapping({
        "subscription": ["sub-a"],
        "subscription_connection": ["conn-a"],
    })


def test_projection_checks_exact_payload_and_scope():
    source, published = _row()
    rows = _verify_projection(
        [published], {"entities/RoleAssignment": [source]},
        ("RoleAssignment",), _scope(), "tenant-a", "sub-a",
    )
    assert rows == [published]

    changed = {**published, "payload_json": json.dumps({**source, "principalId": "other"})}
    with pytest.raises(ValueError, match="payload"):
        _verify_projection(
            [changed], {"entities/RoleAssignment": [source]},
            ("RoleAssignment",), _scope(), "tenant-a", "sub-a",
        )
    with pytest.raises(ValueError, match="membership"):
        _verify_projection(
            [], {"entities/RoleAssignment": [source]},
            ("RoleAssignment",), _scope(), "tenant-a", "sub-a",
        )


def test_projection_rejects_missing_or_foreign_connection_and_empty_family():
    source, published = _row()
    del source["connectionId"]
    published["payload_json"] = json.dumps(source)
    with pytest.raises(ValueError, match="scope attributes"):
        _verify_projection(
            [published], {"entities/RoleAssignment": [source]},
            ("RoleAssignment",), _scope(), "tenant-a", "sub-a",
        )
    source, published = _row("conn-b")
    with pytest.raises(ValueError, match="connection scope"):
        _verify_projection(
            [published], {"entities/RoleAssignment": [source]},
            ("RoleAssignment",), _scope(), "tenant-a", "sub-a",
        )
    with pytest.raises(ValueError, match="empty source"):
        _verify_projection(
            [], {"entities/RoleAssignment": []},
            ("RoleAssignment",), _scope(), "tenant-a", "sub-a",
        )
    source, published = _row()
    with pytest.raises(ValueError, match="ambiguous"):
        _verify_projection(
            [published, published], {"entities/RoleAssignment": [source]},
            ("RoleAssignment",), _scope(), "tenant-a", "sub-a",
        )
    source["environment"] = "development"
    published["payload_json"] = json.dumps(source)
    with pytest.raises(ValueError, match="no scoped rows"):
        _verify_projection(
            [published], {"entities/RoleAssignment": [source]},
            ("RoleAssignment",),
            _scope().with_dimension("environment", ["production"]),
            "tenant-a", "sub-a",
        )


def test_scope_is_required_before_any_publication_read(monkeypatch):
    import api.published_domain as domain

    monkeypatch.setattr(
        domain, "verify_gold_entity_source", lambda **_: pytest.fail("unexpected read")
    )
    with pytest.raises(PublicationSafetyError, match="domain_scope"):
        read_verified_domain_slice(
            scope=Scope.unrestricted(),
            entity_types=("RoleAssignment",),
            connection_id="conn-a",
        )


def test_real_publication_rejects_unqualified_empty_domain(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(now=clock[0])["succeeded"] == 1
    arguments = _arguments(
        reader=materializer.reader,
        publication=publication,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
    )
    scope = Scope.from_mapping({
        "subscription": [CONNECTION.subscription_id],
        "subscription_connection": [CONNECTION.connection_id],
    })
    with pytest.raises(PublicationSafetyError, match="domain_projection_unverified"):
        read_verified_domain_slice(
            scope=scope, entity_types=("RoleAssignment",), **arguments
        )
    proof = verify_gold_entity_source(**arguments)
    advisors = [
        row for row in proof.snapshot.rows()
        if row.get("entity_type") == "AdvisorRecommendation"
    ]
    assert advisors
    assert scope_attributes(_unpack(advisors[0]))["subscription_connection"] == (
        CONNECTION.connection_id
    )
    result = read_verified_domain_slice(
        scope=scope, entity_types=("AdvisorRecommendation",), **arguments
    )
    assert result.generation_id == proof.snapshot.generation_id
    assert result.rows() == advisors
    result.rows()[0]["resource_id"] = "changed"
    assert result.rows() == advisors
