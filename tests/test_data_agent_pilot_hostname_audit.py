"""Offline tests for comparing pilot ingress metadata."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import audit_data_agent_pilot_hostnames as audit

ROOT = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot"
ENVIRONMENT = f"{ROOT}/providers/Microsoft.App/managedEnvironments/environment"
DOMAIN = "environment.example.invalid"


def _metadata(phase):
    manifest = {"environment_id": ENVIRONMENT, "environment_default_domain": DOMAIN, "apps": {}}
    observed = {
        "environment": {
            "id": ENVIRONMENT,
            "properties": {"defaultDomain": DOMAIN, "vnetConfiguration": {"internal": True}},
        },
        "apps": {},
    }
    for role in ("api", "web"):
        name = f"pilot-{role}"
        app_id = f"{ROOT}/providers/Microsoft.App/containerApps/{name}"
        fqdn = f"{name}.{DOMAIN}"
        manifest["apps"][role] = {"id": app_id, "name": name, "external_fqdn": fqdn}
        observed["apps"][role] = {
            "id": app_id,
            "name": name,
            "type": "Microsoft.App/containerApps",
            "properties": {
                "managedEnvironmentId": ENVIRONMENT,
                "configuration": {
                    "ingress": (
                        {"fqdn": fqdn, "external": True, "targetPort": 3000,
                         "transport": "auto", "traffic": [{"weight": 100}]}
                        if phase == "external" else None
                    ),
                },
            },
        }
    return manifest, observed


@pytest.mark.parametrize("phase", ["absent", "external"])
def test_matching_metadata_is_accepted(phase):
    manifest, observed = _metadata(phase)
    assert audit.verify_hostnames(manifest, observed, phase)


@pytest.mark.parametrize("fault", ["wrong_app", "wrong_environment", "alias", "missing"])
def test_rejects_mismatched_metadata(fault):
    manifest, observed = _metadata("absent")
    if fault == "wrong_app":
        observed["apps"]["api"]["id"] = observed["apps"]["web"]["id"]
    elif fault == "wrong_environment":
        observed["apps"]["web"]["properties"]["managedEnvironmentId"] += "-other"
    elif fault == "alias":
        manifest["apps"]["web"]["external_fqdn"] = f"pilot-web.other.{DOMAIN}"
    else:
        del observed["apps"]["api"]["properties"]["configuration"]
    assert not audit.verify_hostnames(manifest, observed, "absent")


@pytest.mark.parametrize(
    "ingress",
    [None, {"fqdn": f"pilot-api.internal.{DOMAIN}", "external": True},
     {"fqdn": f"pilot-api.{DOMAIN}", "external": "true"},
     {"fqdn": f"pilot-api.{DOMAIN}", "external": False},
     {"fqdn": f"pilot-api.{DOMAIN}"}],
)
def test_external_mode_requires_expected_hostname_and_boolean(ingress):
    manifest, observed = _metadata("external")
    observed["apps"]["api"]["properties"]["configuration"]["ingress"] = ingress
    assert not audit.verify_hostnames(manifest, observed, "external")


@pytest.mark.parametrize(
    ("fqdn", "external"),
    [(f"pilot-web.internal.{DOMAIN}", False), (f"pilot-web.{DOMAIN}", True)],
)
def test_absent_mode_rejects_any_ingress(fqdn, external):
    manifest, observed = _metadata("absent")
    observed["apps"]["web"]["properties"]["configuration"]["ingress"] = {
        "fqdn": fqdn,
        "external": external,
    }
    assert not audit.verify_hostnames(manifest, observed, "absent")


def test_external_ingress_does_not_assert_public_reachability(capsys, monkeypatch):
    manifest, observed = _metadata("external")
    assert observed["environment"]["properties"]["vnetConfiguration"]["internal"] is True
    raw = json.dumps(manifest).encode()
    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: io.BytesIO(raw))
    monkeypatch.setattr(sys, "argv", ["audit", "external", "manifest.json", hashlib.sha256(raw).hexdigest()])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(observed).encode())))
    assert audit.main() == 0
    assert "no reachability" in capsys.readouterr().out


def test_environment_id_aliases_must_agree():
    manifest, observed = _metadata("external")
    props = observed["apps"]["api"]["properties"]
    props["environmentId"] = ENVIRONMENT.upper()
    assert audit.verify_hostnames(manifest, observed, "external")
    props["environmentId"] += "-other"
    assert not audit.verify_hostnames(manifest, observed, "external")


def test_absent_ingress_property_is_accepted():
    manifest, observed = _metadata("absent")
    del observed["apps"]["api"]["properties"]["configuration"]["ingress"]
    assert audit.verify_hostnames(manifest, observed, "absent")


def test_documented_arm_examples_match():
    documentation = (
        Path(__file__).resolve().parents[1] / "docs/data-agent-pilot-hostname-audit.md"
    ).read_text()
    examples = documentation.split("```json\n")
    manifest, observed = [
        json.loads(section.split("```", 1)[0]) for section in examples[1:]
    ]
    assert audit.verify_hostnames(manifest, observed, "external")


def test_cli_checks_manifest_hash_and_rejects_duplicate_and_oversized_input(monkeypatch, capsys):
    manifest, observed = _metadata("absent")
    raw = json.dumps(manifest).encode()
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: io.BytesIO(raw))

    def run(expected_hash, input_bytes):
        monkeypatch.setattr(sys, "argv", ["audit", "absent", "manifest.json", expected_hash])
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(input_bytes)))
        return audit.main()

    valid = json.dumps(observed).encode()
    assert run(digest, valid) == 0
    assert "no reachability, live-state, security or deployment claim" in capsys.readouterr().out
    assert run("0" * 64, valid) == 1
    assert run(digest, valid.replace(b'"apps":', b'"apps": {}, "apps":', 1)) == 1
    assert run(digest, b" " * 65537) == 1
    assert run(digest, b"secret-sentinel") == 1
    output = capsys.readouterr()
    assert "secret-sentinel" not in output.out + output.err
