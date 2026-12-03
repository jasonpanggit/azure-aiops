"""Exercise the actual Terraform grant and API patch projections."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TF = ROOT / "infra" / "terraform"
CURATOR = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
MAINTENANCE = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
OTHER = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
SUBSCRIPTION = "11111111-1111-4111-8111-111111111111"
CURATOR_GRANTS = [{
    "role": "reader",
    "scope": {"subscription": [SUBSCRIPTION]},
    "mcp_specialist_id": "ontology_curator",
}]
MAINTENANCE_GRANTS = [
    {"role": role, "scope": {"subscription": [SUBSCRIPTION]}}
    for role in ("reader", "ontology_maintainer")
]
OTHER_GRANTS = [{"role": "admin", "scope": {"subscription": [SUBSCRIPTION]}}]
LIVE_CONTAINERS = [
    {
        "name": "api",
        "image": "example.azurecr.io/api@sha256:old",
        "resources": {"cpu": 1.0, "memory": "2Gi"},
        "env": [
            {"name": "KEEP", "value": "original"},
            {"name": "AIOPS_API_GATEWAY_GRANTS", "value": "{}"},
            {"name": "SECRET", "secretRef": "existing-secret"},
        ],
    },
    {
        "name": "sidecar",
        "image": "example.azurecr.io/sidecar@sha256:old",
        "env": [{"name": "KEEP", "value": "sidecar"}],
    },
]


def _terraform() -> str:
    executable = shutil.which("terraform")
    if executable is None:
        pytest.skip("Terraform CLI is required for executable HCL regression")
    return executable


def _render(
    tmp_path: Path,
    *,
    curator_enabled: bool = True,
    maintenance_enabled: bool = True,
    curator: str = CURATOR,
    maintenance: str = MAINTENANCE,
    grants: dict | None = None,
) -> dict:
    (tmp_path / "main.tf").write_text(
        (TF / "ontology_grant_reconciliation.tf").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp_path / "context.tf").write_text(
        """
variable "ontology_curator_mcp_identity" {
  type = object({ principal_id = string })
  default = null
}
variable "curator_enabled" { type = bool }
variable "maintenance_enabled" { type = bool }
variable "maintenance_subject" { type = string }
variable "live_grants_json" { type = string }
variable "containers_json" { type = string }
variable "curator_grants_json" { type = string }
variable "maintenance_grants_json" { type = string }
locals {
  ontology_curator_isolated_mcp = var.curator_enabled
  ontology_maintenance_enabled = var.maintenance_enabled
  ontology_maintenance_subject = lower(var.maintenance_subject)
  ontology_curator_live_grants = jsondecode(var.live_grants_json)
  ontology_curator_live_containers = jsondecode(var.containers_json)
  ontology_curator_api_grant = jsondecode(var.curator_grants_json)
  ontology_maintenance_api_grants = jsondecode(var.maintenance_grants_json)
  api_image = "example.azurecr.io/api@sha256:reviewed"
}
""",
        encoding="utf-8",
    )
    actual_grants = {OTHER: OTHER_GRANTS} if grants is None else grants
    containers = copy.deepcopy(LIVE_CONTAINERS)
    containers[0]["env"][1]["value"] = json.dumps(actual_grants)
    (tmp_path / "inputs.tfvars.json").write_text(
        json.dumps({
            "ontology_curator_mcp_identity": (
                {"principal_id": curator} if curator_enabled else None
            ),
            "curator_enabled": curator_enabled,
            "maintenance_enabled": maintenance_enabled,
            "maintenance_subject": maintenance,
            "live_grants_json": json.dumps(actual_grants),
            "containers_json": json.dumps(containers),
            "curator_grants_json": json.dumps(CURATOR_GRANTS),
            "maintenance_grants_json": json.dumps(MAINTENANCE_GRANTS),
        }),
        encoding="utf-8",
    )
    expression = (
        "jsonencode({"
        "curator_grants = local.ontology_curator_reconciled_live_grants,"
        "maintenance_grants = local.ontology_maintenance_reconciled_live_grants,"
        "curator_compatible = local.ontology_curator_live_grant_compatible,"
        "maintenance_compatible = local.ontology_maintenance_live_grant_compatible,"
        "subjects_unique = local.ontology_live_subjects_unique,"
        "distinct = local.ontology_curator_maintenance_subjects_distinct,"
        "curator_patch = local.ontology_curator_api_patch,"
        "maintenance_patch = local.ontology_maintenance_api_patch"
        "})"
    )
    result = subprocess.run(
        [_terraform(), "console", "-no-color", "-var-file=inputs.tfvars.json"],
        cwd=tmp_path,
        input=expression + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(json.loads(result.stdout))


def _containers(result: dict, patch: str) -> list[dict]:
    assert set(result[patch]) == {"properties"}
    assert set(result[patch]["properties"]) == {"template"}
    assert set(result[patch]["properties"]["template"]) == {"containers"}
    return result[patch]["properties"]["template"]["containers"]


def _grant_env(container: dict) -> dict:
    return json.loads(next(
        env["value"] for env in container["env"]
        if env["name"] == "AIOPS_API_GATEWAY_GRANTS"
    ))


def test_combined_patches_keep_both_grants_and_the_reviewed_image(tmp_path):
    result = _render(tmp_path)
    assert result["curator_compatible"]
    assert result["maintenance_compatible"]
    assert result["subjects_unique"]
    assert result["distinct"]
    expected_curator = {OTHER: OTHER_GRANTS, CURATOR: CURATOR_GRANTS}
    expected_final = {**expected_curator, MAINTENANCE: MAINTENANCE_GRANTS}
    assert result["curator_grants"] == expected_curator
    assert result["maintenance_grants"] == expected_final

    curator_containers = _containers(result, "curator_patch")
    maintenance_containers = _containers(result, "maintenance_patch")
    assert _grant_env(curator_containers[0]) == expected_curator
    assert _grant_env(maintenance_containers[0]) == expected_final
    assert curator_containers[0]["image"] == LIVE_CONTAINERS[0]["image"]
    assert maintenance_containers[0]["image"] == "example.azurecr.io/api@sha256:reviewed"
    for containers in (curator_containers, maintenance_containers):
        assert containers[1] == LIVE_CONTAINERS[1]
        assert containers[0]["resources"] == LIVE_CONTAINERS[0]["resources"]
        assert containers[0]["env"][0] == LIVE_CONTAINERS[0]["env"][0]
        assert containers[0]["env"][2] == LIVE_CONTAINERS[0]["env"][2]


def test_combined_grants_resolve_to_distinct_runtime_permissions(tmp_path, monkeypatch):
    from api.rbac import Principal
    from api.runtime import _gateway_grants

    grants = _render(tmp_path)["maintenance_grants"]
    monkeypatch.setenv("AIOPS_API_GATEWAY_GRANTS", json.dumps(grants))
    resolve = _gateway_grants()
    curator = Principal(subject=CURATOR.upper(), grants=resolve(CURATOR.upper(), []))
    maintainer = resolve(MAINTENANCE.upper(), ["reader", "ontology_maintainer"])

    assert curator.mcp_specialist_id() == "ontology_curator"
    assert curator.roles() == {"reader"}
    assert [grant.role for grant in maintainer] == ["reader", "ontology_maintainer"]
    assert [grant.role for grant in resolve(MAINTENANCE, [])] == ["reader"]
    assert [grant.role for grant in resolve(OTHER, [])] == ["admin"]


@pytest.mark.parametrize(
    ("curator_enabled", "maintenance_enabled", "expected"),
    [
        (False, False, {OTHER: OTHER_GRANTS}),
        (True, False, {OTHER: OTHER_GRANTS, CURATOR: CURATOR_GRANTS}),
        (False, True, {OTHER: OTHER_GRANTS, MAINTENANCE: MAINTENANCE_GRANTS}),
    ],
)
def test_individual_reconciliations_preserve_unrelated_grants(
    tmp_path, curator_enabled, maintenance_enabled, expected,
):
    result = _render(
        tmp_path, curator_enabled=curator_enabled,
        maintenance_enabled=maintenance_enabled,
    )
    assert result["maintenance_grants"] == expected


@pytest.mark.parametrize(
    ("principal", "good_grants", "compatible_field", "result_field"),
    [
        (CURATOR, CURATOR_GRANTS, "curator_compatible", "curator_grants"),
        (MAINTENANCE, MAINTENANCE_GRANTS, "maintenance_compatible", "maintenance_grants"),
    ],
)
@pytest.mark.parametrize("existing", ["identical", "different", "duplicate"])
def test_case_insensitive_subject_collision_is_safe(
    tmp_path, principal, good_grants, compatible_field, result_field, existing,
):
    upper = principal.upper()
    grants = {OTHER: OTHER_GRANTS, upper: good_grants}
    if existing == "different":
        grants[upper] = OTHER_GRANTS
    elif existing == "duplicate":
        grants[principal] = good_grants

    result = _render(tmp_path, grants=grants)
    assert result[compatible_field] is (existing == "identical")
    if existing == "identical":
        assert result[result_field][upper] == good_grants
        assert principal not in result[result_field]
    assert result[result_field][OTHER] == OTHER_GRANTS


def test_curator_and_maintenance_must_not_share_an_identity(tmp_path):
    result = _render(tmp_path, maintenance=CURATOR.upper())
    assert result["distinct"] is False


def test_patches_use_the_projections_and_maintenance_runs_after_curator():
    source = (TF / "foundry.tf").read_text(encoding="utf-8")
    curator = source.split(
        'resource "azapi_resource_action" "ontology_curator_api_grant" {', 1
    )[1].split('\nresource "', 1)[0]
    maintenance = source.split(
        'resource "azapi_resource_action" "ontology_maintenance_api_grant" {', 1
    )[1].split("\n# Second project connection:", 1)[0]
    assert "body        = local.ontology_curator_api_patch" in curator
    assert "local.ontology_curator_live_grant_compatible" in curator
    assert "local.ontology_live_subjects_unique" in curator
    assert "local.ontology_curator_maintenance_subjects_distinct" in curator
    assert "body        = local.ontology_maintenance_api_patch" in maintenance
    assert "local.ontology_maintenance_live_grant_compatible" in maintenance
    assert "local.ontology_live_subjects_unique" in maintenance
    assert "local.ontology_curator_maintenance_subjects_distinct" in maintenance
    assert "depends_on = [azapi_resource_action.ontology_curator_api_grant]" in maintenance


def _install_plan_fixture(tmp_path: Path) -> None:
    source = (TF / "foundry.tf").read_text(encoding="utf-8")
    resources = []
    for name in ("ontology_curator_api_grant", "ontology_maintenance_api_grant"):
        marker = f'resource "azapi_resource_action" "{name}" {{'
        block = source.split(marker, 1)[1]
        boundary = '\nresource "' if name == "ontology_curator_api_grant" else "\n# Second project connection:"
        block = block.split(boundary, 1)[0]
        for line in (
            '  type        = "Microsoft.App/containerApps@2025-01-01"\n',
            "  resource_id = data.azapi_resource.ontology_curator_api[0].id\n",
            '  method      = "PATCH"\n',
        ):
            assert line in block
            block = block.replace(line, "", 1)
        block = block.replace("  body        = ", "  input       = ", 1)
        block = block.replace(
            "azapi_resource_action.ontology_curator_api_grant",
            "terraform_data.ontology_curator_api_grant",
        )
        resources.append(f'resource "terraform_data" "{name}" {{' + block)
    with (tmp_path / "context.tf").open("a", encoding="utf-8") as file:
        file.write('\nvariable "api_image_digest" { default = "sha256:reviewed" }\n')
        file.write("\n".join(resources))


def _plan_fixture(tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            _terraform(), "plan", "-no-color", "-input=false", "-refresh=false",
            "-var-file=inputs.tfvars.json", "-out=reviewed.tfplan",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_combined_actual_resource_preconditions_and_dependency_plan(tmp_path):
    _render(tmp_path)
    _install_plan_fixture(tmp_path)
    plan = _plan_fixture(tmp_path)
    assert plan.returncode == 0, plan.stderr
    shown = subprocess.run(
        [_terraform(), "show", "-json", "reviewed.tfplan"],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert shown.returncode == 0, shown.stderr
    changes = {
        row["name"]: row["change"]["after"]["input"]
        for row in json.loads(shown.stdout)["resource_changes"]
    }
    curator = changes["ontology_curator_api_grant"]["properties"]["template"]["containers"]
    maintenance = changes["ontology_maintenance_api_grant"]["properties"]["template"]["containers"]
    assert _grant_env(curator[0]) == {OTHER: OTHER_GRANTS, CURATOR: CURATOR_GRANTS}
    assert _grant_env(maintenance[0]) == {
        OTHER: OTHER_GRANTS, CURATOR: CURATOR_GRANTS, MAINTENANCE: MAINTENANCE_GRANTS,
    }
    assert maintenance[0]["image"] == "example.azurecr.io/api@sha256:reviewed"
    graph = subprocess.run(
        [_terraform(), "graph", "-type=plan", "-var-file=inputs.tfvars.json"],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert graph.returncode == 0, graph.stderr
    assert (
        '"[root] terraform_data.ontology_maintenance_api_grant (expand)" -> '
        '"[root] terraform_data.ontology_curator_api_grant (expand)"'
    ) in graph.stdout


@pytest.mark.parametrize(
    ("grants", "maintenance", "message"),
    [
        (
            {CURATOR.upper(): OTHER_GRANTS}, MAINTENANCE,
            "Curator grant reconciliation must not overwrite",
        ),
        (
            {MAINTENANCE.upper(): OTHER_GRANTS}, MAINTENANCE,
            "Maintenance reconciliation must not overwrite",
        ),
        (
            {CURATOR: CURATOR_GRANTS, CURATOR.upper(): CURATOR_GRANTS}, MAINTENANCE,
            "Curator grant reconciliation must not overwrite",
        ),
        (
            {OTHER: OTHER_GRANTS, OTHER.upper(): CURATOR_GRANTS}, MAINTENANCE,
            "Live API grants must not contain case-insensitive duplicate subjects",
        ),
        ({}, CURATOR.upper(), "The proposal-only curator cannot also be the maintenance"),
    ],
)
def test_actual_resource_preconditions_reject_conflicts_before_writing(
    tmp_path, grants, maintenance, message,
):
    _render(tmp_path, grants=grants, maintenance=maintenance)
    _install_plan_fixture(tmp_path)
    plan = _plan_fixture(tmp_path)
    assert plan.returncode != 0
    assert message in plan.stderr


@pytest.mark.parametrize(
    ("principal", "valid"),
    [
        (CURATOR, True),
        (CURATOR.upper(), True),
        ("-" * 36, False),
        ("00000000-0000-0000-0000-000000000000", False),
        ("aaaaaaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaa", False),
    ],
)
def test_curator_identity_requires_a_real_uuid(tmp_path, principal, valid):
    variables = (TF / "variables.tf").read_text(encoding="utf-8")
    declaration = 'variable "ontology_curator_mcp_identity"' + variables.split(
        'variable "ontology_curator_mcp_identity"', 1
    )[1].split('variable "ontology_maintenance_principal_id"', 1)[0]
    (tmp_path / "main.tf").write_text(declaration, encoding="utf-8")
    (tmp_path / "inputs.tfvars.json").write_text(json.dumps({
        "ontology_curator_mcp_identity": {
            "principal_id": principal,
            "source_version": "1",
            "definition_sha256": "a" * 64,
        },
    }), encoding="utf-8")
    result = subprocess.run(
        [
            _terraform(), "plan", "-no-color", "-input=false", "-refresh=false",
            "-var-file=inputs.tfvars.json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (result.returncode == 0) is valid
    if not valid:
        assert "Curator MCP identity requires an exact principal UUID" in result.stderr
