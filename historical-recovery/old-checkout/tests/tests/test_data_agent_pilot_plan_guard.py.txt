"""Synthetic tests for the pilot Terraform plan guard."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "infra/terraform-data-agent-pilot/review_plan.py"
spec = importlib.util.spec_from_file_location("pilot_plan_guard", SCRIPT)
assert spec is not None and spec.loader is not None
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def _change(address, actions, *, before=None, after=None, unknown=None):
    return {
        "address": address,
        "mode": "managed",
        "change": {
            "actions": actions,
            "before": before,
            "after": after,
            "after_unknown": unknown or {},
        },
    }


def _app(external=None):
    return {
        "ingress": [] if external is None else [{"external_enabled": external, "target_port": 8080}],
        "secret": [{"value": "sensitive-fixture"}],
        "template": [{"container": [{"image": "example@sha256:fixture"}]}],
    }


def _plan(phase):
    identity = {"name": "synthetic-identity"}
    role = {"name": "synthetic-role"}
    changes = [
        _change(guard.IDENTITY, ["create"], after=identity),
        _change(guard.ROLE, ["create"], after=role),
    ]
    if phase == "private":
        changes = [
            _change(guard.IDENTITY, ["no-op"], before=identity, after=identity),
            _change(guard.ROLE, ["no-op"], before=role, after=role),
            _change(guard.API, ["create"], after=_app()),
            _change(guard.WEB, ["create"], after=_app()),
        ]
    elif phase == "teardown":
        changes = [_change(guard.API, ["delete"], before=_app())]
    return {
        "format_version": "1.2",
        "errored": False,
        "complete": True,
        "applyable": True,
        "resource_changes": changes,
    }


@pytest.mark.parametrize("phase", ["identity", "private", "teardown"])
def test_accepts_exact_phase_only(phase):
    assert guard.validate_plan(_plan(phase), phase)


@pytest.mark.parametrize("phase", ["identity", "private"])
def test_accepts_partial_apply_with_unchanged_existing_resources(phase):
    plan = _plan(phase)
    target = plan["resource_changes"][0 if phase == "identity" else 2]["change"]
    target["actions"] = ["no-op"]
    target["before"] = copy.deepcopy(target["after"])
    assert guard.validate_plan(plan, phase)
    target["after"]["unexpected"] = True
    assert not guard.validate_plan(plan, phase)


@pytest.mark.parametrize("phase", ["identity", "private", "teardown"])
def test_rejects_extra_duplicate_and_unapproved_drift(phase):
    plan = _plan(phase)
    other = copy.deepcopy(plan)
    other["resource_changes"].append(_change("unexpected.resource", ["create"], after={}))
    assert not guard.validate_plan(other, phase)
    duplicate = copy.deepcopy(plan)
    duplicate["resource_changes"].append(copy.deepcopy(duplicate["resource_changes"][0]))
    assert not guard.validate_plan(duplicate, phase)
    drift = copy.deepcopy(plan)
    drift["resource_drift"] = [_change("unexpected.resource", ["update"], before={}, after={})]
    assert not guard.validate_plan(drift, phase)


@pytest.mark.parametrize("phase", ["identity", "private"])
def test_creation_phases_require_all_expected_resources(phase):
    plan = _plan(phase)
    plan["resource_changes"].pop()
    assert not guard.validate_plan(plan, phase)


@pytest.mark.parametrize("external", [False, True])
def test_private_rejects_internal_and_external_ingress(external):
    plan = _plan("private")
    plan["resource_changes"][-1]["change"]["after"] = _app(external)
    assert not guard.validate_plan(plan, "private")


@pytest.mark.parametrize("unknown", [True, None, {}, [{"external_enabled": True}], [{"fqdn": True}]])
def test_private_rejects_unknown_or_malformed_ingress(unknown):
    plan = _plan("private")
    plan["resource_changes"][-1]["change"]["after_unknown"] = {"ingress": unknown}
    assert not guard.validate_plan(plan, "private")


def test_rejects_imports_moves_and_malformed_unknown_values():
    plan = _plan("identity")
    plan["resource_changes"][0]["change"]["importing"] = {"id": "existing"}
    assert not guard.validate_plan(plan, "identity")
    plan = _plan("identity")
    plan["resource_changes"][0]["previous_address"] = "unrelated.resource"
    assert not guard.validate_plan(plan, "identity")
    plan = _plan("private")
    plan["resource_changes"][-1]["change"]["after_unknown"] = {
        "ingress": [{"external_enabled": "unexpected"}]
    }
    assert not guard.validate_plan(plan, "private")


@pytest.mark.parametrize("unknown", [False, []])
def test_private_accepts_known_absent_ingress(unknown):
    plan = _plan("private")
    plan["resource_changes"][-1]["change"]["after_unknown"] = {"ingress": unknown}
    assert guard.validate_plan(plan, "private")


def test_private_requires_explicit_absent_ingress_even_for_existing_apps():
    plan = _plan("private")
    change = plan["resource_changes"][-1]["change"]
    change["actions"] = ["no-op"]
    change["before"] = _app(False)
    change["after"] = _app(False)
    assert not guard.validate_plan(plan, "private")
    change["actions"] = ["create"]
    change["before"] = None
    change["after"] = _app()
    del change["after"]["ingress"]
    assert not guard.validate_plan(plan, "private")


def test_teardown_accepts_deleted_app_ingress_drift_and_secret_removal():
    plan = _plan("teardown")
    before = _app(True)
    after = _app()
    plan["resource_drift"] = [_change(guard.API, ["update"], before=before, after=after)]
    assert guard.validate_plan(plan, "teardown")
    plan["resource_drift"][0]["change"]["after"]["template"] = []
    assert not guard.validate_plan(plan, "teardown")


def test_teardown_rejects_updates_replacements_and_drift_on_retained_resources():
    plan = _plan("teardown")
    for actions in (["create"], ["update"], ["delete", "create"]):
        candidate = copy.deepcopy(plan)
        candidate["resource_changes"][0]["change"]["actions"] = actions
        assert not guard.validate_plan(candidate, "teardown")
    retained = _app()
    plan["resource_changes"].append(
        _change(guard.WEB, ["no-op"], before=retained, after=retained)
    )
    plan["resource_drift"] = [
        _change(guard.WEB, ["update"], before=_app(True), after=_app())
    ]
    assert not guard.validate_plan(plan, "teardown")


def test_rejects_obsolete_ingress_phase():
    assert not guard.validate_plan(_plan("private"), "ingress")


def test_guard_never_displays_sensitive_plan_values():
    plan = _plan("teardown")
    plan["resource_changes"].append(
        _change("unexpected.resource", ["delete"], before={"value": "sensitive-fixture"})
    )
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--phase", "teardown"],
        input=json.dumps(plan),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 1
    assert "sensitive-fixture" not in result.stdout + result.stderr
