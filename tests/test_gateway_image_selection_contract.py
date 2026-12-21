"""Static gateway image contracts; these do not execute Terraform."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

TERRAFORM = Path(__file__).resolve().parents[1] / "infra" / "terraform"


def _one(pattern: str, source: str) -> str:
    matches = re.findall(pattern, source, re.MULTILINE | re.DOTALL)
    assert len(matches) == 1, f"Expected exactly one match: {pattern}"
    return matches[0]


def _variable(name: str) -> str:
    source = (TERRAFORM / "variables.tf").read_text(encoding="utf-8")
    return _one(rf'^variable "{name}" \{{\n(.*?)^\}}', source)


@pytest.mark.parametrize(
    ("name", "kind", "default"),
    [
        ("deploy_images", "bool", "false"),
        ("image_tag", "string", '"v1"'),
        ("mcp_server_image_digest", "string", '""'),
        ("azure_mcp_image_digest", "string", '""'),
    ],
)
def test_image_input_defaults(name: str, kind: str, default: str) -> None:
    variable = _variable(name)
    assert _one(r"^\s*type\s*=\s*(\S+)[ \t]*$", variable) == kind
    assert _one(r"^\s*default\s*=\s*(\S+)[ \t]*$", variable) == default


@pytest.mark.parametrize("name", ["mcp_server_image_digest", "azure_mcp_image_digest"])
def test_gateway_digest_validation_contract(name: str) -> None:
    variable = _variable(name)
    validation = _one(r"^  validation \{\n(.*?)^  \}", variable)
    condition = _one(r"^    condition\s*=\s*([^\n]+)$", validation)
    assert condition == f'var.{name} == "" || can(regex("^sha256:[0-9a-f]{{64}}$", var.{name}))'


@pytest.mark.parametrize(
    ("filename", "resource", "container", "digest", "repository"),
    [
        ("mcp_server.tf", "mcp_server", "mcp-server", "mcp_server_image_digest", "mcp-server"),
        ("azure_mcp_server.tf", "azure_mcp", "azure-mcp", "azure_mcp_image_digest", "azure-mcp"),
    ],
)
def test_gateway_container_image_expression(
    filename: str, resource: str, container: str, digest: str, repository: str
) -> None:
    source = (TERRAFORM / filename).read_text(encoding="utf-8")
    app = _one(rf'^resource "azurerm_container_app" "{resource}" \{{\n(.*?)^\}}', source)
    template = _one(r"^  template \{\n(.*?)^  \}", app)
    containers = re.findall(r"^    container \{\n(.*?)^    \}", template, re.MULTILINE | re.DOTALL)
    selected = [
        block
        for block in containers
        if re.search(rf'^      name\s*=\s*"{container}"[ \t]*$', block, re.MULTILINE)
    ]
    assert len(selected) == 1
    image = _one(r"^      image\s*=\s*([^\n]+)$", selected[0])
    assert image == (
        f'var.deploy_images ? (var.{digest} != "" ? '
        f'"${{local.registry_server}}/{repository}@${{var.{digest}}}" : '
        f'"${{local.registry_server}}/{repository}:${{var.image_tag}}") : local.placeholder_image'
    )


def test_placeholder_image_contract() -> None:
    source = (TERRAFORM / "container_apps.tf").read_text(encoding="utf-8")
    assert _one(r"^  placeholder_image\s*=\s*([^\n]+)$", source) == (
        '"mcr.microsoft.com/k8se/quickstart:latest"'
    )


def test_registry_server_uses_managed_registry_login_server() -> None:
    source = (TERRAFORM / "container_apps.tf").read_text(encoding="utf-8")
    assert _one(r"^  registry_server\s*=\s*([^\n]+)$", source) == (
        "azurerm_container_registry.main.login_server"
    )
