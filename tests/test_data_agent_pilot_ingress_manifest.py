"""Static manifest binding; no cloud metadata, credentials or deployment."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "infra/terraform-data-agent-pilot"
for name in ("ingress_control", "verify_hostnames", "ingress_manifest"):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
manifest_parser = sys.modules["ingress_manifest"]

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
        lambda value: value["apps"]["api"].update(id=value["apps"]["api"]["id"].replace(SUBSCRIPTION, "33333333-3333-4333-8333-333333333333")),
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
