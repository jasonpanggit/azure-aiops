"""The preserve migration must carry only a complete, validated, pinned mapping."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "export_foundry_activation", ROOT / "infra" / "scripts" / "export_foundry_activation.py"
)
exporter = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(exporter)

IDS = ["change", "network"]


def _env(**overrides):
    specialists = {
        "change": {"name": "aiops-change-agent", "version": "2", "source": "validated_promotion"},
        "network": {"name": "aiops-network-agent", "version": "2", "source": "validated_promotion"},
    }
    values = {
        "AIOPS_SPECIALIST_ACTIVATION_SOURCE": "validated_promotion",
        "FOUNDRY_SPECIALISTS_JSON": json.dumps(specialists),
        "FOUNDRY_AGENT_NAME": "operations-copilot",
        "FOUNDRY_AGENT_VERSION": "3",
    }
    values.update(overrides)
    return [{"name": key, "value": value} for key, value in values.items()]


def test_exports_the_exact_running_mapping() -> None:
    payload = exporter.build_preserved_activation(_env(), IDS)
    assert payload["foundry_specialist_activation_target"] == "preserve"
    activation = payload["foundry_preserved_activation"]
    assert activation["activation_source"] == "validated_promotion"
    assert activation["coordinator"] == {
        "name": "operations-copilot", "version": "3", "source": "coordinator_pinned",
    }
    assert activation["specialists"]["network"]["version"] == "2"


@pytest.mark.parametrize(
    "overrides",
    [
        {"AIOPS_SPECIALIST_ACTIVATION_SOURCE": "legacy_unversioned"},
        {"FOUNDRY_SPECIALISTS_JSON": "{}"},
        {"FOUNDRY_SPECIALISTS_JSON": "not json"},
        {"FOUNDRY_AGENT_VERSION": ""},
        {
            "FOUNDRY_SPECIALISTS_JSON": json.dumps({
                "change": {"name": "a", "version": "", "source": "validated_promotion"},
                "network": {"name": "b", "version": "2", "source": "validated_promotion"},
            })
        },
        {
            "FOUNDRY_SPECIALISTS_JSON": json.dumps({
                "change": {"name": "a", "version": "2", "source": "candidate"},
                "network": {"name": "b", "version": "2", "source": "validated_promotion"},
            })
        },
    ],
)
def test_refuses_unpinned_or_incomplete_mappings(overrides) -> None:
    with pytest.raises(exporter.ExportError):
        exporter.build_preserved_activation(_env(**overrides), IDS)


def test_manifest_ids_match_the_terraform_specialist_set() -> None:
    manifest = json.loads((ROOT / "src/operations/specialists.v1.json").read_text())
    assert exporter.manifest_specialist_ids() == sorted(item["id"] for item in manifest["specialists"])


def test_terraform_preserve_is_explicit_validated_and_never_default() -> None:
    variables = (ROOT / "infra/terraform/variables.tf").read_text()
    foundry = (ROOT / "infra/terraform/foundry.tf").read_text()
    assert 'default     = "legacy"' in variables.split('variable "foundry_specialist_activation_target"', 1)[1][:400]
    assert '"preserve"' in variables
    assert "foundry_preserve_valid" in foundry
    assert "!local.foundry_preserve_selected || local.foundry_preserve_valid" in foundry
