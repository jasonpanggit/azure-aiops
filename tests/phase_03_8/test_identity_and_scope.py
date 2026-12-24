"""Identity-authority and effective-scope contracts for Phase 03.8 (FIQ-02, LO-02).

Two kinds of test live here, and the split is deliberate:

* GREEN today -- invariants of code that already exists and that Phase 03.8 must
  preserve (``InventoryReadPort`` refuses an unscoped call, ``Principal`` carries
  no credential, ``Scope`` semantics).  They guard against regression.
* RED by design -- atomic admission of a provider result.  They use the
  ``native_result`` fixture from ``conftest.py``, so they fail with
  "Phase 03.8 production interface missing" until Plans 05-06 deliver
  ``operations.native_result``.  They never fail from an import error or a
  fixture typo; collection always succeeds.

Seam names for ``admit_native_result`` match Plan 01's tracer
(``test_native_result.py``) and may be refined by Plan 05/06 together.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from api.rbac import Principal
from api.scope import Scope
from fabric import data_agent_mcp_client as data_agent_client
from intelligence.inventory.read_port import InventoryReadPort

NOW = datetime(2026, 9, 24, 8, 5, tzinfo=UTC)

CREDENTIAL_FIELD_FRAGMENTS = ("token", "secret", "password", "credential", "authorization", "bearer")


def _admit(native_result: Any, fakes: Any, raw: Any, **overrides: Any) -> Any:
    kwargs: dict[str, Any] = {
        "expected_source": fakes.NATIVE_SOURCE,
        "operation": "topology",
        "scope": object(),
        "scope_fingerprint": fakes.SCOPE_FINGERPRINT,
        "inventory": fakes.FakeInventory(),
        "now": NOW,
        "max_age_seconds": 3600,
    }
    kwargs.update(overrides)
    return native_result.admit_native_result(raw, **kwargs)


def _with_extra_fact(fakes: Any, **fact_overrides: Any) -> dict[str, Any]:
    payload = fakes.native_topology_payload()
    payload["facts"].append({**payload["facts"][0], "fact_id": "fact-2", **fact_overrides})
    return payload


# --------------------------------------------------------------------------- #
# GREEN: preserved authority boundaries in existing code
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad_scope", [None, "subscription:sub-a", {"subscription": ["sub-a"]}, object()])
def test_inventory_read_port_refuses_an_unscoped_or_client_supplied_scope(bad_scope: Any) -> None:
    """InventoryReadPort remains the sole identity authority and needs a server-derived scope."""

    port = InventoryReadPort(service=object())

    with pytest.raises(TypeError):
        port.get_resource(bad_scope, "/subscriptions/sub-a/resourceGroups/rg-a")


def test_principal_model_carries_no_credential_field() -> None:
    """Principal stays token-free; delegation never rides on it (PATTERNS: preserve-only)."""

    names = {field.name.casefold() for field in dataclasses.fields(Principal)}

    assert names, "Principal must remain a dataclass"
    for name in names:
        assert not any(fragment in name for fragment in CREDENTIAL_FIELD_FRAGMENTS), name
    principal = Principal(subject="user-1")
    assert not any(
        fragment in repr(principal).casefold() for fragment in ("bearer", "access_token")
    )


def test_scope_distinguishes_restricted_from_unrestricted() -> None:
    """Source-level isolation depends on telling a restricted scope from an open one."""

    open_scope = Scope.unrestricted()
    restricted = open_scope.with_dimension("subscription", ["sub-a"])

    assert open_scope.is_unrestricted() is True
    assert restricted.is_unrestricted() is False
    assert restricted.matches({"subscription": "sub-a"}) is True
    assert restricted.matches({"subscription": "sub-b"}) is False
    # Unknown attribute never matches a constrained dimension (fail closed).
    assert restricted.matches({}) is False


def test_inventory_fake_resolves_case_insensitively_and_denies_unknown(fakes: Any) -> None:
    """The shared fake honours the InventoryReadPort contract the RED tests rely on."""

    inventory = fakes.FakeInventory()

    assert inventory.get_resource(object(), fakes.SEED_ID.upper()) == {"resource_id": fakes.SEED_ID}
    assert inventory.get_resource(object(), fakes.OUT_OF_SCOPE_ID) is None
    assert [call.casefold() for call in inventory.calls] == [
        fakes.SEED_ID.casefold(),
        fakes.OUT_OF_SCOPE_ID.casefold(),
    ]


# --------------------------------------------------------------------------- #
# GREEN: scope and target boundaries of the EXISTING Data Agent entry point
# --------------------------------------------------------------------------- #

_WORKSPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_AGENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_TOOL = "DataAgent_AI_Ops_Data_Agent"


class _CountingDelegation:
    def __init__(self) -> None:
        self.calls = 0

    async def get_fabric_token(self) -> str:
        self.calls += 1
        return "synthetic-delegated-token-0123456789"


def _guarded_query(delegation: _CountingDelegation, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "workspace_id": _WORKSPACE,
        "data_agent_id": _AGENT,
        "tool_name": _TOOL,
        "question": "What changed?",
        "delegation": delegation,
        "effective_scope": Scope.unrestricted(),
        "before_network": lambda: False,  # nothing in these tests may reach the network
    }
    arguments.update(overrides)
    return data_agent_client.query_data_agent(**arguments)


@pytest.mark.parametrize(
    "dimension",
    [("subscription", ["sub-a"]), ("environment", ["prod"]), ("region", ["westeurope"])],
)
def test_data_agent_refuses_any_restricted_effective_scope_before_a_token_is_requested(
    dimension: tuple[str, list[str]],
) -> None:
    """Source-level scope isolation is unproven, so only an unrestricted scope may proceed."""

    delegation = _CountingDelegation()
    restricted = Scope.unrestricted().with_dimension(*dimension)

    with pytest.raises(data_agent_client.DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(_guarded_query(delegation, effective_scope=restricted))

    assert delegation.calls == 0


@pytest.mark.parametrize("bad_scope", [None, "subscription:sub-a", {"subscription": ["sub-a"]}, object()])
def test_data_agent_refuses_a_client_supplied_scope_object(bad_scope: Any) -> None:
    delegation = _CountingDelegation()

    with pytest.raises(data_agent_client.DataAgentMcpUnavailable):
        asyncio.run(_guarded_query(delegation, effective_scope=bad_scope))

    assert delegation.calls == 0


def test_data_agent_target_that_conflicts_with_the_setup_binding_is_rejected_before_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The workspace is bound by setup, never chosen by the caller's input."""

    monkeypatch.setenv("FABRIC_WORKSPACE_ID", "cccccccc-cccc-4ccc-8ccc-cccccccccccc")
    delegation = _CountingDelegation()

    with pytest.raises(data_agent_client.DataAgentMcpUnavailable, match="target"):
        asyncio.run(_guarded_query(delegation))

    assert delegation.calls == 0


# --------------------------------------------------------------------------- #
# RED: one unauthorized or dangling element rejects the WHOLE result
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda p, f: p["facts"][0].update(subject_id=f.OUT_OF_SCOPE_ID), id="subject-out-of-scope"),
        pytest.param(lambda p, f: p["facts"][0].update(object_id=f.OUT_OF_SCOPE_ID), id="object-out-of-scope"),
        pytest.param(lambda p, f: p["citations"][0].update(entity_id=f.OUT_OF_SCOPE_ID), id="citation-entity-out-of-scope"),
        pytest.param(
            lambda p, f: p["facts"][0].update(object_id=f.SEED_ID + "/subnets/dangling"),
            id="dangling-endpoint",
        ),
        pytest.param(
            lambda p, f: p["warnings"].append(f"diagnostic names {f.OUT_OF_SCOPE_ID}"),
            id="diagnostic-names-out-of-scope-resource",
        ),
        pytest.param(
            lambda p, f: p["facts"][0].update(summary=f"{f.OUT_OF_SCOPE_ID} peers with vnet-a"),
            id="summary-leaks-out-of-scope-resource",
        ),
    ],
)
def test_one_unauthorized_or_dangling_element_rejects_the_whole_result(
    native_result: Any, fakes: Any, mutate: Any
) -> None:
    payload = fakes.native_topology_payload()
    mutate(payload, fakes)

    outcome = _admit(native_result, fakes, payload)

    assert outcome.outcome in {"denied", "malformed"}
    assert outcome.result is None, "no fact, citation or aggregate may survive a failed admission"


def test_in_scope_facts_are_not_retained_beside_a_rejected_one(native_result: Any, fakes: Any) -> None:
    payload = _with_extra_fact(fakes, object_id=fakes.OUT_OF_SCOPE_ID)

    outcome = _admit(native_result, fakes, payload)

    assert outcome.outcome == "denied"
    assert outcome.result is None


def test_scope_fingerprint_must_match_the_scope_derived_before_the_call(
    native_result: Any, fakes: Any
) -> None:
    outcome = _admit(
        native_result,
        fakes,
        fakes.native_topology_payload(scope_fingerprint="a-different-fingerprint-01"),
    )

    assert outcome.outcome == "denied"
    assert outcome.result is None


def test_inventory_is_checked_after_the_call_for_every_endpoint_and_citation(
    native_result: Any, fakes: Any
) -> None:
    inventory = fakes.FakeInventory()

    outcome = _admit(native_result, fakes, fakes.native_topology_payload(), inventory=inventory)

    assert outcome.outcome == "ok"
    resolved = {call.casefold() for call in inventory.calls}
    assert fakes.SEED_ID.casefold() in resolved
    assert fakes.PEER_ID.casefold() in resolved


def test_provider_result_cannot_override_inventory_identity(native_result: Any, fakes: Any) -> None:
    """Native identity text never replaces the canonical inventory ID (identity_authority=False)."""

    inventory = fakes.FakeInventory()
    payload = fakes.native_topology_payload()
    payload["facts"][0]["subject_id"] = fakes.SEED_ID.upper()  # case variation of a known resource

    outcome = _admit(native_result, fakes, payload, inventory=inventory)

    assert outcome.outcome == "ok"
    assert outcome.result is not None
    assert outcome.result.identity_authority is False
    assert outcome.result.facts[0].subject_id == fakes.SEED_ID  # canonical inventory casing wins


# --------------------------------------------------------------------------- #
# RED: generation pinning, freshness, citation replay
# --------------------------------------------------------------------------- #


def test_mixed_generations_are_rejected_not_blended(native_result: Any, fakes: Any) -> None:
    payload = fakes.native_topology_payload()
    payload["citations"][0]["source_ref"] = "ontology://relationship/rel-1?generation=ontology-gen-6"

    outcome = _admit(native_result, fakes, payload, expected_ontology_generation="ontology-gen-7")

    assert outcome.outcome in {"conflicting", "stale", "malformed"}
    assert outcome.result is None


def test_result_generation_must_equal_the_pinned_generation(native_result: Any, fakes: Any) -> None:
    outcome = _admit(
        native_result,
        fakes,
        fakes.native_topology_payload(ontology_generation="ontology-gen-8"),
        expected_ontology_generation="ontology-gen-7",
    )

    assert outcome.outcome in {"conflicting", "stale"}
    assert outcome.result is None


def test_cache_key_is_bound_to_scope_and_generation(native_result: Any, fakes: Any) -> None:
    """Two callers with different scope fingerprints must never share a cache entry."""

    interface = inspect.getmembers(native_result, callable)
    key_builders = [obj for name, obj in interface if "cache_key" in name]
    assert key_builders, "operations.native_result must expose a scope/generation-bound cache key"
    build = key_builders[0]
    base = build(
        scope_fingerprint=fakes.SCOPE_FINGERPRINT,
        ontology_generation="ontology-gen-7",
        operation="topology",
        subject_id=fakes.SEED_ID,
    )
    other_scope = build(
        scope_fingerprint="another-scope-fingerprint",
        ontology_generation="ontology-gen-7",
        operation="topology",
        subject_id=fakes.SEED_ID,
    )
    other_generation = build(
        scope_fingerprint=fakes.SCOPE_FINGERPRINT,
        ontology_generation="ontology-gen-8",
        operation="topology",
        subject_id=fakes.SEED_ID,
    )
    assert len({base, other_scope, other_generation}) == 3


def test_stale_observation_time_is_rejected_even_when_retrieved_now(native_result: Any, fakes: Any) -> None:
    old = (NOW - timedelta(days=3)).isoformat()
    payload = fakes.native_topology_payload(observed_at=old)
    payload["citations"][0]["observed_at"] = old

    outcome = _admit(native_result, fakes, payload)

    assert outcome.outcome == "stale"
    assert outcome.result is None


def test_citation_replay_must_resolve_to_the_exact_claim(native_result: Any, fakes: Any) -> None:
    """A citation that points at a different entity than the fact it supports fails admission."""

    payload = fakes.native_topology_payload()
    payload["citations"][0]["entity_id"] = fakes.PEER_ID.replace("vnet-b", "vnet-elsewhere")

    outcome = _admit(native_result, fakes, payload)

    assert outcome.outcome in {"denied", "malformed"}
    assert outcome.result is None


def test_ok_result_fabricates_no_citation_when_empty(native_result: Any, fakes: Any) -> None:
    payload = fakes.native_topology_payload(status="empty", facts=[], citations=[])

    outcome = _admit(native_result, fakes, payload)

    assert outcome.outcome == "empty"
    assert outcome.result is None or not outcome.result.citations
