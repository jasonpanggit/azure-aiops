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

Wave 0 repository state (verified when this file was written): all three
gateway paths are ABSENT except this test file, which Plan 15 itself creates.
Plan 02's decision artifact will therefore record this file as EXISTING.

GREEN today: registry/ownership/baseline-semantics checks and the
"exactly one branch, no hybrid" invariant.
RED by design: ``test_selected_gateway_branch_*`` -- Plan 03 has not delivered
a selected branch, so they fail with "Plan 03 branch not delivered".  They turn
GREEN when the gateway branch is selected and implemented, and SKIP (not fail)
once the API branch is the selected one.

Nothing here contacts Azure, APIM or Entra.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts import validate_native_fabric_live as validator

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = validator.load_registry()
GATEWAY_TF, GATEWAY_XML, GATEWAY_TEST = REGISTRY["ownership"]["GATEWAY"]
API_AUTH, API_DELEGATION, API_TEST = REGISTRY["ownership"]["API"]
SHARED = tuple(REGISTRY["ownership"]["SHARED"])
GATEWAY_PRODUCTION = (GATEWAY_TF, GATEWAY_XML)

# Wave 0 snapshot of the one pre-existing API-branch production file.  Plan 02
# re-records the authoritative baseline; this pin only guards the interval
# before then and while the API branch is not the selected one.
API_AUTH_WAVE0_SHA256 = "f695861eab30ad0f9f68e3d27a85a2da5fcd51af30c2882c0943f5c8fb23f669"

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


def gateway_selected() -> bool:
    return any(_exists(rel) for rel in GATEWAY_PRODUCTION)


def api_selected() -> bool:
    # fabric_iq_auth.py pre-exists (EXISTING baseline); the dedicated new file is
    # the unambiguous signal that the API branch was implemented.
    return _exists(API_DELEGATION)


def _require_selected_gateway() -> None:
    if api_selected() and not gateway_selected():
        pytest.skip("API branch is the selected OBO branch; gateway branch intentionally absent")
    if not gateway_selected():
        pytest.fail(
            "Phase 03.8 Plan 03 branch not delivered: neither the gateway nor the API OBO "
            f"branch is implemented ({GATEWAY_TF}, {GATEWAY_XML})",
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
    assert not (gateway_selected() and api_selected()), "hybrid OBO implementation is forbidden"


def test_gateway_production_files_are_all_present_or_all_absent() -> None:
    present = [rel for rel in GATEWAY_PRODUCTION if _exists(rel)]
    assert present in ([], list(GATEWAY_PRODUCTION)), f"partial gateway branch: {present}"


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
    """Non-selected EXISTING bytes must not move (hybrid guard)."""

    if api_selected():
        pytest.skip("API branch selected; its files are legitimately edited")
    digest = hashlib.sha256((ROOT / API_AUTH).read_bytes()).hexdigest()
    assert digest == API_AUTH_WAVE0_SHA256


def test_api_dedicated_files_stay_absent_while_gateway_is_selected_or_none() -> None:
    assert not _exists(API_DELEGATION)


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
