"""Rollout, kill-switch and telemetry-boundary contracts (FIQ-04, LO-04, T-038-01).

Closed stage vocabulary ``off < shadow < canary1 < canary2 < enabled`` with an
independent kill switch that beats every stage.  ``off`` and ``kill`` must make
ZERO calls at the provider boundary (native Fabric IQ and Data Agent) and ZERO
calls at the display boundary (native evidence shown to an operator); both are
observed with spies, never inferred.

Ordering that these tests encode (03.8-VALIDATION rules 6, 9, 12, 14)
    rollout policy and telemetry exist BEFORE orchestration integration; the
    image-deploy saved plan and the Shadow-activation saved plan are two distinct
    paths; ``start.json`` is a non-authoritative observation report
    (``authority=false``), never activation authority; each 7/14-day stage is
    deploy/start -> external wait -> resume validation, so nothing here waits or
    ages evidence.

GREEN today
    Existing defaults the phase must preserve (Fabric IQ switched off in
    Settings, the Phase 11 closed rollout vocabulary analog, no token
    variables) and the Plan 01 registry's distinct saved-plan and report-only
    semantics.
RED by design
    * ``operations.native_rollout`` (``NativeRolloutStage``, ``NativeRolloutArtifact``,
      ``NativeRolloutDecision``, ``evaluate_native_rollout``) does not exist -- Plan 09.
    * ``test_terraform_*`` fail on a real assertion: ``variables.tf`` has no Phase
      03.8 stage vocabulary or kill-switch variable yet -- Plan 09.
    Names/signatures are proposals; behaviours are the contract.  Nothing here
    touches Azure, Terraform state or a cloud endpoint.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from api.scope import Scope
from intelligence.governance.settings import FABRIC_IQ_SWITCH_KEYS, default_settings
from operations.tools import call_tool
from scripts import validate_native_fabric_live as validator

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = validator.load_registry()
STAGES = ("off", "shadow", "canary1", "canary2", "enabled")
RATE_CAPS = {"off": 0.0, "shadow": 0.05, "canary1": 0.01, "canary2": 0.05}
USE_CASES = ("topology", "policy")
VARIABLES_TF = ROOT / "infra" / "terraform" / "variables.tf"
CONTAINER_APPS_TF = ROOT / "infra" / "terraform" / "container_apps.tf"


class Spy:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        self.calls += 1
        return {"displayed": True}


# --------------------------------------------------------------------------- #
# GREEN: preserved defaults and the registry's rollout semantics
# --------------------------------------------------------------------------- #


def test_fabric_iq_switches_stay_default_off() -> None:
    agent_policy = default_settings()["agent_policy"]
    assert not any(agent_policy[key] for key in FABRIC_IQ_SWITCH_KEYS)
    terraform = VARIABLES_TF.read_text(encoding="utf-8") + CONTAINER_APPS_TF.read_text(encoding="utf-8")
    assert "enable_fabric_iq" not in terraform
    assert "AIOPS_ENABLE_FABRIC_IQ" not in terraform


def test_phase_11_rollout_analog_is_a_closed_vocabulary_with_a_bounded_canary() -> None:
    text = VARIABLES_TF.read_text(encoding="utf-8") + CONTAINER_APPS_TF.read_text(encoding="utf-8")
    assert re.search(r'contains\(\s*\["compatibility", "shadow", "canary", "default"\]', text)
    assert "copilot_canary_percentage >= 1" in text and "copilot_canary_percentage <= 10" in text
    # Rollback restores the prior mode without rewriting threads or ledgers.
    assert 'copilot_rollback_mode = "compatibility"' in text


def test_terraform_carries_no_delegated_token_or_authorization_variable() -> None:
    text = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "infra" / "terraform").glob("*.tf"))
    assert not re.search(r'variable\s+"[^"]*(delegated_token|bearer|authorization)[^"]*"', text, re.IGNORECASE)


def test_image_deploy_and_shadow_activation_use_two_distinct_saved_plan_paths_and_scopes() -> None:
    schema = REGISTRY["schemas"]["fabric-iq-cloud-plan.v1"]
    paths = {Path(p).name for p in schema["paths"]}
    assert {"shadow-image-01.plan.json", "shadow-activation-01.plan.json"} <= paths
    kinds = REGISTRY["scope_action_kinds"]
    assert not set(kinds["image-only"]) & set(kinds["activation-only"])
    assert kinds["image-only"] == ["image"]
    assert set(kinds["activation-only"]) == {"stage", "interlock"}


def test_image_plan_producer_differs_from_activation_plan_producer() -> None:
    schema = REGISTRY["schemas"]["fabric-iq-cloud-plan.v1"]
    producers = dict(zip((Path(p).name for p in schema["paths"]), schema["producers"], strict=True))
    assert producers["shadow-image-01.plan.json"] == "plan-11"
    assert producers["shadow-activation-01.plan.json"] == "plan-37"


def test_local_start_report_is_non_authoritative_observation_only() -> None:
    fields = REGISTRY["schemas"]["fabric-iq-stage-start-report.v1"]["fields"]
    assert fields["authority"] == "false"
    assert fields["observation_only"] == "true"
    assert fields["display_enabled"] == "false"
    assert fields["off_kill_zero_native_calls"] == "true"
    assert fields["real_operation_child_spans"] == "true"
    verb = REGISTRY["verbs"]["stage-start"]
    assert "--require-authority-false" in verb["mandatory_switches"]
    assert "--require-report-only" in verb["mandatory_switches"]


def test_stage_reports_use_distinct_versioned_paths_per_stage() -> None:
    finals = REGISTRY["stage_final_paths"]
    assert set(finals) == {"shadow", "canary1", "canary2"}
    assert len(set(finals.values())) == 3
    assert all(re.search(r"-01/final\.json$", path) for path in finals.values())


def test_rollback_rehearsal_requires_two_independent_zero_call_windows_and_preserved_history() -> None:
    fields = REGISTRY["schemas"]["fabric-iq-rollback-report.v1"]["fields"]
    assert fields["windows"]["min"] >= 2
    assert fields["final_stage"] == "const:off"
    assert fields["preserved_artifacts"] == "ref:hash_map"


def test_cloud_plan_stage_enum_is_the_closed_pre_enabled_vocabulary() -> None:
    stage = REGISTRY["schemas"]["fabric-iq-cloud-plan.v1"]["fields"]["stage"]
    assert stage == "enum:off|shadow|canary1|canary2"


# --------------------------------------------------------------------------- #
# RED (real assertion): Terraform stage vocabulary and kill switch (Plan 09)
# --------------------------------------------------------------------------- #


AWAITING_PLAN_09 = pytest.mark.xfail(
    strict=True,
    reason=(
        "Plan 09 has not yet added the Phase 03.8 rollout stage vocabulary / kill switch to "
        "infra/terraform/variables.tf; remove this marker when it does"
    ),
)


@AWAITING_PLAN_09
def test_terraform_defines_the_closed_phase_038_stage_vocabulary() -> None:
    text = VARIABLES_TF.read_text(encoding="utf-8")
    assert re.search(
        r'contains\(\s*\["off",\s*"shadow",\s*"canary1",\s*"canary2",\s*"enabled"\]', text
    ), "Plan 09 must add the closed off/shadow/canary1/canary2/enabled stage variable"


@AWAITING_PLAN_09
def test_terraform_defines_an_independent_kill_switch_variable() -> None:
    text = VARIABLES_TF.read_text(encoding="utf-8")
    assert re.search(r'variable\s+"fabric_iq_[a-z_]*kill[a-z_]*"', text), "Plan 09 must add the kill switch variable"


# --------------------------------------------------------------------------- #
# RED (Plan 09): operations.native_rollout
# --------------------------------------------------------------------------- #


@pytest.fixture
def rollout(fakes: Any) -> Any:
    return fakes.require_interface(
        "operations.native_rollout",
        "NativeRolloutStage",
        "NativeRolloutArtifact",
        "NativeRolloutDecision",
        "evaluate_native_rollout",
    )


def _artifact(rollout: Any, stage: str, **overrides: Any) -> Any:
    values: dict[str, Any] = {
        "stage": stage,
        "rate": RATE_CAPS.get(stage, 1.0),
        "kill_switch": False,
        "allowed_scope_refs": ("scope-allowed-01",),
        "allowed_use_cases": USE_CASES,
        "approval_ref": "approval-ref-01" if stage == "enabled" else None,
    }
    values.update(overrides)
    return rollout.NativeRolloutArtifact(**values)


def _decide(rollout: Any, artifact: Any, key: str = "request-key-0001", **overrides: Any) -> Any:
    values: dict[str, Any] = {"request_key": key, "scope_ref": "scope-allowed-01", "use_case": "topology"}
    values.update(overrides)
    return rollout.evaluate_native_rollout(artifact, **values)


def test_stage_vocabulary_is_exactly_the_closed_set_in_order(rollout: Any) -> None:
    assert tuple(stage.value for stage in rollout.NativeRolloutStage) == STAGES


@pytest.mark.parametrize("stage", ["bogus", "ENABLED", "canary", "", "canary3"])
def test_unknown_stage_is_rejected_and_never_widens_exposure(rollout: Any, stage: str) -> None:
    with pytest.raises(ValueError):
        _artifact(rollout, stage)


@pytest.mark.parametrize(("stage", "cap"), [("canary1", 0.01), ("canary2", 0.05), ("shadow", 0.05)])
def test_rate_above_the_stage_cap_is_rejected(rollout: Any, stage: str, cap: float) -> None:
    with pytest.raises(ValueError):
        _artifact(rollout, stage, rate=cap * 2)


def test_off_stage_decision_calls_nothing_and_displays_nothing(rollout: Any) -> None:
    decision = _decide(rollout, _artifact(rollout, "off"))

    assert (decision.call_native, decision.call_data_agent, decision.display_native) == (False, False, False)


@pytest.mark.parametrize("stage", STAGES)
def test_kill_switch_beats_every_stage(rollout: Any, stage: str) -> None:
    decision = _decide(rollout, _artifact(rollout, stage, kill_switch=True, rate=0.0 if stage != "enabled" else 1.0))

    assert (decision.call_native, decision.call_data_agent, decision.display_native) == (False, False, False)
    assert decision.reason == "killed"


@pytest.mark.parametrize("stage", ["off", "enabled"])
def test_off_and_kill_make_zero_provider_and_zero_display_calls_through_the_tool_boundary(
    rollout: Any, native_iq: Any, fakes: Any, stage: str
) -> None:
    kill = stage == "enabled"
    artifact = _artifact(rollout, stage, kill_switch=kill)
    transport = fakes.FakeNativeTransport()
    data_agent, display = Spy(), Spy()
    context = fakes.make_tool_context(
        native_provider=lambda: native_iq.NativeFabricIQClient(transport=transport, ontology_id=fakes.ONTOLOGY_ID),
    )
    context.fabric_iq_rollout = lambda **kw: _decide(rollout, artifact, **kw)
    context.fabric_iq_data_agent = lambda: data_agent
    context.fabric_iq_display = display

    for index in range(25):
        context.request_key = f"request-key-{index:04d}"
        call_tool("fabric_iq_topology", {"subject": fakes.SEED_ID}, context=context, scope=Scope.unrestricted())

    assert len(transport.requests) == 0, "native provider boundary"
    assert data_agent.calls == 0, "Data Agent provider boundary"
    assert display.calls == 0, "native display boundary"


def test_shadow_never_displays_native_output_even_when_it_calls(rollout: Any) -> None:
    artifact = _artifact(rollout, "shadow", rate=0.05)
    decisions = [_decide(rollout, artifact, key=f"request-key-{i:05d}") for i in range(2000)]

    assert any(d.call_native for d in decisions)
    assert not any(d.display_native for d in decisions)


def test_assignment_is_deterministic_for_a_stable_non_secret_key(rollout: Any) -> None:
    artifact = _artifact(rollout, "canary2", rate=0.05)

    first = [_decide(rollout, artifact, key=f"request-key-{i:05d}").display_native for i in range(500)]
    second = [_decide(rollout, artifact, key=f"request-key-{i:05d}").display_native for i in range(500)]

    assert first == second


@pytest.mark.parametrize(("stage", "rate"), [("shadow", 0.05), ("canary1", 0.01), ("canary2", 0.05)])
def test_observed_exposure_matches_the_declared_rate(rollout: Any, stage: str, rate: float) -> None:
    artifact = _artifact(rollout, stage, rate=rate)
    total = 20_000
    exposed = sum(
        1 for i in range(total) if _decide(rollout, artifact, key=f"request-key-{i:06d}").call_native
    )

    assert exposed / total <= rate * 1.35 + 0.002
    assert exposed > 0


@pytest.mark.parametrize("stage", ["canary1", "canary2", "enabled"])
def test_display_is_restricted_to_named_scopes_and_use_cases(rollout: Any, stage: str) -> None:
    artifact = _artifact(rollout, stage, rate=1.0 if stage == "enabled" else RATE_CAPS[stage])
    other_scope = [_decide(rollout, artifact, key=f"k-{i:05d}", scope_ref="scope-other-99") for i in range(300)]
    other_case = [_decide(rollout, artifact, key=f"k-{i:05d}", use_case="remediation") for i in range(300)]

    assert not any(d.call_native or d.display_native for d in other_scope)
    assert not any(d.call_native or d.display_native for d in other_case)


def test_enabled_requires_an_explicit_approval_reference(rollout: Any) -> None:
    with pytest.raises(ValueError):
        _artifact(rollout, "enabled", approval_ref=None)


def test_assignment_key_must_not_be_a_credential(rollout: Any) -> None:
    artifact = _artifact(rollout, "canary1")

    with pytest.raises(ValueError):
        _decide(rollout, artifact, key="Bearer synthetic-delegated-secret-0123456789")


def test_missing_or_malformed_artifact_fails_closed_to_off(rollout: Any) -> None:
    for bad in (None, {}, "enabled", {"stage": "enabled"}):
        decision = rollout.evaluate_native_rollout(
            bad, request_key="request-key-0001", scope_ref="scope-allowed-01", use_case="topology"
        )
        assert (decision.call_native, decision.call_data_agent, decision.display_native) == (False, False, False)


def test_rollback_to_off_leaves_history_untouched_by_construction(rollout: Any) -> None:
    """The decision object is pure routing: it exposes no delete/purge capability."""

    decision = _decide(rollout, _artifact(rollout, "off"))
    names = {name.casefold() for name in dir(decision) if not name.startswith("_")}
    assert not {name for name in names if any(word in name for word in ("delete", "purge", "truncate", "drop"))}


def test_real_operations_run_inside_child_spans_of_one_turn_span(
    rollout: Any, native_iq: Any, fakes: Any
) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    transport = fakes.FakeNativeTransport()
    context = fakes.make_tool_context(
        native_provider=lambda: native_iq.NativeFabricIQClient(transport=transport, ontology_id=fakes.ONTOLOGY_ID),
    )
    artifact = _artifact(rollout, "canary2", rate=0.05)
    context.fabric_iq_rollout = lambda **kw: _decide(rollout, artifact, **{**kw, "key": "force-native-key"})
    context.fabric_iq_tracer = provider.get_tracer("phase-03-8-test")

    with context.fabric_iq_tracer.start_as_current_span("turn"):
        call_tool("fabric_iq_topology", {"subject": fakes.SEED_ID}, context=context, scope=Scope.unrestricted())

    spans = exporter.get_finished_spans()
    turn = next(span for span in spans if span.name == "turn")
    children = [span for span in spans if span.parent is not None and span.parent.span_id == turn.context.span_id]
    names = {span.name for span in spans}
    assert {"native_call", "admission", "fallback", "display", "ledger"} & names
    assert children, "operations must be real child spans, not helper-only spans"
    allowed = {"source", "operation", "outcome", "rollout_stage", "fallback_reason"}
    for span in spans:
        assert set(span.attributes or {}) <= allowed | {"error"}
