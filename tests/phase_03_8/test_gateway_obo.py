"""Gateway-managed OBO branch contract (``APPROVED_GATEWAY``) for Phase 03.8.

Scope of this file: ONLY the gateway branch -- exactly
``infra/terraform/apim-fabric-iq-obo.tf``,
``infra/terraform/apim-policies/fabric-iq-obo.xml`` and this file.  The API
branch is covered only by ``test_api_obo.py``.  No hybrid is allowed
(03.8-PATTERNS "Pre/post inventory scope"; 03.8-VALIDATION rule 3).

Baseline semantics (owned by Plan 01's ``obo-approval`` / ``obo-branch``
validators and recorded by Plan 02):

* a branch path is ``EXISTING`` (content SHA-256) or ``ABSENT`` (path missing and
  a SHA-256 of its parent-directory listing, governed names excluded);
* shared files (``dependencies.py``, ``runtime.py``, ``foundry.tf``,
  ``container_apps.tf``, ``variables.tf``) belong to neither branch -- Plan 36
  edits them;
* when this branch is NOT selected, its EXISTING bytes are unchanged and its
  ABSENT paths stay absent.

DECISION-AWARE (plan 15 review correction).  Which expectations hold depends on
the recorded decision at ``.planning/eval/fabric-iq/obo/decision.v1.json`` (shape
and per-state rules: ``_obo_decision.py``).  Today no decision exists, so the
expectations are the Wave 0 reality: the EXISTING API-side file is present and
every branch-dedicated file (the gateway pair and the API delegation file) is
absent.  Baselines come from the selected paths' own bytes/presence recorded in
the decision -- there is no fixed Wave 0 hash and no parent-directory digest of
unrelated siblings, so files added elsewhere cannot invalidate them.

* NO DECISION: nothing dedicated may exist yet.
* API selected: this file's gateway paths must stay absent; the tests below SKIP.
* GATEWAY selected: gateway files may appear (all or none); the API delegation
  file stays absent and the EXISTING API file keeps its recorded sha256.

GREEN today: registry/ownership checks, the decision loader, the per-state
expectation matrix (exercised on synthetic repositories for every state), and the
"exactly one branch, no hybrid" invariant on the real tree.
RED by design: ``test_selected_gateway_branch_*`` -- until a decision selects the
gateway branch and Plan 03 delivers it they fail with "Plan 03 branch not
delivered" (expected failure; a hard failure under ``PHASE_03_8_EXIT=1``).

Nothing here contacts Azure, APIM or Entra.
"""

from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts import validate_native_fabric_live as validator

from . import _obo_decision as obo

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = validator.load_registry()
OWNERSHIP = REGISTRY["ownership"]
GATEWAY_TF, GATEWAY_XML, GATEWAY_TEST = OWNERSHIP["GATEWAY"]
API_AUTH, API_DELEGATION, API_TEST = OWNERSHIP["API"]
SHARED = tuple(OWNERSHIP["SHARED"])
GATEWAY_PRODUCTION = (GATEWAY_TF, GATEWAY_XML)

SECRET_PATTERNS = (
    re.compile(r"-----BEGIN"),
    re.compile(r"Bearer [A-Za-z0-9._~+/-]{12,}"),
    re.compile(r"[?&]sig=[A-Za-z0-9%]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"client_secret\s*[=:]\s*[\"'][^\"']+[\"']", re.IGNORECASE),
)


AWAITING_PLAN_03 = pytest.mark.xfail(
    strict=True,
    reason=(
        "Plan 03 has not yet implemented the gateway OBO branch (neither branch is implemented); "
        "remove this marker when the gateway branch is selected and delivered"
    ),
)


def _exists(rel: str) -> bool:
    return (ROOT / rel).exists()


def _decision() -> obo.Decision | None:
    """The recorded decision; an invalid artifact is an error, never "no decision"."""

    return obo.load_decision(ROOT, OWNERSHIP)


def _require_selected_gateway() -> None:
    state = obo.selected_state(_decision())
    if state == "API":
        pytest.skip("API branch is the selected OBO branch; gateway branch intentionally absent")
    if state == "NONE":
        pytest.fail(
            f"Phase 03.8 Plan 03 branch not delivered: no OBO decision is recorded ({obo.DECISION_REL})",
            pytrace=False,
        )
    if not all(_exists(rel) for rel in GATEWAY_PRODUCTION):
        pytest.fail(
            f"Phase 03.8 Plan 03 branch not delivered: gateway selected but missing {GATEWAY_PRODUCTION}",
            pytrace=False,
        )


# --------------------------------------------------------------------------- #
# GREEN: ownership registry and baseline semantics
# --------------------------------------------------------------------------- #


def test_gateway_branch_owns_exactly_three_dedicated_paths() -> None:
    assert [Path(rel).name for rel in REGISTRY["ownership"]["GATEWAY"]] == [
        "apim-fabric-iq-obo.tf",
        "fabric-iq-obo.xml",
        "test_gateway_obo.py",
    ]
    assert GATEWAY_TEST == "tests/phase_03_8/test_gateway_obo.py"
    assert Path(__file__).resolve() == ROOT / GATEWAY_TEST


def test_gateway_branch_is_disjoint_from_the_api_branch_and_shared_files() -> None:
    gateway = set(REGISTRY["ownership"]["GATEWAY"])
    assert not gateway & set(REGISTRY["ownership"]["API"])
    assert not gateway & set(SHARED)
    assert set(SHARED) == {
        "src/api/dependencies.py",
        "src/api/runtime.py",
        "infra/terraform/foundry.tf",
        "infra/terraform/container_apps.tf",
        "infra/terraform/variables.tf",
    }


def test_exactly_one_branch_or_none_is_implemented_never_a_hybrid() -> None:
    hybrid = any(_exists(rel) for rel in GATEWAY_PRODUCTION) and _exists(API_DELEGATION)
    assert not hybrid, "hybrid OBO implementation is forbidden"


def test_gateway_production_files_are_all_present_or_all_absent() -> None:
    present = [rel for rel in GATEWAY_PRODUCTION if _exists(rel)]
    assert present in ([], list(GATEWAY_PRODUCTION)), f"partial gateway branch: {present}"


def test_decision_artifact_is_absent_or_valid() -> None:
    """Absent today (NO DECISION); once recorded it must parse strictly (fail closed)."""

    decision = _decision()
    assert obo.selected_state(decision) in {"NONE", "API", "GATEWAY"}


def test_real_tree_matches_the_expectations_of_its_recorded_decision_state() -> None:
    assert obo.gateway_findings(ROOT, OWNERSHIP, _decision()) == []


def test_absent_baseline_uses_a_parent_directory_digest_not_the_missing_file(tmp_path: Path) -> None:
    """ABSENT is proven by the parent listing, so a stray sibling changes the digest."""

    governed = frozenset((*REGISTRY["ownership"]["GATEWAY"], *REGISTRY["ownership"]["API"], *SHARED))
    rel = GATEWAY_XML
    (tmp_path / "infra/terraform/apim-policies").mkdir(parents=True)
    (tmp_path / "infra/terraform/apim-policies/existing.xml").write_text("<x/>")
    before = validator.parent_manifest(tmp_path, rel, governed)

    # A governed name appearing in the directory does not move the digest ...
    (tmp_path / rel).write_text("<policies/>")
    assert validator.parent_manifest(tmp_path, rel, governed) == before
    (tmp_path / rel).unlink()
    # ... but an ungoverned sibling does.
    (tmp_path / "infra/terraform/apim-policies/stray.xml").write_text("<x/>")
    assert validator.parent_manifest(tmp_path, rel, governed) != before


def test_api_branch_existing_file_is_unchanged_while_gateway_is_selected_or_none() -> None:
    """Non-selected EXISTING bytes must not move (hybrid guard).

    NO DECISION: the EXISTING file must be present (there is no approved byte
    baseline to compare with yet).  GATEWAY selected: it must equal the sha256
    recorded in the decision.  API selected: its files are legitimately edited.
    """

    decision = _decision()
    if obo.selected_state(decision) == "API":
        pytest.skip("API branch selected; its files are legitimately edited")
    assert _exists(API_AUTH), "fabric_iq_auth.py is an EXISTING baseline"
    findings = [item for item in obo.api_findings(ROOT, OWNERSHIP, decision) if "changed" in item or "record" in item]
    assert findings == []


def test_api_dedicated_files_stay_absent_while_gateway_is_selected_or_none() -> None:
    if obo.selected_state(_decision()) == "API":
        pytest.skip("API branch selected; its dedicated file is legitimately present")
    assert not _exists(API_DELEGATION)


# --------------------------------------------------------------------------- #
# GREEN: the per-state expectation matrix, exercised on synthetic repositories
# --------------------------------------------------------------------------- #


def _repo(tmp_path: Path, **kwargs: bool) -> Path:
    obo.build_repo(tmp_path, OWNERSHIP, **kwargs)
    return tmp_path


def _gateway_findings(root: Path) -> list[str]:
    return obo.gateway_findings(root, OWNERSHIP, obo.load_decision(root, OWNERSHIP))


def _api_findings(root: Path) -> list[str]:
    return obo.api_findings(root, OWNERSHIP, obo.load_decision(root, OWNERSHIP))


def test_no_decision_wave0_reality_has_no_findings(tmp_path: Path) -> None:
    root = _repo(tmp_path)

    assert obo.load_decision(root, OWNERSHIP) is None
    assert _gateway_findings(root) == [] and _api_findings(root) == []


def test_no_decision_but_a_dedicated_file_present_is_a_finding(tmp_path: Path) -> None:
    assert any("without a recorded decision" in f for f in _gateway_findings(_repo(tmp_path / "gw", gateway=True)))
    assert any("without a recorded decision" in f for f in _api_findings(_repo(tmp_path / "api", api_delegation=True)))


def test_api_selected_allows_api_changes_and_keeps_gateway_files_absent(tmp_path: Path) -> None:
    root = _repo(tmp_path, api_delegation=True)
    obo.write_decision(root, OWNERSHIP, "API", api_auth_sha256=obo.sha256_file(root / API_AUTH))
    (root / API_AUTH).write_bytes(b"# edited by the selected API branch\n")  # legitimate

    assert _gateway_findings(root) == [] and _api_findings(root) == []

    obo.build_repo(root, OWNERSHIP, api_delegation=True, gateway=True)  # a hybrid sneaks in
    assert any("API branch is selected" in f or "hybrid" in f for f in _gateway_findings(root))


def test_gateway_selected_requires_api_files_to_keep_their_recorded_baseline(tmp_path: Path) -> None:
    root = _repo(tmp_path, gateway=True)
    obo.write_decision(root, OWNERSHIP, "GATEWAY", api_auth_sha256=obo.sha256_file(root / API_AUTH))

    assert _gateway_findings(root) == [] and _api_findings(root) == []

    (root / API_AUTH).write_bytes(b"# changed while the gateway is selected\n")
    assert any("changed from its recorded baseline" in f for f in _api_findings(root))
    (root / API_AUTH).write_bytes(b"# existing api auth\n")
    (root / API_DELEGATION).write_text("# new\n", encoding="utf-8")
    assert any("gateway branch is selected" in f for f in _gateway_findings(root))
    assert any("hybrid" in f for f in _gateway_findings(root))


def test_a_decision_without_the_recorded_existing_hash_is_invalid(tmp_path: Path) -> None:
    root = _repo(tmp_path, gateway=True)
    document_path = obo.write_decision(root, OWNERSHIP, "GATEWAY", api_auth_sha256=obo.sha256_file(root / API_AUTH))
    document_path.write_text(document_path.read_text().replace('"sha256"', '"not_sha256"'), encoding="utf-8")

    with pytest.raises(obo.DecisionError):
        obo.load_decision(root, OWNERSHIP)


def test_unrelated_files_elsewhere_cannot_invalidate_the_baselines(tmp_path: Path) -> None:
    """The review's defect: sibling changes broke a fixed parent-directory hash."""

    root = _repo(tmp_path, gateway=True)
    obo.write_decision(root, OWNERSHIP, "GATEWAY", api_auth_sha256=obo.sha256_file(root / API_AUTH))
    before = (_gateway_findings(root), _api_findings(root))

    for rel in (
        "tests/phase_03_8/test_a_future_sibling.py",
        "tests/phase_03_8/_helper.py",
        "infra/terraform/unrelated.tf",
        "infra/terraform/apim-policies/other.xml",
        "src/api/unrelated.py",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("# unrelated\n", encoding="utf-8")

    assert (_gateway_findings(root), _api_findings(root)) == before == ([], [])
    absent = _repo(tmp_path / "absent")  # an ABSENT baseline is presence-only, not a directory digest
    (absent / "infra/terraform").mkdir(parents=True, exist_ok=True)
    (absent / "infra/terraform/unrelated.tf").write_text("# unrelated\n", encoding="utf-8")
    assert _gateway_findings(absent) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(schema_version="other"),
        lambda d: d.update(status="APPROVED_GATEWAY"),  # disagrees with selected_branch
        lambda d: d["branches"]["gateway"]["files"].pop(),
        lambda d: d["shared_files"].append("src/api/not_shared.py"),
    ],
)
def test_an_invalid_decision_artifact_fails_closed(tmp_path: Path, mutate: object) -> None:
    import json

    root = _repo(tmp_path)
    path = obo.write_decision(root, OWNERSHIP, "API", api_auth_sha256=obo.sha256_file(root / API_AUTH))
    document = json.loads(path.read_text())
    mutate(document)  # type: ignore[operator]
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(obo.DecisionError):
        obo.load_decision(root, OWNERSHIP)


def test_selected_files_would_be_validated_for_schema_and_content(tmp_path: Path) -> None:
    """Plan 01's selected-file check rejects secrets, bad XML and unbalanced Terraform."""

    (tmp_path / "ok.xml").write_text("<policies><inbound/><marker/></policies>")
    assert validator._verify_selected(tmp_path, "ok.xml", ["marker"])
    for name, text, marker in (
        ("bad.xml", "<policies>", "x"),
        ("secret.xml", "<p>Bearer abcdefghijklmnop</p>", "p"),
        ("brace.tf", "resource \"a\" \"b\" {", "resource"),
        ("empty.tf", "   ", "x"),
    ):
        (tmp_path / name).write_text(text)
        with pytest.raises(validator.ValidatorError):
            validator._verify_selected(tmp_path, name, [marker])


# --------------------------------------------------------------------------- #
# RED until Plan 03 selects and implements the gateway branch
# --------------------------------------------------------------------------- #


@AWAITING_PLAN_03
def test_selected_gateway_branch_has_the_exact_dedicated_files() -> None:
    _require_selected_gateway()
    assert all(_exists(rel) for rel in GATEWAY_PRODUCTION)
    assert not _exists(API_DELEGATION), "gateway selection forbids the API-branch file"
    assert obo.gateway_findings(ROOT, OWNERSHIP, _decision()) == []


@AWAITING_PLAN_03
def test_selected_gateway_policy_is_wellformed_and_carries_no_credential() -> None:
    _require_selected_gateway()
    text = (ROOT / GATEWAY_XML).read_text(encoding="utf-8")
    root = ElementTree.fromstring(text)

    assert root.tag == "policies"
    assert root.find("inbound") is not None
    for pattern in SECRET_PATTERNS:
        assert not pattern.search(text)


@AWAITING_PLAN_03
def test_selected_gateway_policy_never_logs_or_traces_the_authorization_header() -> None:
    _require_selected_gateway()
    root = ElementTree.fromstring((ROOT / GATEWAY_XML).read_text(encoding="utf-8"))
    tags = {element.tag for element in root.iter()}

    assert not tags & {"log-to-eventhub", "trace", "emit-metric-with-token"}
    for element in root.iter("set-header"):
        if element.get("name", "").casefold() == "authorization":
            values = [(child.text or "") for child in element.iter("value")]
            assert all(value.strip().startswith("@(") for value in values), (
                "Authorization may only be set from a runtime expression, never a literal"
            )


@AWAITING_PLAN_03
def test_selected_gateway_terraform_is_balanced_secret_free_and_additive_only() -> None:
    _require_selected_gateway()
    text = (ROOT / GATEWAY_TF).read_text(encoding="utf-8")

    assert text.count("{") == text.count("}")
    for pattern in SECRET_PATTERNS:
        assert not pattern.search(text)
    # Governed mutation goes through a signed saved plan; a module must not shell out.
    assert "local-exec" not in text
    assert "provisioner" not in text
    # No new variable that carries a user token or secret value.
    assert not re.search(r'variable\s+"[^"]*(token|secret|password)[^"]*"', text, re.IGNORECASE)


@AWAITING_PLAN_03
def test_selected_gateway_branch_leaves_shared_files_to_plan_36() -> None:
    """Branch files must not duplicate shared wiring that Plan 36 owns."""

    _require_selected_gateway()
    for rel in GATEWAY_PRODUCTION:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for shared in SHARED:
            assert shared not in text
