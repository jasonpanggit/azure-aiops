"""Synthetic-only tests for pilot ingress manifest binding; no cloud access."""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

manifest_parser = importlib.import_module("infra.terraform-data-agent-pilot.ingress_manifest")

SUBSCRIPTION = "11111111-1111-4111-8111-111111111111"
ROOT_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/pilot/providers/Microsoft.App"
MANIFEST = {
    "environment_id": f"{ROOT_ID}/managedEnvironments/environment",
    "environment_default_domain": "environment.example.invalid",
    "location": "eastus",
    "apps": {
        "api": {
            "id": f"{ROOT_ID}/containerApps/pilot-api",
            "name": "pilot-api",
            "external_fqdn": "pilot-api.environment.example.invalid",
            "target_port": 8080,
        },
        "web": {
            "id": f"{ROOT_ID}/containerApps/pilot-web",
            "name": "pilot-web",
            "external_fqdn": "pilot-web.environment.example.invalid",
            "target_port": 3000,
        },
    },
}


def _bytes(value):
    return json.dumps(value, separators=(",", ":")).encode()


def _parse(raw):
    return manifest_parser.parse_manifest(raw, hashlib.sha256(raw).hexdigest())


def test_manifest_binds_exact_bytes_and_distinct_app_targets():
    raw = _bytes(MANIFEST)
    result = _parse(raw)
    assert result.sha256 == hashlib.sha256(raw).hexdigest()
    assert result.api.resource_id == MANIFEST["apps"]["api"]["id"]
    assert result.target("web").port == 3000
    assert result.api.environment_id == result.web.environment_id
    with pytest.raises(ValueError):
        result.target("other")
    with pytest.raises(ValueError, match="hash mismatch"):
        manifest_parser.parse_manifest(raw + b" ", result.sha256)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value["apps"]["api"].update(target_port=True),
        lambda value: value["apps"]["api"].update(target_port=65536),
        lambda value: value["apps"]["web"].update(id=value["apps"]["api"]["id"]),
        lambda value: value["apps"]["api"].update(external_fqdn="other.example.invalid"),
        lambda value: value["apps"]["api"].update(
            id=value["apps"]["api"]["id"].replace(
                SUBSCRIPTION, "33333333-3333-4333-8333-333333333333"
            )
        ),
        lambda value: value.update(location="west us"),
        lambda value: value.update(unreviewed="anything"),
        lambda value: value["apps"]["api"].update(unreviewed="anything"),
    ],
)
def test_invalid_manifest_is_rejected_before_target_creation(mutate):
    value = deepcopy(MANIFEST)
    mutate(value)
    with pytest.raises(ValueError, match="Invalid pilot ingress manifest"):
        _parse(_bytes(value))


@pytest.mark.parametrize(
    "raw",
    [b'{"location":"eastus","location":"westus"}', b"\xff", b" " * 65537],
)
def test_duplicate_invalid_or_oversized_manifest_is_rejected(raw):
    with pytest.raises(ValueError):
        _parse(raw)


def test_manifest_hash_must_be_a_canonical_digest():
    with pytest.raises(ValueError):
        manifest_parser.parse_manifest(_bytes(MANIFEST), "abc")


def test_module_imports_from_repository_root_without_preloading_siblings():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import importlib, sys; importlib.import_module("
                "'infra.terraform-data-agent-pilot.ingress_manifest'); "
                "sys.path.insert(0, 'infra/terraform-data-agent-pilot'); "
                "importlib.import_module('ingress_manifest')"
            ),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("bare_first", [False, True])
def test_target_type_is_shared_across_import_paths(bare_first):
    root = Path(__file__).resolve().parents[1]
    script = """
import hashlib, importlib, sys
sys.path.insert(0, 'infra/terraform-data-agent-pilot')
names = ['ingress_target', 'infra.terraform-data-agent-pilot.ingress_target']
if sys.argv[1] == 'qualified-first':
    names.reverse()
first, second = (importlib.import_module(name) for name in names)
manifest = importlib.import_module('infra.terraform-data-agent-pilot.ingress_manifest')
canonical = importlib.import_module('infra.data_agent_pilot.ingress_target')
assert first.AppTarget is second.AppTarget is manifest.AppTarget is canonical.AppTarget
raw = sys.stdin.buffer.read()
target = manifest.parse_manifest(raw, hashlib.sha256(raw).hexdigest()).api
assert isinstance(target, first.AppTarget)
assert target == second.AppTarget(**vars(target))
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, "bare-first" if bare_first else "qualified-first"],
        cwd=root,
        input=_bytes(MANIFEST).decode(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_json_recursion_failure_becomes_invalid_manifest(monkeypatch):
    def too_deep(*args, **kwargs):
        raise RecursionError("nested")

    raw = _bytes(MANIFEST)
    monkeypatch.setattr(manifest_parser.json, "loads", too_deep)
    with pytest.raises(ValueError, match="Invalid pilot ingress manifest"):
        _parse(raw)


def test_deeply_nested_json_is_rejected():
    raw = b"[" * 2000 + b"0" + b"]" * 2000
    with pytest.raises(ValueError, match="Invalid pilot ingress manifest"):
        _parse(raw)


def test_documented_hostname_audit_schema_is_distinct_from_control_manifest():
    root = Path(__file__).resolve().parents[1]
    documentation = (root / "docs/data-agent-pilot-hostname-audit.md").read_text()
    hostname_manifest = json.loads(documentation.split("```json\n")[1].split("```", 1)[0])
    with pytest.raises(ValueError, match="location and target_port"):
        _parse(_bytes(hostname_manifest))
