"""Source contracts for the inventory gate attestation signing key (no Azure access)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra" / "terraform"
SIGNING = (INFRA / "inventory_attestation_signing.tf").read_text(encoding="utf-8")
JOB = (INFRA / "inventory_publication_job.tf").read_text(encoding="utf-8")
APPS = (INFRA / "container_apps.tf").read_text(encoding="utf-8")
OUTPUTS = (INFRA / "outputs.tf").read_text(encoding="utf-8")

SIGN = "Microsoft.KeyVault/vaults/keys/sign/action"
READ = "Microsoft.KeyVault/vaults/keys/read"


def _resource(kind: str, name: str) -> str:
    start = SIGNING.index(f'resource "{kind}" "{name}" {{')
    end = SIGNING.find("\nresource ", start + 10)
    return SIGNING[start : end if end != -1 else len(SIGNING)]


def _variable(name: str) -> str:
    return SIGNING.split(f'variable "{name}" {{', 1)[1].split("\n}", 1)[0]


def _assignments() -> dict[str, str]:
    return {
        name: _resource("azurerm_role_assignment", name)
        for name in re.findall(r'resource "azurerm_role_assignment" "(\w+)"', SIGNING)
    }


def test_everything_is_off_by_default_and_requires_the_job():
    variable = _variable("enable_inventory_attestation_signing")
    assert "default     = false" in variable
    assert "var.enable_inventory_publication_job" in variable
    assert (
        "inventory_attestation_active = var.enable_inventory_attestation_signing "
        "&& local.inventory_job_dispatch_enabled"
    ) in SIGNING
    for kind in (
        "azapi_resource",
        "azurerm_user_assigned_identity",
        "azurerm_role_definition",
        "azurerm_role_assignment",
    ):
        for body in re.findall(rf'resource "{kind}" "inventory_attestation\w*" {{.*?\n}}\n', SIGNING, re.DOTALL):
            assert "count" in body.split("\n", 2)[1], body[:80]
    assert "inventory_attestation_active ? {" in SIGNING
    assert "} : {}" in SIGNING


def test_key_is_ec_p256_with_sign_and_verify_only():
    key = _resource("azapi_resource", "inventory_attestation_key")
    assert 'type      = "Microsoft.KeyVault/vaults/keys@' in key
    assert 'kty       = "EC"' in key
    assert 'curveName = "P-256"' in key
    assert 'keyOps    = ["sign", "verify"]' in key
    assert "parent_id = azurerm_key_vault.main.id" in key
    assert "exp" not in re.sub(r"#.*", "", key).replace("expir", "")


def test_role_definitions_are_subscription_scoped_with_exact_data_actions():
    signer = _resource("azurerm_role_definition", "inventory_attestation_signer")
    verifier = _resource("azurerm_role_definition", "inventory_attestation_verifier")
    for definition in (signer, verifier):
        assert 'scope       = "/subscriptions/${var.subscription_id}"' in definition
        assert 'assignable_scopes = ["/subscriptions/${var.subscription_id}"]' in definition
        assert "data_actions" in definition
        assert "  actions" not in definition and "not_" not in definition
        assert "*" not in re.sub(r"#.*", "", definition)
    assert re.findall(r'"(Microsoft\.[^"]+)"', signer) == [READ, SIGN]
    assert re.findall(r'"(Microsoft\.[^"]+)"', verifier) == [READ]


def test_signer_is_the_only_assignment_with_sign_and_is_the_dedicated_identity():
    signer_assignments = {
        name: body for name, body in _assignments().items()
        if "azurerm_role_definition.inventory_attestation_signer[0]" in body
    }
    assert list(signer_assignments) == ["inventory_attestation_signer"]
    body = signer_assignments["inventory_attestation_signer"]
    assert "azurerm_user_assigned_identity.inventory_attestation_signer[0].principal_id" in body
    assert "azapi_resource.inventory_attestation_key[0].id" in body


def test_verifier_role_goes_to_the_shared_api_identity_at_key_scope():
    body = _assignments()["inventory_attestation_verifier_api"]
    assert "azurerm_role_definition.inventory_attestation_verifier[0]" in body
    assert "azurerm_user_assigned_identity.apps.principal_id" in body
    assert "scope                            = azapi_resource.inventory_attestation_key[0].id" in body


def test_no_shared_identity_or_deployer_holds_the_signer_role():
    assert set(_assignments()) == {
        "inventory_attestation_signer",
        "inventory_attestation_verifier_api",
    }
    for forbidden in ("ontology_publisher", "ontology_coordinator", "deployer"):
        assert forbidden not in "\n".join(_assignments().values())
    # No other file grants the attestation roles or key access.
    for path in INFRA.glob("*.tf"):
        if path.name == "inventory_attestation_signing.tf":
            continue
        text = path.read_text(encoding="utf-8")
        assert "role_definition.inventory_attestation" not in text, path.name
        for body in re.findall(r'resource "azurerm_role_assignment" "\w+" \{.*?\n\}\n', text, re.DOTALL):
            assert "inventory_attestation" not in body, path.name


def test_roles_are_gated_on_enable_role_assignments_like_the_job_trigger():
    assert (
        "inventory_attestation_roles_active = local.inventory_attestation_active "
        "&& var.enable_role_assignments"
    ) in SIGNING
    for kind, name in (
        ("azurerm_role_definition", "inventory_attestation_signer"),
        ("azurerm_role_definition", "inventory_attestation_verifier"),
        ("azurerm_role_assignment", "inventory_attestation_signer"),
        ("azurerm_role_assignment", "inventory_attestation_verifier_api"),
    ):
        assert "count" in _resource(kind, name) and "inventory_attestation_roles_active ? 1 : 0" in _resource(kind, name)
    assert "inventory_attestation_roles_active ?" in OUTPUTS


def test_job_gets_signer_identity_and_api_gets_key_id_with_mode_off():
    assert 'inventory_attestation_signature_mode = "off"' in SIGNING
    job_env = SIGNING.split("inventory_attestation_job_env =", 1)[1].split("inventory_attestation_api_env", 1)[0]
    api_env = SIGNING.split("inventory_attestation_api_env =", 1)[1]
    for env in (job_env, api_env):
        assert "AIOPS_INVENTORY_ATTESTATION_SIGNING_KEY_ID" in env
        assert "AIOPS_INVENTORY_ATTESTATION_SIGNATURE_MODE    = local.inventory_attestation_signature_mode".replace("    =", " =") in re.sub(r"\s+=", " =", env)
    assert "AIOPS_INVENTORY_ATTESTATION_SIGNER_CLIENT_ID" in job_env
    assert "AIOPS_INVENTORY_ATTESTATION_SIGNER_CLIENT_ID" not in api_env
    assert "inventory_attestation_signer[0].id" in JOB
    assert "for_each = local.inventory_attestation_job_env" in JOB
    assert "for_each = local.inventory_attestation_api_env" in APPS
    assert "inventory_attestation_signer" not in APPS
    assert "api_inventory_attestation_environment_names" in APPS
    # The mode is never anything but off in this change.
    for text in (JOB, APPS, OUTPUTS):
        assert not re.search(r'SIGNATURE_MODE\W+(observe|required)', text)


def test_env_names_match_the_application_settings():
    source = (ROOT / "src/intelligence/inventory/attestation_signing.py").read_text(encoding="utf-8")
    for name in re.findall(r"AIOPS_INVENTORY_ATTESTATION_\w+", SIGNING):
        assert f'"{name}"' in source
