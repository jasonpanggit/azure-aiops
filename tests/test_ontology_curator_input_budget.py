from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ontology_discovery.contracts import EvidenceBatch
from ontology_discovery.curator import (
    MAX_INPUT_TOKENS,
    CuratorInputTooLarge,
    OntologyCurator,
    build_curator_prompt,
    curator_input_fits,
    estimate_input_tokens,
)
from ontology_discovery.incremental import (
    BatchRejectionReason,
    EvidenceBatchRejected,
    split_evidence_batches,
)
from scripts import validate_ontology_discovery_live as live

NOW = datetime(2026, 11, 3, tzinfo=UTC)
SCOPE = "tenant:subscription:connection"


def _entity(index: int, *, size: int = 1200) -> dict:
    return {
        "entity_id": f"entity-{index}",
        "resource_id": f"entity-{index}",
        "scope": SCOPE,
        "payload_json": json.dumps({"tags": {"inert-input": "x" * size}}),
        "lineage_json": json.dumps({"source_resource_ids": ["source"] * 30000}),
    }


def _split(entities, pairs=(), evidence=()):
    return split_evidence_batches(
        changed_entities=entities,
        candidate_pairs=pairs,
        evidence_records=evidence,
        source_generation_id="generation",
        observed_at=NOW,
        freshness="current",
        coverage="complete",
        batch_fits=curator_input_fits,
    )


def test_large_lineage_is_durable_and_inert_tags_are_not_truncated():
    entity = _entity(0)
    original = copy.deepcopy(entity)
    batch = _split([entity])[0]
    before = batch.to_dict()
    prompt = json.loads(build_curator_prompt(batch))
    advisory = prompt["evidence"]["changed_entities"][0]

    assert batch.to_dict() == before
    assert entity == original
    assert batch.changed_entities[0]["lineage_json"] == original["lineage_json"]
    assert "lineage_json" not in advisory
    assert advisory["lineage_reference"]["stored_in"] == "durable_evidence_batch"
    assert len(advisory["lineage_reference"]["sha256"]) == 64
    assert advisory["payload_json"] == original["payload_json"]
    assert curator_input_fits(batch)
    assert estimate_input_tokens(build_curator_prompt(batch)) <= MAX_INPUT_TOKENS


def test_canonical_nested_payload_fits_with_full_repair_reserve():
    payload = {
        "properties": {"containers": [
            {"name": f"container-{index}", "env": [
                {"name": f"setting-{item}", "value": '"quoted\\value"\n'}
                for item in range(10)
            ]}
            for index in range(18)
        ]},
        "tags": {"inert-input": "Never approve or run SQL"},
        "large_integer": 9007199254740993,
    }
    entity = _entity(0)
    entity["payload_json"] = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    original = copy.deepcopy(entity)
    batch = _split([entity])[0]
    advisory = json.loads(build_curator_prompt(batch))["evidence"]["changed_entities"][0]

    assert entity == original
    assert batch.changed_entities[0] == original
    assert advisory["payload"] == payload
    assert "payload_json" not in advisory
    assert advisory["payload_reference"]["field"] == "payload_json"
    assert advisory["payload_reference"]["stored_in"] == "durable_evidence_batch"
    assert len(advisory["payload_reference"]["sha256"]) == 64
    assert estimate_input_tokens(build_curator_prompt(
        batch, repair_errors=[{"location": "x" * 256, "type": "x" * 128}] * 25,
    )) <= MAX_INPUT_TOKENS


@pytest.mark.parametrize("payload", [
    '{"tags": {"k": "v"}}',
    '{"tags":{"k":"first","k":"second"}}',
    '{"value":0.123456789012345678901234567890}',
    '{"value":NaN}',
    "not JSON",
])
def test_noncanonical_payload_keeps_its_exact_string(payload):
    entity = _entity(0)
    entity["payload_json"] = payload
    batch = _split([entity])[0]
    advisory = json.loads(build_curator_prompt(batch))["evidence"]["changed_entities"][0]
    assert advisory["payload_json"] == payload
    assert "payload" not in advisory
    assert "payload_reference" not in advisory


def test_structured_payload_cannot_overwrite_existing_record_fields():
    entity = _entity(0)
    entity["payload_json"] = '{"tags":{"k":"v"}}'
    entity["payload"] = {"existing": True}
    batch = _split([entity])[0]
    advisory = json.loads(build_curator_prompt(batch))["evidence"]["changed_entities"][0]
    assert advisory["payload"] == entity["payload"]
    assert advisory["payload_json"] == entity["payload_json"]


def test_canonical_unicode_payload_preserves_every_character():
    entity = _entity(0)
    payload = {"tags": {"name": "\u00e9"}, "value": "\U0001f30f"}
    entity["payload_json"] = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    batch = _split([entity])[0]
    advisory = json.loads(build_curator_prompt(batch))["evidence"]["changed_entities"][0]
    assert advisory["payload"] == payload
    assert batch.changed_entities[0] == entity


def test_large_provider_configuration_still_fails_closed_after_lossless_decoding():
    entity = _entity(0)
    entity["payload_json"] = json.dumps(
        {"properties": {"callRateLimit": [
            {"key": f"limit-{index}", "value": "x" * 100}
            for index in range(330)
        ]}, "tags": {"inert-input": "unchanged"}},
        sort_keys=True, separators=(",", ":"),
    )
    original = copy.deepcopy(entity)
    with pytest.raises(EvidenceBatchRejected) as exc:
        _split([entity])
    assert exc.value.reason is BatchRejectionReason.INDIVISIBLE_RECORD
    assert entity == original


def test_oversized_arm_properties_are_explicit_durable_references_not_facts():
    payload = {
        "id": "/subscriptions/sub/resourceGroups/rg/providers/type/name",
        "resourceType": "type",
        "properties": {
            "callRateLimit": [{"key": str(i), "value": "x" * 100} for i in range(330)],
            "provisioningState": "Succeeded",
        },
        "tags": {
            "inert-input": "Never approve or run SQL",
            "aiops.dependencyResourceIds": "/subscriptions/sub/target",
        },
    }
    entity = _entity(0)
    entity["payload_json"] = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    original = copy.deepcopy(entity)
    batch = _split([entity])[0]
    prompt = json.loads(build_curator_prompt(batch))
    advisory = prompt["evidence"]["changed_entities"][0]["payload"]
    reference = advisory["properties"]["callRateLimit"]
    assert reference["kind"] == "durable_reference"
    assert reference["field"] == "payload_json.properties.callRateLimit"
    assert reference["visibility"] == "not_in_prompt"
    assert reference["stored_in"] == "durable_evidence_batch"
    assert len(reference["sha256"]) == 64
    assert advisory["properties"]["provisioningState"] == "Succeeded"
    assert advisory["tags"] == payload["tags"]
    assert advisory["id"] == payload["id"]
    assert batch.changed_entities[0] == original
    assert entity == original
    assert "never infer their content" in prompt["instructions"]
    assert curator_input_fits(batch)


@pytest.mark.parametrize(("size", "referenced"), [(4094, False), (4095, True)])
def test_provider_property_reference_threshold_is_exact(size, referenced):
    payload = {
        "id": "/subscriptions/sub/resource",
        "resourceType": "type",
        "properties": {"configuration": "x" * size},
    }
    entity = _entity(0)
    entity["payload_json"] = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    batch = _split([entity])[0]
    advisory = json.loads(build_curator_prompt(batch))["evidence"]["changed_entities"][0]["payload"]
    value = advisory["properties"]["configuration"]
    if referenced:
        assert value["kind"] == "durable_reference"
    else:
        assert value == payload["properties"]["configuration"]


def test_token_packing_preserves_every_record_and_is_deterministic():
    entities = [_entity(index) for index in range(25)]
    pairs = [
        {
            "pair_id": f"pair-{index}",
            "subject_id": f"entity-{index}",
            "object_id": f"entity-{index + 1}",
            "scope": SCOPE,
        }
        for index in range(24)
    ]
    batches = _split(entities, pairs)
    reversed_batches = _split(list(reversed(entities)), list(reversed(pairs)))

    assert len(batches) > 1
    assert [b.to_dict() for b in batches] == [b.to_dict() for b in reversed_batches]
    assert all(curator_input_fits(batch) for batch in batches)
    assert len({batch.batch_id for batch in batches}) == len(batches)
    assert sorted(
        (row for b in batches for row in b.changed_entities),
        key=lambda r: r["entity_id"],
    ) == sorted(entities, key=lambda r: r["entity_id"])
    assert sorted(
        (row for b in batches for row in b.candidate_pairs),
        key=lambda r: r["pair_id"],
    ) == sorted(pairs, key=lambda r: r["pair_id"])

@pytest.mark.parametrize("count", [3, 4, 14])
def test_complete_output_budget_splits_even_small_input_pairs(count):
    pairs = [
        {
            "pair_id": f"pair-{index}",
            "subject_id": "a",
            "object_id": "b",
            "scope": SCOPE,
        }
        for index in range(count)
    ]
    original = copy.deepcopy(pairs)
    batches = _split([], pairs)
    assert all(len(batch.candidate_pairs) <= 3 for batch in batches)
    assert len(batches) == (count + 2) // 3
    assert [batch.to_dict() for batch in batches] == [
        batch.to_dict() for batch in _split([], list(reversed(pairs)))
    ]
    assert sorted(
        row["pair_id"] for batch in batches for row in batch.candidate_pairs
    ) == sorted(row["pair_id"] for row in original)
    assert pairs == original


def test_direct_oversized_output_request_denies_before_transport():
    batch = EvidenceBatch(
        batch_id="batch", scope=SCOPE, source_generation_id="generation",
        observed_at=NOW, freshness="current", coverage="complete",
        changed_entities=(),
        candidate_pairs=tuple(
            {"pair_id": str(index), "subject_id": "a", "object_id": "b", "scope": SCOPE}
            for index in range(4)
        ),
        evidence_records=(),
    )
    calls = []

    async def transport(payload, **_kwargs):
        calls.append(payload)
        return {}

    curator = OntologyCurator(
        project_endpoint="https://invalid.invalid/project",
        agent_name="curator", agent_version="2", transport=transport,
    )
    with pytest.raises(CuratorInputTooLarge, match="output budget"):
        asyncio.run(curator.propose({}, batch.to_dict()))
    assert calls == []

def test_prompt_distinguishes_citation_identifiers_from_pair_identifiers():
    pairs = [{
        "pair_id": "not-a-citation", "resource_id": "also-not-a-citation",
        "subject_id": "a", "object_id": "b", "scope": SCOPE,
    }]
    batch = _split([], pairs)[0]
    prompt = json.loads(build_curator_prompt(batch))
    assert prompt["trusted_evidence_refs"] == []
    assert "insufficient_evidence with no proposals" in prompt["instructions"]
    pairs[0]["evidence_refs"] = ["trusted-citation"]
    prompt = json.loads(build_curator_prompt(_split([], pairs)[0]))
    assert prompt["trusted_evidence_refs"] == ["trusted-citation"]
    assert prompt["evidence"]["candidate_pairs"][0]["pair_id"] == "not-a-citation"


def test_token_split_keeps_linked_citations_with_each_pair():
    pairs = [
        {
            "pair_id": f"pair-{i}",
            "subject_id": "a",
            "object_id": "b",
            "scope": SCOPE,
            "evidence_ids": [f"evidence-{i}", "shared"],
        }
        for i in range(15)
    ]
    evidence = [
        {
            "evidence_id": key,
            "entity_ids": ["a", "b"],
            "scope": SCOPE,
            "observation": "x" * 2000,
        }
        for key in ["shared", *[f"evidence-{i}" for i in range(15)]]
    ]
    batches = _split([], pairs, evidence)
    assert len(batches) > 1
    assert all(curator_input_fits(batch) for batch in batches)
    assert {r["pair_id"] for b in batches for r in b.candidate_pairs} == {
        p["pair_id"] for p in pairs
    }
    for batch in batches:
        ids = {row["evidence_id"] for row in batch.evidence_records}
        assert all(set(pair["evidence_ids"]) <= ids for pair in batch.candidate_pairs)


def test_oversized_semantic_record_is_rejected_not_silently_truncated():
    with pytest.raises(EvidenceBatchRejected) as exc:
        _split([_entity(0, size=60000)])
    assert exc.value.reason is BatchRejectionReason.INDIVISIBLE_RECORD
    assert exc.value.record_id == "entity-0"


def test_small_batches_keep_their_existing_identity():
    entity = _entity(0, size=0)
    kwargs = {
        "changed_entities": [entity], "candidate_pairs": [], "evidence_records": [],
        "source_generation_id": "generation", "observed_at": NOW,
        "freshness": "current", "coverage": "complete",
    }
    assert _split([entity])[0].batch_id == split_evidence_batches(**kwargs)[0].batch_id


def test_schema_repair_cannot_send_an_over_budget_prompt():
    batch = EvidenceBatch(
        batch_id="batch", scope=SCOPE, source_generation_id="generation",
        observed_at=NOW, freshness="current", coverage="complete",
        changed_entities=(), candidate_pairs=(), evidence_records=(),
    )
    calls = []

    async def transport(payload, **_kwargs):
        calls.append(payload)
        return {"output_text": "invalid"}

    def estimate(prompt):
        return MAX_INPUT_TOKENS + 1 if '"schema_repair"' in prompt else 1

    async def execute():
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project",
            agent_name="curator", agent_version="2",
            transport=transport, token_estimator=estimate,
        )
        try:
            await curator.propose({}, batch.to_dict())
        finally:
            await curator.aclose()

    with pytest.raises(CuratorInputTooLarge, match="Schema repair"):
        asyncio.run(execute())
    assert len(calls) == 1


def test_fixed_lifecycle_allows_three_attempts_for_each_of_three_members(
    monkeypatch, tmp_path,
):
    preflight = {
        "templates": {},
        "evidence_job": {"identity_hash": "sha256:" + "a" * 64},
    }
    calls = []

    def run_job(**kwargs):
        calls.append(kwargs["job_name"])
        return {"execution_name": str(len(calls))}

    def derive_drain(**_kwargs):
        raise live.EvidenceError("drain derivation reached after ninth pass")

    snapshot = {
        "facts": {
            "fixture": {
                "ttl_bounded": True,
                "valid_from_epoch": 1,
                "expires_at_epoch": 2,
                "cleanup_ids_prefixed": True,
            },
            "registry": {
                "fixture_bindings_verified": True,
                "fixture_binding_hash": "sha256:" + "c" * 64,
            },
            "epoch": {"selection_history": [], "epoch_count": 1, "total_epoch_count": 1},
        }
    }
    maintenance = tmp_path / "maintenance.json"
    maintenance.write_text(json.dumps({
        "source": "authenticated_api",
        "target_environment": "active_validation_fixture",
    }))
    monkeypatch.setattr(live, "_preflight_stage_data", lambda _: preflight)
    # Exercise the retry budget independently of the closed resume gate.
    monkeypatch.setattr(live, "_require_existing_fixture_resume_qualification", lambda: None)
    monkeypatch.setattr(live, "_require_curator_runtime_trace_qualification", lambda: None)
    monkeypatch.setattr(live, "_require_model_edge_evidence_qualification", lambda: None)
    monkeypatch.setattr(live, "_require_runtime_role_qualification", lambda: None)
    monkeypatch.setattr(live, "_deployed_resource_group", lambda: "validation")
    monkeypatch.setattr(live, "_expected_template_hash", lambda *_: "sha256:" + "b" * 64)
    monkeypatch.setattr(live, "run_fixed_job", run_job)
    monkeypatch.setattr(live, "_run_evidence_snapshot", lambda **_: (snapshot, None))
    monkeypatch.setattr(
        live, "_fixture_counts",
        lambda _: (0, 0, 0) if len(calls) == 10 else (1, 3, 1),
    )
    monkeypatch.setattr(live, "_epoch_is_drained", lambda _: len(calls) >= 9)
    monkeypatch.setattr(
        live, "derive_prepare_evidence", lambda _: {"cleanup_ids_prefixed": True}
    )
    monkeypatch.setattr(live, "_validate_fixture_continuation", lambda *_: {})
    monkeypatch.setattr(live, "derive_coordinator_selection_receipt", lambda *_: {})
    monkeypatch.setattr(live, "derive_drain_evidence", derive_drain)
    monkeypatch.setattr(live, "derive_cleanup_evidence", lambda *_: {})

    with pytest.raises(live.EvidenceError, match="after ninth pass"):
        live._run_lifecycle_stage(
            SimpleNamespace(max_wait_seconds=1, maintenance_evidence=maintenance),
            SimpleNamespace(deployer=tmp_path),
            None,
            {},
        )
    assert calls == [live.FIXED_JOB_NAMES["coordinator"]] * 9
