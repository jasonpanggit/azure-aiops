"""Terraform contract for the inventory publication gate alerts."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
ALERTING = (ROOT / "infra/terraform/alerting.tf").read_text(encoding="utf-8")
VARIABLES = (ROOT / "infra/terraform/variables.tf").read_text(encoding="utf-8")
RESOURCE = 'resource "azurerm_monitor_scheduled_query_rules_alert_v2" "'


def _block(name: str) -> str:
    start = ALERTING.index(f'{RESOURCE}{name}"')
    end = ALERTING.find("\nresource ", start + 1)
    return ALERTING[start : end if end != -1 else len(ALERTING)]


def _variable(name: str) -> str:
    start = VARIABLES.index(f'variable "{name}"')
    end = VARIABLES.find("\nvariable ", start + 1)
    return VARIABLES[start : end if end != -1 else len(VARIABLES)]


def test_outcome_alert_targets_job_local_and_non_success_marker() -> None:
    block = _block("inventory_publication_outcome")

    assert "count                 = local.inventory_publication_job_alerts_enabled ? 1 : 0" in block
    assert "severity              = 2" in block
    assert "azurerm_log_analytics_workspace.main.id" in block
    assert "ContainerAppConsoleLogs_CL" in block
    assert '== "${local.inventory_publication_job_name}"' in block
    assert 'Log_s contains "inventory_publication_outcome outcome=" and not(Log_s contains "outcome=success")' in block
    assert '"outcome\\": \\"success\\"' in block
    assert "action_groups = [local.alert_action_group_id]" in block
    assert "local.inventory_publication_alert_frequency" in block
    assert "local.inventory_publication_alert_window" in block


def test_job_failed_alert_uses_system_logs_for_the_job() -> None:
    block = _block("inventory_publication_job_failed")

    assert "count                 = local.inventory_publication_job_alerts_enabled ? 1 : 0" in block
    assert "severity              = 2" in block
    assert "ContainerAppSystemLogs_CL" in block
    assert "${local.inventory_publication_job_name}" in block
    assert "has exited with status Failed" in block
    assert "has a failed container" in block
    assert "DeadlineExceeded" in block
    assert "action_groups = [local.alert_action_group_id]" in block


def test_unattested_alert_targets_api_app_with_severity_one() -> None:
    block = _block("inventory_generation_unattested")

    assert "count                 = local.inventory_publication_alerts_enabled ? 1 : 0" in block
    assert "severity              = 1" in block
    assert '== "${local.inventory_api_app_name}"' in block
    assert 'Log_s contains "inventory_generation_unattested"' in block
    assert "action_groups = [local.alert_action_group_id]" in block


def test_staleness_alert_is_off_unless_hours_are_configured() -> None:
    block = _block("inventory_publication_stale")

    assert "local.inventory_publication_job_alerts_enabled && var.inventory_publication_staleness_hours > 0" in block
    assert '"outcome\\": \\"success\\"' in block
    assert "Successes == 0" in block
    assert "local.inventory_publication_stale_window" in block
    assert re.search(r"default\s+=\s+0\b", _variable("inventory_publication_staleness_hours"))


def test_alerts_share_the_existing_alerting_gate_and_resolve_names_from_resources() -> None:
    assert re.search(
        r"inventory_publication_alerts_enabled = \(\s*local\.alerting_enabled && var\.enable_inventory_publication_alerts\s*\)",
        ALERTING,
    )
    assert re.search(
        r"inventory_publication_job_alerts_enabled = \(\s*local\.inventory_publication_alerts_enabled && local\.inventory_job_dispatch_enabled\s*\)",
        ALERTING,
    )
    assert '"${local.base}-inventory-publication"' in ALERTING
    assert 'inventory_api_app_name         = "${local.base}-api"' in ALERTING
    assert re.search(
        r"variable \"enable_inventory_publication_alerts\" \{.*?default\s+=\s+true",
        VARIABLES,
        re.DOTALL,
    )
    for name in (
        "inventory_publication_alert_evaluation_minutes",
        "inventory_publication_alert_window_minutes",
    ):
        assert f'variable "{name}"' in VARIABLES
    # The rules must not introduce a new receiver or touch API/job templates.
    new_section = ALERTING.split("# Inventory publication gate alerts", 1)[1]
    assert "azurerm_monitor_action_group" not in new_section
    # No reference to the API app or job resources at all: the rules must be applicable with
    # -target without pulling those (and their unrelated changes) into the plan.
    assert "azurerm_container_app" not in new_section
