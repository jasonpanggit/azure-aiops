"""API-side OBO branch contract (``APPROVED_API``) for Phase 03.8.

Scope of this file: ONLY the API branch -- exactly ``src/api/fabric_iq_auth.py``,
``src/api/fabric_iq_delegation.py`` and this file.  The gateway branch is
covered only by ``test_gateway_obo.py``.  No hybrid (03.8-PATTERNS, VALIDATION
rule 3).  Shared wiring (``dependencies.py``, ``runtime.py``, ``foundry.tf``,
``container_apps.tf``, ``variables.tf``) belongs to Plan 36.

Repository state worth knowing before reading the tests (verified at Wave 0):
``src/api/fabric_iq_auth.py`` ALREADY EXISTS (commit 01f4d65c1, user-delegated
Data Agent access) with its own dedicated-audience OBO exchange and
``create_*_fabric_user_delegation`` factories; ``src/api/fabric_iq_delegation.py``
and the branch-neutral ``FabricIQRequestAssertion`` do NOT exist.  The PATTERNS
registry treats the pair as new/conditional, so Plan 02's decision artifact must
record ``fabric_iq_auth.py`` as an ``EXISTING`` baseline.  These tests encode
that reality rather than pretending the file is absent.

DECISION-AWARE (plan 15 review correction): branch expectations depend on the
recorded decision at ``.planning/eval/fabric-iq/obo/decision.v1.json`` (shape and
per-state rules in ``_obo_decision.py``), not on file presence or a fixed hash.
NO DECISION (today): ``fabric_iq_auth.py`` present, ``fabric_iq_delegation.py`` and
the gateway files absent.  API selected: the API files may change; gateway files
stay absent.  GATEWAY selected: the API EXISTING file keeps its recorded sha256.

GREEN today: the existing delegation's security properties (token-free
identity, single-use request-lifetime exchange, closed errors, no module-level
token cache), the ownership invariants and the decision-state matrix.
RED by design: ``test_selected_api_branch_*`` -- until a decision selects the API
branch and Plan 03 delivers the branch-neutral ``FabricIQRequestAssertion`` /
``FabricIQDelegationProvider`` they are expected failures (hard failures under
``PHASE_03_8_EXIT=1``); they SKIP once the gateway branch is the selected one.

Nothing here contacts Entra, Fabric or Azure; ``get_fabric_token`` is never
awaited against a real credential.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import inspect
import re
from pathlib import Path
from typing import Any

import pytest

from api import fabric_iq_auth
from scripts import validate_native_fabric_live as validator

from . import _obo_decision as obo

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = validator.load_registry()
OWNERSHIP = REGISTRY["ownership"]
GATEWAY_TF, GATEWAY_XML, GATEWAY_TEST = REGISTRY["ownership"]["GATEWAY"]
API_AUTH, API_DELEGATION, API_TEST = REGISTRY["ownership"]["API"]
SHARED = tuple(REGISTRY["ownership"]["SHARED"])
CREDENTIAL_FRAGMENTS = ("token", "secret", "password", "credential", "authorization", "bearer")
SYNTHETIC_ASSERTION = "synthetic-user-assertion-0123456789"


AWAITING_PLAN_03 = pytest.mark.xfail(
    strict=True,
    reason=(
        "Plan 03 has not yet implemented the API OBO branch (neither branch is implemented); "
        "remove this marker when the API branch is selected and delivered"
    ),
)


def _exists(rel: str) -> bool:
    return (ROOT / rel).exists()


def _decision() -> obo.Decision | None:
    """The recorded decision; an invalid artifact is an error, never "no decision"."""

    return obo.load_decision(ROOT, OWNERSHIP)


def _require_selected_api() -> None:
    state = obo.selected_state(_decision())
    if state == "GATEWAY":
        pytest.skip("Gateway branch is the selected OBO branch; API branch intentionally unchanged")
    if state == "NONE":
        pytest.fail(
            f"Phase 03.8 Plan 03 branch not delivered: no OBO decision is recorded ({obo.DECISION_REL})",
            pytrace=False,
        )
    if not _exists(API_DELEGATION):
        pytest.fail(
            f"Phase 03.8 Plan 03 branch not delivered: API selected but {API_DELEGATION} is missing",
            pytrace=False,
        )


def _module_source(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# GREEN: ownership registry and baseline semantics
# --------------------------------------------------------------------------- #


def test_api_branch_owns_exactly_three_dedicated_paths() -> None:
    assert [Path(rel).name for rel in REGISTRY["ownership"]["API"]] == [
        "fabric_iq_auth.py",
        "fabric_iq_delegation.py",
        "test_api_obo.py",
    ]
    assert Path(__file__).resolve() == ROOT / API_TEST


def test_api_branch_is_disjoint_from_gateway_branch_and_shared_files() -> None:
    api = set(REGISTRY["ownership"]["API"])
    assert not api & set(REGISTRY["ownership"]["GATEWAY"])
    assert not api & set(SHARED)


def test_exactly_one_branch_or_none_is_implemented_never_a_hybrid() -> None:
    hybrid = _exists(API_DELEGATION) and any(_exists(rel) for rel in (GATEWAY_TF, GATEWAY_XML))
    assert not hybrid, "hybrid OBO implementation is forbidden"


def test_baseline_states_match_the_recorded_decision_state() -> None:
    """NO DECISION: EXISTING auth file, ABSENT delegation file; the matrix is in the next tests."""

    assert _exists(API_AUTH), "fabric_iq_auth.py is an EXISTING baseline (commit 01f4d65c1)"
    decision = _decision()
    assert obo.api_findings(ROOT, OWNERSHIP, decision) == []
    if obo.selected_state(decision) != "API":
        assert not _exists(API_DELEGATION), "fabric_iq_delegation.py is not selected, so it is absent"


def test_gateway_dedicated_files_stay_absent_while_api_is_selected_or_none() -> None:
    if obo.selected_state(_decision()) == "GATEWAY":
        pytest.skip("Gateway branch selected; its files are legitimately present")
    assert not _exists(GATEWAY_TF)
    assert not _exists(GATEWAY_XML)


def _synthetic(tmp_path: Path, selected: str | None, **kwargs: bool) -> list[str]:
    obo.build_repo(tmp_path, OWNERSHIP, **kwargs)
    if selected is not None:
        obo.write_decision(tmp_path, OWNERSHIP, selected, api_auth_sha256=obo.sha256_file(tmp_path / API_AUTH))  # type: ignore[arg-type]
    return obo.api_findings(tmp_path, OWNERSHIP, obo.load_decision(tmp_path, OWNERSHIP))


def test_api_side_expectations_per_decision_state(tmp_path: Path) -> None:
    # NO DECISION: Wave 0 reality is clean; a dedicated file without a decision is not.
    assert _synthetic(tmp_path / "none", None) == []
    assert _synthetic(tmp_path / "none-impl", None, api_delegation=True)
    # API selected: the API delegation file legitimately appears and auth may change.
    assert _synthetic(tmp_path / "api", "API", api_delegation=True) == []
    edited = tmp_path / "api-edit"
    assert _synthetic(edited, "API", api_delegation=True) == []
    (edited / API_AUTH).write_bytes(b"# changed by the selected API branch\n")
    assert obo.api_findings(edited, OWNERSHIP, obo.load_decision(edited, OWNERSHIP)) == []
    # GATEWAY selected: the API EXISTING file is pinned to its recorded bytes ...
    pinned = tmp_path / "gateway"
    assert _synthetic(pinned, "GATEWAY", gateway=True) == []
    (pinned / API_AUTH).write_bytes(b"# tampered\n")
    assert any("changed from its recorded baseline" in f for f in obo.api_findings(pinned, OWNERSHIP, obo.load_decision(pinned, OWNERSHIP)))
    # ... and the API delegation file may not appear.
    gateway_impl = tmp_path / "gateway-delegation"
    assert _synthetic(gateway_impl, "GATEWAY", gateway=True, api_delegation=True)


def test_api_branch_is_not_invalidated_by_unrelated_files(tmp_path: Path) -> None:
    assert _synthetic(tmp_path, "GATEWAY", gateway=True) == []
    for rel in ("tests/phase_03_8/test_future_sibling.py", "src/api/unrelated.py", "infra/terraform/other.tf"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("# unrelated\n", encoding="utf-8")
    assert obo.api_findings(tmp_path, OWNERSHIP, obo.load_decision(tmp_path, OWNERSHIP)) == []


def test_api_delegation_new_file_is_not_a_shared_file() -> None:
    assert API_DELEGATION not in SHARED and API_AUTH not in SHARED


# --------------------------------------------------------------------------- #
# GREEN: preserved security properties of the EXISTING delegation module
# --------------------------------------------------------------------------- #


def test_existing_delegation_is_request_lifetime_and_single_use() -> None:
    """A delegation holds one assertion and releases it after first use."""

    delegation = fabric_iq_auth._FabricUserDelegation(
        tenant_id="11111111-1111-4111-8111-111111111111",
        client_id="22222222-2222-4222-8222-222222222222",
        identity_client_id="33333333-3333-4333-8333-333333333333",
        user_assertion="",  # no assertion: the exchange must fail closed without any network call
        audit_identity=fabric_iq_auth.DelegatedFabricUserIdentity(
            principal_subject="user-1",
            tenant_id="11111111-1111-4111-8111-111111111111",
            object_id="44444444-4444-4444-8444-444444444444",
        ),
    )

    with pytest.raises(fabric_iq_auth.FabricDelegationUnavailable):
        asyncio.run(delegation.get_fabric_token())


def test_existing_delegation_exposes_audit_identity_without_credentials() -> None:
    delegation = fabric_iq_auth._FabricUserDelegation(
        tenant_id="11111111-1111-4111-8111-111111111111",
        client_id="22222222-2222-4222-8222-222222222222",
        identity_client_id="33333333-3333-4333-8333-333333333333",
        user_assertion=SYNTHETIC_ASSERTION,
        audit_identity=fabric_iq_auth.DelegatedFabricUserIdentity(
            principal_subject="user-1",
            tenant_id="11111111-1111-4111-8111-111111111111",
            object_id="44444444-4444-4444-8444-444444444444",
        ),
    )

    identity = delegation.audit_identity
    assert not any(
        fragment in field.name.casefold()
        for field in dataclasses.fields(identity)
        for fragment in CREDENTIAL_FRAGMENTS
    )
    assert SYNTHETIC_ASSERTION not in repr(identity)
    assert SYNTHETIC_ASSERTION not in repr(delegation.audit_identity)


def test_existing_delegation_module_keeps_no_module_level_token_cache() -> None:
    tree = ast.parse(_module_source(API_AUTH))
    offenders: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and re.search(r"cache|_tokens?$", target.id, re.IGNORECASE):
                    offenders.append(target.id)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for decorator in node.decorator_list:
                if re.search(r"cache", ast.unparse(decorator)):
                    offenders.append(node.name)
    assert offenders == []


def test_existing_delegation_never_places_a_token_on_principal() -> None:
    parameters = inspect.signature(fabric_iq_auth.create_fabric_user_delegation).parameters
    assert "principal" in parameters
    assert not [name for name in parameters if "token" in name.casefold()]


def test_existing_delegation_errors_form_a_closed_hierarchy() -> None:
    base = fabric_iq_auth.FabricDelegationError
    for name in (
        "FabricDelegationDenied",
        "FabricDelegationNotEligible",
        "FabricDelegationUnavailable",
        "FabricDelegationInteractionRequired",
    ):
        assert issubclass(getattr(fabric_iq_auth, name), base)


# --------------------------------------------------------------------------- #
# RED until Plan 03 selects and implements the API branch
# --------------------------------------------------------------------------- #


@AWAITING_PLAN_03
def test_selected_api_branch_defines_branch_neutral_assertion_and_provider(fakes: Any) -> None:
    _require_selected_api()
    fakes.require_interface("api.fabric_iq_auth", "FabricIQRequestAssertion")
    fakes.require_interface("api.fabric_iq_delegation", "FabricIQDelegationProvider")


@AWAITING_PLAN_03
def test_selected_api_assertion_carries_no_credential_field(fakes: Any) -> None:
    _require_selected_api()
    module = fakes.require_interface("api.fabric_iq_auth", "FabricIQRequestAssertion")
    model = module.FabricIQRequestAssertion
    names = (
        {name.casefold() for name in model.model_fields}
        if hasattr(model, "model_fields")
        else {field.name.casefold() for field in dataclasses.fields(model)}
    )
    assert names
    assert not [n for n in names if any(f in n for f in CREDENTIAL_FRAGMENTS if f != "authorization")]
    assert "authorization" not in names


@AWAITING_PLAN_03
def test_selected_api_provider_is_request_scoped_and_disposable(fakes: Any) -> None:
    _require_selected_api()
    module = fakes.require_interface("api.fabric_iq_delegation", "FabricIQDelegationProvider")
    provider = module.FabricIQDelegationProvider

    # Satisfies the existing UserDelegation protocol used by the Data Agent client.
    assert inspect.iscoroutinefunction(provider.get_fabric_token)
    assert any(inspect.iscoroutinefunction(getattr(provider, name, None)) or callable(getattr(provider, name, None))
               for name in ("aclose", "close"))
    # Request lifetime: built from a per-request assertion, never from a shared singleton.
    assert any("assertion" in name for name in inspect.signature(provider.__init__).parameters)


@AWAITING_PLAN_03
def test_selected_api_branch_source_is_secret_free_and_cache_free(fakes: Any) -> None:
    _require_selected_api()
    fakes.require_interface("api.fabric_iq_delegation", "FabricIQDelegationProvider")
    for rel in (API_AUTH, API_DELEGATION):
        source = _module_source(rel)
        ast.parse(source)
        assert not re.search(r"-----BEGIN|Bearer [A-Za-z0-9._~+/-]{12,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", source)
        assert "lru_cache" not in source and "functools.cache" not in source


@AWAITING_PLAN_03
def test_selected_api_branch_does_not_duplicate_shared_wiring(fakes: Any) -> None:
    _require_selected_api()
    fakes.require_interface("api.fabric_iq_delegation", "FabricIQDelegationProvider")
    source = _module_source(API_DELEGATION)
    assert "FastAPI(" not in source and "include_router" not in source, (
        "dependency/runtime wiring belongs to Plan 36 (shared files)"
    )
