"""Source contracts for isolated inventory producer release configuration."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra" / "terraform"
SOURCE = (INFRA / "inventory_publication_job.tf").read_text(encoding="utf-8")


def _variable(name: str) -> str:
    return SOURCE.split(f'variable "{name}" {{', 1)[1].split("\n}", 1)[0]


def test_producer_defaults_remain_manual_without_native_or_refresh_opt_in():
    assert 'default     = ""' in _variable("inventory_publication_schedule")
    assert "default     = false" in _variable(
        "inventory_publication_native_registry_mapping",
    )
    assert "default = null" in _variable("inventory_publication_graph_refresh_target")
    assert "var.inventory_publication_graph_refresh_target == null ? {}" in SOURCE
    assert 'var.inventory_publication_schedule == "" ? [1] : []' in SOURCE
    assert 'var.inventory_publication_schedule != "" ? [1] : []' in SOURCE


def test_refresh_target_is_atomic_and_validated_before_runtime():
    target = _variable("inventory_publication_graph_refresh_target")
    assert "workspace_id" in target and "graph_model_id" in target
    assert "type = object({" in target
    assert "can(regex(" in target and "alltrue([" in target
    assert "var.inventory_publication_graph_refresh_target == null ? true" in target
    assert "AIOPS_GRAPH_REFRESH_WORKSPACE_ID" in SOURCE
    assert "AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID" in SOURCE
    assert 'for_each = local.inventory_publication_graph_refresh_env' in SOURCE
    assert "name  = env.key" in SOURCE and "value = env.value" in SOURCE


def test_native_pair_opt_in_never_enables_definition_publication():
    config = SOURCE.split("inventory_publication_runtime_config =", 1)[1].split(
        "inventory_publication_graph_refresh_env =", 1,
    )[0]
    assert "merge(local.fabric_publisher_runtime_config" in config
    assert "var.inventory_publication_native_registry_mapping ? false" in config
    assert config.count('var.inventory_publication_native_registry_mapping ? ""') == 2
    assert "native_registry_mapping = var.inventory_publication_native_registry_mapping" in config
    assert "jsonencode({ fabric = local.inventory_publication_runtime_config })" in SOURCE


def test_image_pin_is_immutable_and_changes_only_inventory_job():
    image = _variable("inventory_publication_image_digest")
    assert 'default     = ""' in image
    assert "^sha256:[0-9a-f]{64}$" in image
    assert "local.inventory_publication_image" in SOURCE
    # The API requires the gate's attestation, so the job never runs a fallback image.
    assert "!var.enable_inventory_publication_job || var.inventory_publication_image_digest != \"\"" in image
    image_local = SOURCE.split("inventory_publication_image =", 1)[1].split("\n", 1)[0]
    assert "ontology_discovery_image" not in image_local and "?" not in image_local
    assert "var.api_image_repository}@${var.inventory_publication_image_digest}" in SOURCE
    consumers = {
        path.name for path in INFRA.glob("*.tf")
        if "var.inventory_publication_image_digest" in path.read_text()
        or "local.inventory_publication_runtime_config" in path.read_text()
        or "local.inventory_publication_graph_refresh_env" in path.read_text()
    }
    assert consumers == {"inventory_publication_job.tf"}


def test_job_keeps_finite_single_replica_execution_and_publisher_identity():
    assert "replica_timeout_in_seconds   = 3600" in SOURCE
    assert "replica_retry_limit          = 0" in SOURCE
    assert SOURCE.count("parallelism              = 1") == 2
    assert SOURCE.count("replica_completion_count = 1") == 2
    assert "azurerm_user_assigned_identity.ontology_publisher.id" in SOURCE
    assert '["python", "-m", "intelligence.inventory.publication_cli"]' in SOURCE
    assert "ignore_changes" not in SOURCE


def test_dev_overlay_preserves_reviewed_live_release_not_generic_defaults():
    profile = (INFRA / "environments/dev.native-ontology.tfvars").read_text()
    assert '"F8"' in profile
    assert '"30 14 * * *"' in profile
    assert "inventory_publication_native_registry_mapping" in profile
    assert "sha256:fbb773f73cfe115c2720b9c49a3353fe95b0a7ac24cbaa4621d04aa58d8762f9" in profile
    assert 'workspace_id   = "2c1fea36-104d-4c26-86db-12e09e432b41"' in profile
    assert 'graph_model_id = "e4aa8669-82d3-4ef4-9241-47252fca23fd"' in profile
    assert "enable_fabric_ontology_item" not in profile
    assert "enable_fabric_publisher_ontology_item" not in profile


def test_job_start_is_scoped_to_the_job_and_not_the_shared_apps_identity():
    assert "Microsoft.App/jobs/start/action" in SOURCE
    assert (
        "scope                            = azurerm_container_app_job.inventory_publication[0].id"
        in SOURCE
    )
    assert (
        "principal_id                     = azurerm_user_assigned_identity.inventory_job_trigger[0].principal_id"
        in SOURCE
    )
    assert "apps.principal_id" not in SOURCE.split(
        'resource "azurerm_role_definition" "inventory_job_trigger"', 1
    )[1].split('resource "azurerm_role_assignment" "inventory_publisher_key_vault"', 1)[0]


def test_api_dispatches_with_the_trigger_identity_only_when_the_job_exists():
    apps = (INFRA / "container_apps.tf").read_text(encoding="utf-8")
    api = apps.split('resource "azurerm_container_app" "api"', 1)[1].split(
        'resource "azurerm_container_app" "web"', 1
    )[0]
    assert "inventory_job_trigger[0].id" in api
    assert "AIOPS_INVENTORY_PUBLICATION_JOB_ID" in api
    assert "AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID" in api
    assert "local.inventory_job_dispatch_enabled" in api


def test_publication_job_is_product_only_with_inventory_identity():
    assert "inventory_publication_mode" not in SOURCE
    assert "AIOPS_INVENTORY_PUBLICATION_MODE" not in SOURCE
    assert "legacy_full_sync_rollback" not in SOURCE
    assert 'AIOPS_IDENTITY_SOURCE = "inventory"' in SOURCE
    assert 'for_each = local.inventory_publication_product_env' in SOURCE
    bootstrap = _variable("inventory_publication_domain_bootstrap_source_generation")
    assert 'default     = ""' in bootstrap and "can(regex(" in bootstrap


def test_domain_refresh_job_is_opt_in_and_requires_a_reviewed_image_and_graph_target():
    job = (INFRA / "domain_refresh_job.tf").read_text(encoding="utf-8")
    assert "default     = false" in job.split('variable "enable_domain_refresh_job"', 1)[1].split("}", 1)[0]
    assert "domain_refresh_image_digest" in job and "sha256:[0-9a-f]{64}" in job
    assert 'command = ["python", "-m", "fabric.domain_refresh"]' in job
    assert "AIOPS_IDENTITY_SOURCE" in job and '"inventory"' in job


def test_job_resources_are_variables_defaulting_to_the_reviewed_sizing():
    assert "default     = 2" in _variable("inventory_publication_cpu")
    assert 'default     = "4Gi"' in _variable("inventory_publication_memory")
    assert "cpu     = var.inventory_publication_cpu" in SOURCE
    assert "memory  = var.inventory_publication_memory" in SOURCE


def test_api_declares_the_inventory_reader_environment():
    apps = (INFRA / "container_apps.tf").read_text(encoding="utf-8")
    variables = (INFRA / "variables.tf").read_text(encoding="utf-8")
    # The software group reader flag was retired with the in-memory reader: it is
    # no longer emitted, managed or a Terraform input, so a live app template that
    # still carries it is preserved verbatim as a live-only setting.
    assert "AIOPS_INVENTORY_SOFTWARE_READER" not in apps
    assert "api_inventory_software_reader" not in variables
    assert "api_inventory_software_reader" not in apps
    # Inventory identity reads are SQL-native whenever Fabric SQL is configured: the
    # reader stage and canary settings were retired and are no longer Terraform inputs.
    for retired in ("AIOPS_INVENTORY_READER_STAGE", "AIOPS_INVENTORY_CANARY_SCOPES"):
        assert retired not in apps
    for retired in ("api_inventory_reader_stage", "api_inventory_canary_scopes"):
        assert retired not in variables
        assert retired not in apps
    # The staged ontology-rows reader toggle was cut over to the published product.
    assert "ONTOLOGY_ROWS_READER_STAGE" not in apps
    assert "ontology_rows_reader_stage" not in variables


def test_gate_mode_is_a_job_only_input_that_accepts_only_enforce():
    gate = _variable("inventory_publication_gate_mode")
    assert 'default     = "enforce"' in gate
    assert 'condition     = var.inventory_publication_gate_mode == "enforce"' in gate
    assert '"record"' not in gate.split("validation", 1)[1] and '"off"' not in gate.split("validation", 1)[1]
    assert "AIOPS_INVENTORY_PUBLISHER_GATE_MODE = var.inventory_publication_gate_mode" in SOURCE
    consumers = {
        path.name for path in INFRA.glob("*.tf")
        if "inventory_publication_gate_mode" in path.read_text()
        or "AIOPS_INVENTORY_PUBLISHER_GATE_MODE" in path.read_text()
    }
    assert consumers == {"inventory_publication_job.tf"}
    assert "enforce" not in (INFRA / "environments/dev.native-ontology.tfvars").read_text()


def test_exposure_history_mode_is_a_job_only_validated_input_defaulting_to_slim():
    mode = _variable("inventory_publication_exposure_history_mode")
    assert 'default     = "slim"' in mode
    assert 'contains(["legacy", "slim", "shadow"], var.inventory_publication_exposure_history_mode)' in mode
    assert "FABRIC_EXPOSURE_HISTORY_MODE = var.inventory_publication_exposure_history_mode" in SOURCE
    consumers = {
        path.name for path in INFRA.glob("*.tf")
        if "FABRIC_EXPOSURE_HISTORY_MODE" in path.read_text()
    }
    assert consumers == {"inventory_publication_job.tf"}


def test_exposure_observation_dedupe_is_a_job_only_validated_input_defaulting_to_off():
    dedupe = _variable("inventory_publication_exposure_observation_dedupe")
    assert 'default     = "off"' in dedupe
    assert 'contains(["off", "shadow", "on"], var.inventory_publication_exposure_observation_dedupe)' in dedupe
    assert (
        "FABRIC_EXPOSURE_OBSERVATION_DEDUPE = var.inventory_publication_exposure_observation_dedupe"
        in SOURCE
    )
    consumers = {
        path.name for path in INFRA.glob("*.tf")
        if "FABRIC_EXPOSURE_OBSERVATION_DEDUPE" in path.read_text()
    }
    assert consumers == {"inventory_publication_job.tf"}
    # Not enabled by any committed environment file.
    for path in [*INFRA.rglob("*.tfvars"), *INFRA.rglob("*.tfvars.example")]:
        assert "inventory_publication_exposure_observation_dedupe" not in path.read_text(encoding="utf-8")


_ASSIGNMENT = re.compile(r"^\s*([A-Za-z0-9_]+)\s*=\s*(.+?)\s*$", re.MULTILINE)


def release_configuration_problems(name: str, text: str) -> list[str]:
    """Reasons a release variable file would let the job undo attestation enforcement."""
    values = {key: value.strip().strip('"') for key, value in _ASSIGNMENT.findall(text)}
    problems = []
    mode = values.get("inventory_publication_gate_mode")
    if mode is not None and mode != "enforce":
        problems.append(f"{name}: inventory_publication_gate_mode must be enforce, not {mode}")
    if values.get("enable_inventory_publication_job") == "true" and not re.fullmatch(
        r"sha256:[0-9a-f]{64}", values.get("inventory_publication_image_digest", "")
    ):
        problems.append(f"{name}: the enabled inventory job requires an immutable image digest")
    return problems


def test_no_committed_release_configuration_weakens_the_job():
    problems = []
    for path in sorted(INFRA.rglob("*.tfvars")) + sorted(INFRA.rglob("*.tfvars.example")):
        problems += release_configuration_problems(path.name, path.read_text(encoding="utf-8"))
    assert problems == []


def test_the_release_check_rejects_record_off_and_a_missing_digest():
    digest = "sha256:" + "a" * 64
    assert release_configuration_problems("ok", f'inventory_publication_gate_mode = "enforce"\n'
        f'enable_inventory_publication_job = true\ninventory_publication_image_digest = "{digest}"') == []
    for mode in ("record", "off", "shadow", ""):
        assert release_configuration_problems("bad", f'inventory_publication_gate_mode = "{mode}"')
    assert release_configuration_problems("bad", "enable_inventory_publication_job = true")
    assert release_configuration_problems(
        "bad", 'enable_inventory_publication_job = true\ninventory_publication_image_digest = ""'
    )
