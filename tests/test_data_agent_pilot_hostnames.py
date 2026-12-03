"""Synthetic tests for the pilot hostname gate."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "infra/terraform-data-agent-pilot/verify_hostnames.py"
spec = importlib.util.spec_from_file_location("pilot_hostname_gate", SCRIPT)
assert spec is not None and spec.loader is not None
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

ROOT = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot"
ENVIRONMENT = f"{ROOT}/providers/Microsoft.App/managedEnvironments/environment"
DOMAIN = "environment.example.invalid"


def _fixtures(phase):
    manifest = {"environment_id": ENVIRONMENT, "environment_default_domain": DOMAIN, "apps": {}}
    observed = {"environment_id": ENVIRONMENT, "environment_default_domain": DOMAIN, "apps": {}}
    for role in ("api", "web"):
        name = f"pilot-{role}"
        app_id = f"{ROOT}/providers/Microsoft.App/containerApps/{name}"
        public = f"{name}.{DOMAIN}"
        manifest["apps"][role] = {"id": app_id, "name": name, "external_fqdn": public}
        observed["apps"][role] = {
            "id": app_id,
            "name": name,
            "environment_id": ENVIRONMENT,
            "ingress": {"fqdn": public, "external": True} if phase == "external" else None,
        }
    return manifest, observed


@pytest.mark.parametrize("phase", ["private", "external"])
def test_valid_hostnames_are_bound_to_actual_environment(phase):
    manifest, observed = _fixtures(phase)
    assert gate.verify_hostnames(manifest, observed, phase)


@pytest.mark.parametrize(
    "change",
    ["internal_ingress", "public_ingress", "wrong_app", "wrong_environment", "missing", "alias"],
)
def test_hostname_mismatches_fail_closed(change):
    manifest, observed = _fixtures("private")
    if change in {"internal_ingress", "public_ingress"}:
        observed["apps"]["web"]["ingress"] = {
            "fqdn": f"pilot-web.internal.{DOMAIN}",
            "external": change == "public_ingress",
        }
    elif change == "wrong_app":
        observed["apps"]["api"]["id"] = observed["apps"]["web"]["id"]
    elif change == "wrong_environment":
        observed["apps"]["web"]["environment_id"] += "-other"
    elif change == "missing":
        del observed["apps"]["api"]["ingress"]
    else:
        manifest["apps"]["web"]["external_fqdn"] = f"pilot-web.other.{DOMAIN}"
    assert not gate.verify_hostnames(manifest, observed, "private")


def test_manifest_hash_and_duplicate_input_are_rejected(tmp_path):
    manifest, observed = _fixtures("private")
    manifest_path = tmp_path / "manifest.json"
    raw = json.dumps(manifest).encode()
    manifest_path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()

    def run(hash_value, payload):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "private", str(manifest_path), hash_value],
            input=payload,
            capture_output=True,
            check=False,
        )

    assert run(digest, json.dumps(observed).encode()).returncode == 0
    assert run("0" * 64, json.dumps(observed).encode()).returncode == 1
    duplicate = copy.deepcopy(observed)
    payload = json.dumps(duplicate).replace('"apps":', '"apps": {}, "apps":', 1).encode()
    assert run(digest, payload).returncode == 1
    assert run(digest, b" " * 65537).returncode == 1


def test_external_mode_cannot_accept_internal_observation():
    manifest, observed = _fixtures("private")
    assert not gate.verify_hostnames(manifest, observed, "external")


@pytest.mark.parametrize(
    "ingress",
    [
        {"fqdn": f"pilot-api.internal.{DOMAIN}", "external": True},
        {"fqdn": f"pilot-api.{DOMAIN}", "external": False},
        {"fqdn": f"pilot-api.{DOMAIN}", "external": "true"},
        {"fqdn": f"pilot-api.{DOMAIN}"},
    ],
)
def test_external_mode_requires_actual_public_hostname_and_boolean(ingress):
    manifest, observed = _fixtures("external")
    observed["apps"]["api"]["ingress"] = ingress
    assert not gate.verify_hostnames(manifest, observed, "external")
