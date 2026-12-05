"""Source contracts that keep an apply from regressing live-tuned settings."""

from pathlib import Path

INFRA = Path(__file__).resolve().parents[1] / "infra" / "terraform"


def _read(name: str) -> str:
    return (INFRA / name).read_text(encoding="utf-8")


def test_prefetch_schedule_accepts_the_manual_never_firing_cron():
    variables = _read("variables.tf")
    block = variables.split('variable "exposure_prefetch_schedule"', 1)[1].split("\n}", 1)[0]
    assert '== "0 0 30 2 *"' in block
    assert "*/10 * * * *" in block  # the default cadence is unchanged


def test_discovery_job_timeout_is_a_variable_with_the_reviewed_default():
    variables = _read("variables.tf")
    block = variables.split(
        'variable "ontology_discovery_replica_timeout_seconds"', 1
    )[1].split("\n}", 1)[0]
    assert "default     = 900" in block
    job = _read("ontology_discovery_job.tf")
    assert "replica_timeout_in_seconds = var.ontology_discovery_replica_timeout_seconds" in job


def test_acr_pull_scopes_match_the_casing_azure_reports():
    for name in ("azure_mcp_server.tf", "ontology_discovery_job.tf"):
        assert (
            'replace(azurerm_container_registry.main.id, "/resourceGroups/", "/resourcegroups/")'
            in _read(name)
        )
