"""Independent saved-plan inspection and gate-vs-inspection binding tests.

`cloud-change-inspect` derives the change set from `terraform show -json` output
without any approval; `cloud-change-gate` must then bind a signed approval to the
independently recomputed inspected digest instead of trusting the manifest.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from phase_03_8 import test_live_validator_cli as t
from scripts import validate_native_fabric_live as v

NAME = "rollout-alerts-01"
SHOW = f"{t.EV}/cloud-plans/{NAME}.show.json"
TFPLAN = f"{t.EV}/cloud-plans/{NAME}.tfplan"
OUT = f"{t.EV}/cloud-plans/{NAME}.inspection.json"
SAVED = b"concrete-saved-plan-for-inspection"
CHANGES = [
    ("azapi_resource.rollout_main", "update", {"cfg": "a"}),
    ("azapi_resource.alert_main", "create", {"cfg": "b"}),
]


@pytest.fixture
def cli(tmp_path, capsys):
    return t.make_cli(tmp_path, capsys)


def _stage(cli: Any, show: Any = None, *, saved: bytes = SAVED) -> list[str]:
    raw = show if show is not None else json.dumps(t.tf_show(CHANGES), sort_keys=True)
    t.put(cli.root, SHOW, raw if isinstance(raw, (bytes, str)) else json.dumps(raw))
    t.put(cli.root, TFPLAN, saved)
    return [
        "cloud-change-inspect", "--plan-show-json", SHOW, "--saved-plan", TFPLAN,
        "--output", OUT, "--require-new-path",
    ]


def _digest(cli: Any, argv: list[str]) -> str:
    report = t.passed(cli(*argv))
    return report["inspected_digest"]


# --------------------------------------------------------------------------- #
# cloud-change-inspect
# --------------------------------------------------------------------------- #


def test_inspection_of_a_valid_plan_is_unsigned_and_needs_no_approval_or_registry(cli) -> None:
    cli.manage_registry = False  # no approver registry, no dependency receipt, no approval
    argv = _stage(cli)
    report = t.passed(cli(*argv))
    doc = json.loads((cli.root / OUT).read_text())
    assert "signatures" not in doc
    assert doc["status"] == "INSPECTED"
    assert doc["saved_plan_sha256"] == v.sha256_bytes(SAVED)
    assert [(r["address"], r["action"]) for r in doc["resources"]] == [
        ("azapi_resource.alert_main", "create"),
        ("azapi_resource.rollout_main", "update"),
    ]
    assert doc["inspected_digest"] == report["inspected_digest"]
    expected = v.derive_inspection(doc["saved_plan_sha256"], doc["resources"])
    assert {k: doc[k] for k in expected} == expected
    assert (cli.root / OUT).stat().st_mode & 0o222 == 0  # immutable


def test_inspection_takes_no_approval(cli) -> None:
    argv = _stage(cli)
    t.blocked(cli(*argv, "--approval", f"{t.EV}/approvals/cloud-change-set.v1.json"), "usage")
    flags = set(t.REG["verbs"]["cloud-change-inspect"]["flags"])
    assert not {"--approval", "--owner-exception", "--signatures"} & flags
    assert "--approval" not in t.REG["verbs"]["cloud-change-inspect"]["required"]


def test_inspection_accepts_a_digest_instead_of_the_binary_but_not_both_or_neither(cli) -> None:
    argv = _stage(cli)
    with_binary = _digest(cli, argv)
    (cli.root / OUT).unlink()
    by_digest = [a for a in argv if a not in {"--saved-plan", TFPLAN}] + ["--saved-plan-sha256", v.sha256_bytes(SAVED)]
    assert _digest(cli, by_digest) == with_binary
    (cli.root / OUT).unlink()
    t.blocked(cli(*argv, "--saved-plan-sha256", v.sha256_bytes(SAVED)), "usage")
    t.blocked(cli(*[a for a in argv if a not in {"--saved-plan", TFPLAN}]), "usage")
    bad = [a for a in by_digest if a != v.sha256_bytes(SAVED)] + ["not-a-digest"]
    t.blocked(cli(*bad), "schema_invalid")


def test_inspected_digest_is_deterministic_and_order_independent(cli) -> None:
    argv = _stage(cli)
    first = _digest(cli, argv)
    (cli.root / OUT).unlink()
    shuffled = t.tf_show(list(reversed(CHANGES)), extra_unused=None)
    shuffled.pop("extra_unused")
    for rc in shuffled["resource_changes"]:
        rc["change"] = dict(reversed(list(rc["change"].items())))
    _stage(cli, json.dumps(shuffled))
    assert _digest(cli, argv) == first
    (cli.root / OUT).unlink()
    _stage(cli, json.dumps(t.tf_show(CHANGES), indent=4))  # formatting is irrelevant
    assert _digest(cli, argv) == first


@pytest.mark.parametrize(
    "variant",
    [
        lambda: ([("azapi_resource.rollout_main", "update", {"cfg": "a"}), ("azapi_resource.alert_main", "create", {"cfg": "CHANGED"})], SAVED),
        lambda: ([("azapi_resource.rollout_main", "replace", {"cfg": "a"}), ("azapi_resource.alert_main", "create", {"cfg": "b"})], SAVED),
        lambda: (CHANGES + [("azapi_resource.extra_main", "create", {})], SAVED),
        lambda: (CHANGES[:1], SAVED),
        lambda: (CHANGES, b"a-different-saved-plan"),
    ],
)
def test_any_change_to_actions_addresses_config_or_saved_plan_changes_the_digest(cli, variant) -> None:
    argv = _stage(cli)
    base = _digest(cli, argv)
    (cli.root / OUT).unlink()
    changes, saved = variant()
    _stage(cli, json.dumps(t.tf_show(changes)), saved=saved)
    assert _digest(cli, argv) != base


def test_action_mapping_noop_read_and_replace(cli) -> None:
    changes = [
        ("azapi_resource.keep_main", "no-op", {"cfg": "same"}),
        ("azapi_resource.look_main", "read", {}),
        ("azapi_resource.swap_main", "replace", {"cfg": "x"}),
        ("azapi_resource.gone_main", "delete", None),
    ]
    argv = _stage(cli, json.dumps(t.tf_show(changes)))
    t.passed(cli(*argv))
    doc = json.loads((cli.root / OUT).read_text())
    assert {r["address"]: r["action"] for r in doc["resources"]} == {
        "azapi_resource.look_main": "read",
        "azapi_resource.swap_main": "replace",
        "azapi_resource.gone_main": "delete",
    }
    assert doc["no_op_count"] == 1
    flipped = t.tf_show(changes)
    flipped["resource_changes"][2]["change"]["actions"] = ["create", "delete"]
    assert v.inspect_terraform_plan(json.dumps(flipped).encode(), t.h("s"))["resources"] == doc["resources"]


def test_inspection_output_is_create_if_absent_and_declared_only(cli) -> None:
    argv = _stage(cli)
    t.passed(cli(*argv))
    t.blocked(cli(*argv), "output_exists")
    (cli.root / OUT).unlink()
    t.blocked(cli(*[a for a in argv if a != "--require-new-path"]), "switch_missing")
    wrong = list(argv)
    wrong[wrong.index("--output") + 1] = f"{t.EV}/cloud-plans/elsewhere.inspection.json"
    t.blocked(cli(*wrong), "path_unknown")
    undeclared_show = list(argv)
    undeclared_show[undeclared_show.index("--plan-show-json") + 1] = f"{t.EV}/cloud-plans/x.json"
    t.put(cli.root, f"{t.EV}/cloud-plans/x.json", "{}")
    t.blocked(cli(*undeclared_show), "path_unknown")


@pytest.mark.parametrize(
    "document",
    [
        "{}",
        "[]",
        "not json",
        '{"a": 1, "a": 2}',
        {"format_version": "1.2", "resource_changes": []},
        {"terraform_version": "1.9.8", "resource_changes": []},
        {"format_version": "1.2", "terraform_version": "1.9.8"},
        {"format_version": "1.2", "terraform_version": "1.9.8", "resource_changes": {}},
        {"format_version": "1.2", "terraform_version": "1.9.8", "resource_changes": [], "errored": True},
        {"format_version": "1.2", "terraform_version": "1.9.8", "resource_changes": ["x"]},
        {"format_version": "1.2", "terraform_version": "1.9.8", "resource_changes": [{"address": "a.b", "change": {"actions": ["forget"]}}]},
        {"format_version": "1.2", "terraform_version": "1.9.8", "resource_changes": [{"address": "Bad Address", "change": {"actions": ["create"]}}]},
        {"format_version": "1.2", "terraform_version": "1.9.8", "resource_changes": [{"address": "a.b", "change": {"actions": "create"}}]},
        {"format_version": "1.2", "terraform_version": "1.9.8", "resource_changes": [
            {"address": "a.b", "change": {"actions": ["create"]}}, {"address": "a.b", "change": {"actions": ["update"]}}]},
        {"kind": "kubernetes-manifest", "resources": [{"address": "a.b"}]},
    ],
)
def test_json_that_is_not_a_terraform_plan_is_rejected(cli, document) -> None:
    argv = _stage(cli, document if isinstance(document, str) else json.dumps(document))
    t.blocked(cli(*argv), "plan_inspection_invalid")
    assert not (cli.root / OUT).exists()


def _secret_plans() -> dict[str, dict[str, Any]]:
    def plan(change: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
        doc = t.tf_show([("azapi_resource.rollout_main", "update", {"cfg": "a"})], **extra)
        if change:
            doc["resource_changes"][0]["change"].update(change)
        return doc

    return {
        "after_sensitive_leaf": plan({"after_sensitive": {"body": {"password": True}}}),
        "after_sensitive_list": plan({"after_sensitive": {"items": [False, True]}}),
        "before_sensitive_leaf": plan({"before_sensitive": {"token": True}}),
        "whole_value_sensitive": plan({"after_sensitive": True}),
        "sensitive_output_change": plan(output_changes={"conn": {"actions": ["create"], "sensitive": True}}),
        "prior_state_sensitive_values": plan(prior_state={"values": {"root_module": {"resources": [
            {"address": "a.b", "values": {"k": "v"}, "sensitive_values": {"k": True}}]}}}),
        "sensitive_variable_supplied": plan(
            variables={"api_key": {"value": "x"}},
            configuration={"root_module": {"variables": {"api_key": {"sensitive": True}}}},
        ),
        "bearer_string": plan({"after": {"cfg": "Bearer abcdefghijklmnop"}}),
        "pem_string": plan(configuration={"note": "-----BEGIN PRIVATE KEY-----"}),
        "jwt_string": plan({"after": {"cfg": "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0NTY3"}}),
        "sas_string": plan({"after": {"cfg": "https://x.example/b?sig=abcdefgh1234"}}),
        "credential_key_with_value": plan({"after": {"client_secret": "plaintext"}}),
        "nested_credential_key": plan({"after": {"auth": [{"password": "hunter2"}]}}),
    }


@pytest.mark.parametrize("case", sorted(_secret_plans()))
def test_plans_with_any_sensitive_value_are_rejected_without_echoing_it(cli, capsys, case) -> None:
    argv = _stage(cli, json.dumps(_secret_plans()[case]))
    code, report = cli(*argv)
    assert code == 2 and report["reason_code"] == "sensitive_value_present", report
    assert "Bearer" not in json.dumps(report) and "plaintext" not in json.dumps(report)
    assert not (cli.root / OUT).exists()


def test_clean_plans_with_non_sensitive_markers_are_accepted(cli) -> None:
    doc = t.tf_show(
        CHANGES,
        output_changes={"conn": {"actions": ["create"], "sensitive": False}},
        variables={"region": {"value": "region-a"}},
        configuration={"root_module": {"variables": {"region": {"sensitive": False}, "api_key": {"sensitive": True}}}},
    )
    doc["resource_changes"][0]["change"]["after"] = {"client_secret": None, "password": "", "cfg": "a"}
    t.passed(cli(*_stage(cli, json.dumps(doc))))


def test_normalized_config_drops_sensitive_values_and_ignores_key_order() -> None:
    change = {
        "after": {"b": 1, "a": {"keep": 2, "drop": "s3cret"}, "items": ["x", "y"]},
        "after_sensitive": {"a": {"drop": True}, "items": [False, True]},
        "after_unknown": {},
    }
    assert v.normalized_config(change) == {"after": {"b": 1, "a": {"keep": 2}, "items": ["x"]}, "after_unknown": {}}
    reordered = {"after": {"items": ["x", "y"], "a": {"drop": "s3cret", "keep": 2}, "b": 1}, "after_sensitive": change["after_sensitive"], "after_unknown": {}}
    assert v.sha256_canonical(v.normalized_config(change)) == v.sha256_canonical(v.normalized_config(reordered))
    assert "s3cret" not in json.dumps(v.normalized_config(change))
    assert v.normalized_config({"after": {"a": 1}, "after_sensitive": True})["after"] is None


def test_inspection_report_contains_only_hashes_and_addresses(cli) -> None:
    argv = _stage(cli)
    t.passed(cli(*argv))
    text = (cli.root / OUT).read_text()
    assert '"cfg"' not in text and "after" not in text


# --------------------------------------------------------------------------- #
# cloud-change-gate bound to the independent inspection
# --------------------------------------------------------------------------- #


def _gate(cs: Any, *extra: str, apply: bool = False) -> list[str]:
    return t._gate_argv(cs, *extra, apply=apply)


def test_gate_requires_the_inspection_report(cli) -> None:
    cs = t._rollout_set(cli.root)
    argv = _gate(cs)
    without = argv[: argv.index("--inspection")] + argv[argv.index("--inspection") + 2 :]
    t.blocked(cli(*without), "usage")
    t.passed(cli(*argv))


def test_gate_accepts_an_inspection_produced_by_the_verb_itself(cli) -> None:
    """End to end: inspect first (no approval), then the post-approval gate."""

    cs = t._rollout_set(cli.root)
    (cli.root / cs.inspection).unlink()
    argv = [
        "cloud-change-inspect", "--plan-show-json", cs.show, "--saved-plan", cs.tf,
        "--output", cs.inspection, "--require-new-path",
    ]
    report = t.passed(cli(*argv))
    assert report["inspected_digest"] == cs.approval_doc["inspected_digest"]
    t.passed(cli(*_gate(cs)))


@pytest.mark.parametrize(
    ("kwargs", "code", "label"),
    [
        # Terraform says more is changing than the manifest/approval claim.
        ({"tf_extra": [("azapi_resource.sneaky_main", "create", {"x": 1})]}, "plan_mismatch", "inspected_actions"),
        # Terraform says a replace where the manifest/approval claim an update.
        ({"tf_actions": {"rollout": "replace"}}, "plan_mismatch", "inspected_actions"),
        ({"tf_actions": {"alert": "delete"}}, "plan_mismatch", "inspected_actions"),
        # An address the manifest claims is not in the saved plan at all.
        ({"tf_actions": {"alert": "no-op"}}, "plan_mismatch", "inspected_actions"),
        # The approval does not carry (or carries a wrong) inspected digest.
        ({"approval_inspected": False}, "evidence_missing", "approval_inspected_digest"),
        ({"approval_over": {"inspected_digest": t.h("not-the-inspection")}}, "binding_mismatch", "inspected_digest"),
        # The inspection report is for a different saved plan / internally inconsistent.
        ({"inspection_over": {"saved_plan_sha256": t.h("another-plan")}}, "plan_mismatch", "inspection_saved_plan"),
        ({"inspection_over": {"config_sha256": t.h("forged")}}, "digest_mismatch", "inspection_derived"),
        ({"inspection_over": {"inspected_digest": t.h("forged")}}, "digest_mismatch", "inspection_derived"),
    ],
)
def test_gate_rejects_any_mismatch_between_manifest_approval_and_inspection(cli, kwargs, code, label) -> None:
    cs = t._rollout_set(cli.root, **kwargs)
    result = cli(*_gate(cs))
    t.blocked(result, code)
    assert result[1]["failed_check"] == label, result[1]  # fails at the inspection binding, not earlier


def test_gate_rejects_inspected_config_that_differs_from_the_manifest(cli) -> None:
    """Manifest + approval agree with each other but claim a config Terraform will not apply."""

    saved = v.sha256_bytes(b"concrete-saved-plan-rollout-alerts-01")
    honest = v.inspect_terraform_plan(
        json.dumps(
            t.tf_show(
                [
                    ("azapi_resource.rollout_main", "update", {"cfg": "cfg-rollout"}),
                    ("azapi_resource.alert_main", "update", {"cfg": "cfg-alert"}),
                ]
            ),
            sort_keys=True,
        ).encode(),
        saved,
    )
    configs = {r["address"]: r["config_sha256"] for r in honest["resources"]}
    actions = [
        {"resource_address": "azapi_resource.rollout_main", "kind": "rollout", "action": "update", "config_sha256": t.h("liar")},
        {"resource_address": "azapi_resource.alert_main", "kind": "alert", "action": "update", "config_sha256": configs["azapi_resource.alert_main"]},
    ]
    hashes = v.normalized_hashes(actions)
    cs = t._rollout_set(cli.root, plan_over={"actions": actions, **hashes}, approval_over=hashes)
    result = cli(*_gate(cs))
    t.blocked(result, "plan_mismatch")
    assert result[1]["failed_check"] == "inspected_config", result[1]


def test_gate_recomputes_from_the_show_json_when_supplied(cli) -> None:
    cs = t._rollout_set(cli.root)
    t.passed(cli(*_gate(cs, "--plan-show-json", cs.show)))
    other = json.dumps(t.tf_show([("azapi_resource.rollout_main", "update", {"cfg": "other"}), CHANGES[1]]))
    t.put(cli.root, cs.show, other)
    t.blocked(cli(*_gate(cs, "--plan-show-json", cs.show)), "digest_mismatch")
    t.put(cli.root, cs.show, '{"not": "a plan"}')
    t.blocked(cli(*_gate(cs, "--plan-show-json", cs.show)), "plan_inspection_invalid")
    t.put(cli.root, cs.show, json.dumps(t.tf_show(CHANGES, variables={"k": "Bearer abcdefghijklmnop"})))
    t.blocked(cli(*_gate(cs, "--plan-show-json", cs.show)), "sensitive_value_present")


def test_gate_still_works_before_and_after_apply_with_the_inspection(cli) -> None:
    cs = t._rollout_set(cli.root)
    t.passed(cli(*_gate(cs, apply=False)))
    t.passed(cli(*_gate(cs, apply=True)))


def test_promotion_gate_embeds_and_binds_the_inspected_digest(cli) -> None:
    fx = t.promotion_fixture(cli.root)
    t.passed(cli(*t._promotion_argv(fx)))
    auth = json.loads((cli.root / t.AUTH_OUT).read_text())
    assert auth["inspected_digest"] == fx.cs.inspection_doc["inspected_digest"]
    (cli.root / t.AUTH_OUT).unlink()
    forged = json.loads((cli.root / fx.cs.inspection).read_text())
    forged["resources"][0]["config_sha256"] = t.h("forged")
    t.put(cli.root, fx.cs.inspection, forged)
    t.blocked(cli(*t._promotion_argv(fx)), "digest_mismatch")
