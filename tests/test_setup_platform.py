"""Offline tests for setup ordering, opt-ins and SPN credential isolation."""

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "setup_platform", ROOT / "infra/scripts/setup-platform.py"
)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "22222222-2222-2222-2222-222222222222"
WORKSPACE = "33333333-3333-3333-3333-333333333333"
LAKEHOUSE = "44444444-4444-4444-4444-444444444444"
GOLD_AGENT = "88888888-8888-4888-8888-888888888888"
ENVIRONMENT = {
    "AZURE_SUBSCRIPTION_ID": "55555555-5555-5555-5555-555555555555",
    "AZURE_TENANT_ID": TENANT,
    "AZURE_CLIENT_ID": CLIENT,
    "AZURE_CLIENT_SECRET": "test-secret-not-a-credential",
    "NEXT_PUBLIC_ENTRA_CLIENT_ID": CLIENT,
    "NEXT_PUBLIC_ENTRA_TENANT_ID": TENANT,
    "NEXT_PUBLIC_ENTRA_API_SCOPE": f"api://{CLIENT}/access_as_user",
    "AIOPS_ENTRA_API_AUDIENCE": CLIENT,
    "AIOPS_ENTRA_GRANTS_JSON": '{"admin@example.test":[{"role":"admin"}]}',
    "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID": "66666666-6666-6666-6666-666666666666",
    "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID": "77777777-7777-7777-7777-777777777777",
}
OUTPUTS = {
    "fabric_workspace_id": WORKSPACE,
    "fabric_lakehouse_id": LAKEHOUSE,
    "fabric_gold_grounding_agent_id": GOLD_AGENT,
    "resource_group_name": "test-rg",
    "fabric_capacity_name": "test-capacity",
    "fabric_lakehouse_sql_endpoint": {
        "server": "test.datawarehouse.fabric.microsoft.com",
        "database": "test-database",
    },
    "fabric_ontology_name": "Test_Operational_Ontology",
    "ontology_evidence_role_contract": None,
    "web_url": "https://test.example.test",
}
PLAN_VARIABLES = {
    "subscription_id": "AZURE_SUBSCRIPTION_ID",
    "tenant_id": "AZURE_TENANT_ID",
    "client_id": "AZURE_CLIENT_ID",
    "client_secret": "AZURE_CLIENT_SECRET",
    "entra_web_client_id": "NEXT_PUBLIC_ENTRA_CLIENT_ID",
    "entra_api_audience": "AIOPS_ENTRA_API_AUDIENCE",
    "entra_grants_json": "AIOPS_ENTRA_GRANTS_JSON",
    "fabric_workspace_owner_object_id": "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID",
    "fabric_workspace_provisioning_group_object_id": (
        "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID"
    ),
}
PLAN = {
    "resource_changes": [],
    "variables": {
        "enable_fabric": {"value": True},
        **{
            variable: {"value": ENVIRONMENT[setting]}
            for variable, setting in PLAN_VARIABLES.items()
        },
    },
}


@pytest.fixture
def invocation(tmp_path, monkeypatch):
    for name in (
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / "spn.env"
    env_file.write_text(
        "\n".join(f"{key}='{value}'" for key, value in ENVIRONMENT.items())
    )
    args = [
        "--apply",
        "--env-file",
        str(env_file),
        "--fabric-config",
        str(tmp_path / "fabric.yaml"),
        "--artifact-dir",
        str(tmp_path / "artifacts"),
    ]
    events = []

    def authenticate(self):
        events.append(
            (
                self._azure_login_command(),
                "authenticate deployer SPN in isolated CLI context",
                self.environment.copy(),
            )
        )
        directory = Path(self.environment["AZURE_CONFIG_DIR"])
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700

    def run(self, command, label, *, capture=False):
        events.append((command, label, self.environment.copy()))
        if label == "verify Azure CLI identity":
            return json.dumps(
                {
                    "id": ENVIRONMENT["AZURE_SUBSCRIPTION_ID"],
                    "tenantId": ENVIRONMENT["AZURE_TENANT_ID"],
                    "user": {"type": "servicePrincipal", "name": ENVIRONMENT["AZURE_CLIENT_ID"]},
                }
            )
        if command[:3] == ["terraform", "-chdir=infra/terraform", "show"]:
            return json.dumps(PLAN)
        if command[:4] == ["terraform", "-chdir=infra/terraform", "state", "list"]:
            return ""
        if command[:1] == ["terraform"]:
            return json.dumps({key: {"value": value} for key, value in OUTPUTS.items()})
        return ""

    monkeypatch.setattr(setup.Setup, "authenticate", authenticate)
    monkeypatch.setattr(setup.Setup, "run", run)
    monkeypatch.setattr(setup.shutil, "which", lambda _: "/test/bin/tool")
    return args, events, tmp_path


def test_preview_is_offline_and_does_not_create_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        lambda *a, **k: pytest.fail("Preview must not invoke any command"),
    )
    assert (
        setup.main(
            [
                "--env-file",
                str(tmp_path / "absent.env"),
                "--artifact-dir",
                str(tmp_path / "absent"),
            ]
        )
        == 0
    )
    assert not list(tmp_path.iterdir())
    assert "PREVIEW ONLY" in capsys.readouterr().out


@pytest.mark.parametrize("stage", ["all", "release"])
def test_setup_cannot_roll_out_a_source_manifest_build(invocation, monkeypatch, stage):
    args, events, path = invocation
    monkeypatch.setenv("AIOPS_BUILD_SOURCE_MANIFEST", str(path / "candidate.json"))
    with pytest.raises(setup.SetupError, match="run separately from setup release"):
        setup.main(args + ["--stage", stage])
    assert not events
    assert not (path / "fabric.yaml").exists()
    assert not (path / "artifacts").exists()


def test_all_orders_fresh_setup_and_passes_exact_image_flags(invocation):
    args, events, path = invocation
    assert setup.main(args + ["--image-tag", "release-1"]) == 0
    labels = [event[1] for event in events]
    assert labels.index("validate Terraform") < labels.index("provision infrastructure")
    assert (
        labels.index("plan infrastructure")
        < labels.index("inspect semantic model bootstrap gate")
        < labels.index("provision infrastructure")
    )
    assert labels.index("provision infrastructure") < labels.index(
        "publish governed remediation catalog"
    )
    assert labels.index("publish governed remediation catalog") < labels.index(
        "build and verify four platform images"
    )
    release_plan = next(cmd for cmd, label, _ in events if label == "plan verified image release")
    assert "-var=deploy_images=true" in release_plan
    assert "-var=image_tag=release-1" in release_plan
    assert "-var=api_live_environment=[]" in release_plan
    assert "-var=allow_empty_api_environment=true" in release_plan
    assert events[-1][0][-1].endswith("release.tfplan")
    provision_env = next(
        env for _, label, env in events if label == "provision infrastructure"
    )
    assert provision_env["AIOPS_DEFER_CATALOG_PUBLICATION"] == "true"
    assert "AIOPS_DEFER_CATALOG_PUBLICATION" not in events[-1][2]
    login_dir = Path(events[0][2]["AZURE_CONFIG_DIR"])
    assert not login_dir.exists()
    config_file = path / "fabric.yaml"
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
    assert ENVIRONMENT["AZURE_CLIENT_SECRET"] not in config_file.read_text()
    config = yaml.safe_load(config_file.read_text())["fabric"]
    assert config["workspace_id"] == WORKSPACE
    assert config["capacity"] == {
        "subscription_id": ENVIRONMENT["AZURE_SUBSCRIPTION_ID"],
        "resource_group": OUTPUTS["resource_group_name"],
        "capacity_name": OUTPUTS["fabric_capacity_name"],
    }
    assert config["sql_endpoint"] == OUTPUTS["fabric_lakehouse_sql_endpoint"]
    assert config["gold_grounding_agent"]["item_id"] == GOLD_AGENT
    assert config["ontology"]["ontology_name"] == OUTPUTS["fabric_ontology_name"]
    assert config["ontology"]["ontology_id"] == ""
    assert not any(
        "Sync operational ontology" in cmd or "--publish" in cmd for cmd, _, _ in events
    )


def test_existing_api_never_uses_empty_bootstrap(invocation, monkeypatch):
    args, events, _ = invocation
    original = setup.Setup.run

    def run(self, command, label, *, capture=False):
        if label == "inspect existing API state":
            events.append((command, label, self.environment.copy()))
            return "azurerm_container_app.api\n"
        return original(self, command, label, capture=capture)

    monkeypatch.setattr(setup.Setup, "run", run)
    assert setup.main(args + ["--stage", "infrastructure"]) == 0
    command = next(cmd for cmd, label, _ in events if label == "plan infrastructure")
    assert not any("api_live_environment=[]" in arg for arg in command)
    assert not any("allow_empty_api_environment=true" in arg for arg in command)


@pytest.mark.parametrize("variable", PLAN_VARIABLES)
def test_setup_rejects_plan_inputs_from_another_environment(variable):
    plan = json.loads(json.dumps(PLAN))
    plan["variables"][variable]["value"] = (
        "{}" if variable == "entra_grants_json" else "unexpected-value"
    )
    with pytest.raises(setup.SetupError, match=variable) as error:
        setup.validate_plan_settings(plan, ENVIRONMENT)
    assert ENVIRONMENT["AZURE_CLIENT_SECRET"] not in str(error.value)


def test_setup_checks_optional_numeric_and_identity_plan_settings():
    settings = {
        **ENVIRONMENT,
        "AIOPS_DEPLOYER_OBJECT_ID": "66666666-6666-6666-6666-666666666666",
        "AIOPS_FOUNDRY_MODEL_CAPACITY": "50",
    }
    plan = json.loads(json.dumps(PLAN))
    plan["variables"]["deployer_object_id"] = {
        "value": settings["AIOPS_DEPLOYER_OBJECT_ID"]
    }
    plan["variables"]["foundry_model_capacity"] = {"value": 50}
    setup.validate_plan_settings(plan, settings)
    plan["variables"]["foundry_model_capacity"]["value"] = 51
    with pytest.raises(setup.SetupError, match="foundry_model_capacity"):
        setup.validate_plan_settings(plan, settings)


def test_fabric_disabled_plan_requires_no_principal_values():
    settings = {
        key: value for key, value in ENVIRONMENT.items()
        if not key.startswith("AIOPS_FABRIC_WORKSPACE_")
    }
    plan = json.loads(json.dumps(PLAN))
    plan["variables"]["enable_fabric"]["value"] = False
    for variable in (
        "fabric_workspace_owner_object_id",
        "fabric_workspace_provisioning_group_object_id",
    ):
        plan["variables"][variable]["value"] = ""
    setup.validate_plan_settings(plan, settings)
    plan["variables"]["fabric_workspace_provisioning_group_object_id"]["value"] = CLIENT
    with pytest.raises(setup.SetupError, match="provisioning_group"):
        setup.validate_plan_settings(plan, settings)


@pytest.mark.parametrize(
    "key",
    [
        "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID",
        "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID",
    ],
)
def test_invalid_fabric_principal_fails_before_login(invocation, key):
    args, events, path = invocation
    env_file = path / "spn.env"
    env_file.write_text(env_file.read_text() + f"\n{key}=invalid\n")
    with pytest.raises(setup.SetupError, match=key):
        setup.main(args)
    assert not events


def test_mismatched_web_tenant_fails_before_login(invocation):
    args, events, path = invocation
    env_file = path / "spn.env"
    env_file.write_text(
        env_file.read_text()
        + "\nNEXT_PUBLIC_ENTRA_TENANT_ID='99999999-9999-9999-9999-999999999999'\n"
    )
    with pytest.raises(setup.SetupError, match="web tenant"):
        setup.main(args)
    assert not events


def test_setup_file_takes_precedence_over_ambient_settings(invocation, monkeypatch):
    args, events, _ = invocation
    for key in ("AZURE_TENANT_ID", "NEXT_PUBLIC_ENTRA_CLIENT_ID"):
        monkeypatch.setenv(key, "ambient-other-deployment")
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", '{"fabric":{"workspace_id":"stale"}}')
    assert setup.main(args + ["--stage", "infrastructure"]) == 0
    login_environment = events[0][2]
    assert login_environment["AZURE_TENANT_ID"] == ENVIRONMENT["AZURE_TENANT_ID"]
    assert login_environment["NEXT_PUBLIC_ENTRA_CLIENT_ID"] == ENVIRONMENT["NEXT_PUBLIC_ENTRA_CLIENT_ID"]
    assert all("AIOPS_FABRIC_CONFIG_JSON" not in env for _, _, env in events)


def test_setup_login_does_not_expose_secret_in_command_arguments(invocation):
    args, events, _ = invocation
    assert setup.main(args + ["--stage", "infrastructure"]) == 0
    login = next(command for command, label, _ in events if "authenticate deployer" in label)
    assert "--password" not in login
    assert ENVIRONMENT["AZURE_CLIENT_SECRET"] not in login


def test_setup_verifies_the_active_cli_identity_before_provisioning(invocation):
    args, events, _ = invocation
    assert setup.main(args + ["--stage", "infrastructure"]) == 0
    labels = [label for _, label, _ in events]
    assert labels.index("select platform subscription") < labels.index("verify Azure CLI identity")
    assert labels.index("verify Azure CLI identity") < labels.index("initialize Terraform")


def test_wrong_active_cli_identity_stops_before_provisioning(invocation, monkeypatch):
    args, events, _ = invocation
    original = setup.Setup.run

    def run(self, command, label, *, capture=False):
        if label == "verify Azure CLI identity":
            events.append((command, label, self.environment.copy()))
            return json.dumps(
                {
                    "id": ENVIRONMENT["AZURE_SUBSCRIPTION_ID"],
                    "tenantId": "99999999-9999-9999-9999-999999999999",
                    "user": {"type": "servicePrincipal", "name": CLIENT},
                }
            )
        return original(self, command, label, capture=capture)

    monkeypatch.setattr(setup.Setup, "run", run)
    with pytest.raises(setup.SetupError, match="Azure CLI identity or target"):
        setup.main(args + ["--stage", "infrastructure"])
    assert not any(label == "initialize Terraform" for _, label, _ in events)


@pytest.mark.parametrize(
    "account_json",
    [
        "not-json",
        "{}",
        json.dumps(
            {
                "id": ENVIRONMENT["AZURE_SUBSCRIPTION_ID"],
                "tenantId": TENANT,
                "user": {"type": "user", "name": CLIENT},
            }
        ),
        json.dumps(
            {
                "id": ENVIRONMENT["AZURE_SUBSCRIPTION_ID"],
                "tenantId": TENANT,
                "user": {
                    "type": "servicePrincipal",
                    "name": "99999999-9999-9999-9999-999999999999",
                },
            }
        ),
    ],
)
def test_invalid_cli_account_stops_before_provisioning(invocation, monkeypatch, account_json):
    args, events, _ = invocation
    original = setup.Setup.run

    def run(self, command, label, *, capture=False):
        if label == "verify Azure CLI identity":
            events.append((command, label, self.environment.copy()))
            return account_json
        return original(self, command, label, capture=capture)

    monkeypatch.setattr(setup.Setup, "run", run)
    with pytest.raises(setup.SetupError):
        setup.main(args + ["--stage", "infrastructure"])
    assert not any(label == "initialize Terraform" for _, label, _ in events)


@pytest.fixture
def fake_login(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    executable = tools / "az"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, termios, time\n"
        f"expected = {ENVIRONMENT['AZURE_CLIENT_SECRET']!r}\n"
        "if os.environ.get('FAKE_NO_PROMPT'):\n"
        "    sys.exit(0)\n"
        "state = {\n"
        "    'argv': sys.argv[1:],\n"
        "    'tty': sys.stdin.isatty(),\n"
        "    'echo': bool(termios.tcgetattr(sys.stdin.fileno())[3] & termios.ECHO),\n"
        "    'secret_in_environment': expected in os.environ.values(),\n"
        "    'secret_key_present': 'AZURE_CLIENT_SECRET' in os.environ,\n"
        "    'other_secret_present': 'NVD_API_KEY' in os.environ,\n"
        "}\n"
        "sys.stdout.write('Pass')\n"
        "sys.stdout.flush()\n"
        "time.sleep(0.02)\n"
        "sys.stdout.write('word: ')\n"
        "sys.stdout.flush()\n"
        "secret = sys.stdin.readline().rstrip('\\r\\n')\n"
        "state['secret_matched'] = secret == expected\n"
        "with open(os.environ['FAKE_LOGIN_CAPTURE'], 'w') as capture:\n"
        "    json.dump(state, capture)\n"
        "if os.environ.get('FAKE_LOGIN_ERROR'):\n"
        "    print('ERROR ' + secret)\n"
        "    sys.exit(7)\n"
        "if os.environ.get('FAKE_LOGIN_HANG'):\n"
        "    time.sleep(20)\n"
        "sys.exit(0 if state['secret_matched'] else 2)\n"
    )
    executable.chmod(0o700)
    capture = tmp_path / "login.json"
    environment = {
        **os.environ,
        **ENVIRONMENT,
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '')}",
        "AZURE_CONFIG_DIR": str(tmp_path / "isolated-cli"),
        "FAKE_SECRET_COPY": ENVIRONMENT["AZURE_CLIENT_SECRET"],
        "NVD_API_KEY": "synthetic-api-key",
        "FAKE_LOGIN_CAPTURE": str(capture),
    }
    return environment, capture


def test_azure_login_uses_private_terminal_without_secret_in_argv_or_env(fake_login, capsys):
    environment, capture = fake_login
    setup.Setup(environment).authenticate()
    observed = json.loads(capture.read_text())
    assert observed["tty"] is True
    assert observed["echo"] is False
    assert observed["secret_matched"] is True
    assert observed["secret_in_environment"] is False
    assert observed["secret_key_present"] is False
    assert observed["other_secret_present"] is False
    assert "--password" not in observed["argv"]
    assert ENVIRONMENT["AZURE_CLIENT_SECRET"] not in observed["argv"]
    output = capsys.readouterr()
    assert ENVIRONMENT["AZURE_CLIENT_SECRET"] not in output.out + output.err


def test_azure_login_redacts_failures_and_requires_the_password_prompt(fake_login, capsys):
    environment, _ = fake_login
    environment["FAKE_LOGIN_ERROR"] = "1"
    with pytest.raises(setup.SetupError, match="login failed \\(exit 7\\)"):
        setup.Setup(environment).authenticate()
    output = capsys.readouterr()
    assert "[REDACTED]" in output.err
    assert ENVIRONMENT["AZURE_CLIENT_SECRET"] not in output.out + output.err
    environment.pop("FAKE_LOGIN_ERROR")
    environment["FAKE_NO_PROMPT"] = "1"
    with pytest.raises(setup.SetupError, match="did not request"):
        setup.Setup(environment).authenticate()


def test_azure_login_timeout_stops_the_process(fake_login, monkeypatch):
    environment, _ = fake_login
    environment["FAKE_LOGIN_HANG"] = "1"
    monkeypatch.setattr(setup, "AZURE_LOGIN_TIMEOUT_SECONDS", 0.3)
    with pytest.raises(setup.SetupError, match="timed out"):
        setup.Setup(environment).authenticate()


@pytest.mark.parametrize("secret", ["", "line\nbreak", "control\x03character", "x" * 4096])
def test_azure_login_rejects_unrepresentable_secrets(fake_login, secret):
    environment, capture = fake_login
    environment["AZURE_CLIENT_SECRET"] = secret
    with pytest.raises(setup.SetupError, match="cannot be supplied safely"):
        setup.Setup(environment).authenticate()
    assert not capture.exists()


def test_default_fabric_config_does_not_target_existing_runtime_config():
    assert setup.parser().get_default("fabric_config") == (
        ROOT / ".azure/setup/fabric.config.yaml"
    )


def test_new_pilot_bound_model_is_blocked_before_apply(invocation, monkeypatch):
    args, events, _ = invocation
    monkeypatch.setitem(
        PLAN,
        "resource_changes",
        [
            {
                "type": "fabric_semantic_model",
                "name": "aiops",
                "change": {"actions": ["create"]},
            }
        ],
    )
    with pytest.raises(setup.SetupError, match="manual model bootstrap"):
        setup.main(args)
    assert not any(label == "provision infrastructure" for _, label, _ in events)
    assert not any("publish" in label or "build" in label for _, label, _ in events)


def test_existing_semantic_model_is_not_disabled(invocation, monkeypatch):
    args, events, _ = invocation
    monkeypatch.setitem(
        PLAN,
        "resource_changes",
        [
            {
                "type": "fabric_semantic_model",
                "name": "aiops",
                "change": {"actions": ["no-op"]},
            }
        ],
    )
    assert setup.main(args + ["--stage", "infrastructure"]) == 0
    assert any(label == "provision infrastructure" for _, label, _ in events)
    assert not any("enable_fabric_semantic_model=false" in cmd for cmd, _, _ in events)


def test_fabric_rerun_preserves_custom_settings(invocation):
    args, events, path = invocation
    setup.main(args + ["--stage", "fabric"])
    config_path = path / "fabric.yaml"
    data = yaml.safe_load(config_path.read_text())
    data["fabric"]["custom_policy"] = {"keep": True}
    config_path.write_text(yaml.safe_dump(data))
    events.clear()
    setup.main(args + ["--stage", "fabric"])
    assert yaml.safe_load(config_path.read_text())["fabric"]["custom_policy"] == {
        "keep": True
    }
    assert not any("deploy.sh" in " ".join(cmd) for cmd, _, _ in events)


def test_release_rejects_another_deployments_config_before_build(invocation):
    args, events, path = invocation
    (path / "fabric.yaml").write_text(
        yaml.safe_dump(
            {
                "fabric": {
                    "auth": {"mode": "service_principal"},
                    "workspace_id": LAKEHOUSE,
                }
            }
        )
    )
    with pytest.raises(setup.SetupError, match="different deployment"):
        setup.main(args + ["--stage", "release"])
    assert not any("build" in label for _, label, _ in events)


def test_release_verifies_config_without_rewriting_it(invocation, monkeypatch):
    args, events, path = invocation
    config_path = path / "fabric.yaml"
    setup.configure_fabric(config_path, OUTPUTS, ENVIRONMENT.copy(), None)
    original = config_path.read_bytes()
    monkeypatch.setattr(
        setup, "private_write", lambda *_: pytest.fail("Release rewrote Fabric config")
    )
    assert setup.main(args + ["--stage", "release"]) == 0
    assert config_path.read_bytes() == original
    assert any("build" in label for _, label, _ in events)


def test_read_only_fabric_verification_rejects_incomplete_binding(tmp_path):
    path = tmp_path / "fabric.yaml"
    setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    data = yaml.safe_load(path.read_text())
    del data["fabric"]["auth"]["tenant_id"]
    path.write_text(yaml.safe_dump(data))
    original = path.read_bytes()
    with pytest.raises(setup.SetupError, match="not fully bound"):
        setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None, verify_only=True)
    assert path.read_bytes() == original


def test_release_verification_accepts_legacy_config_without_gold_section(tmp_path):
    path = tmp_path / "fabric.yaml"
    setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    data = yaml.safe_load(path.read_text())
    del data["fabric"]["gold_grounding_agent"]
    path.write_text(yaml.safe_dump(data))
    original = path.read_bytes()

    setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None, verify_only=True)
    assert path.read_bytes() == original


def test_gold_binding_preserves_other_config_and_rejects_stale_id(tmp_path):
    path = tmp_path / "fabric.yaml"
    setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    data = yaml.safe_load(path.read_text())
    data["fabric"]["gold_grounding_agent"]["display_name"] = "AI Ops Data Agent"
    data["fabric"]["gold_grounding_agent"]["item_id"] = LAKEHOUSE
    path.write_text(yaml.safe_dump(data))
    original = path.read_bytes()

    with pytest.raises(setup.SetupError, match="different deployment"):
        setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    assert path.read_bytes() == original


def test_gold_binding_without_output_cannot_be_reused(tmp_path):
    path = tmp_path / "fabric.yaml"
    setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    original = path.read_bytes()

    with pytest.raises(setup.SetupError, match="Cannot verify the existing Gold"):
        setup.configure_fabric(
            path, {**OUTPUTS, "fabric_gold_grounding_agent_id": None}, ENVIRONMENT.copy(), None
        )
    assert path.read_bytes() == original


@pytest.mark.parametrize("value", [False, [], "invalid"])
def test_gold_binding_requires_a_mapping(tmp_path, value):
    path = tmp_path / "fabric.yaml"
    path.write_text(
        yaml.safe_dump(
            {"fabric": {"auth": {"mode": "service_principal"}, "gold_grounding_agent": value}}
        )
    )
    original = path.read_bytes()
    with pytest.raises(setup.SetupError, match="gold_grounding_agent must be a mapping"):
        setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    assert path.read_bytes() == original


def test_fabric_capacity_must_be_verified_from_outputs(tmp_path):
    path = tmp_path / "fabric.yaml"
    with pytest.raises(setup.SetupError, match="Cannot verify Fabric capacity"):
        setup.configure_fabric(
            path, {**OUTPUTS, "fabric_capacity_name": None}, ENVIRONMENT.copy(), None
        )
    assert not path.exists()


def test_mismatched_targets_do_not_overwrite_config(tmp_path):
    path = tmp_path / "fabric.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "fabric": {
                    "auth": {"mode": "service_principal"},
                    "workspace_id": LAKEHOUSE,
                }
            }
        )
    )
    original = path.read_bytes()
    with pytest.raises(setup.SetupError, match="different deployment"):
        setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    ("section", "key"),
    [
        ("capacity", "subscription_id"),
        ("capacity", "resource_group"),
        ("capacity", "capacity_name"),
        ("sql_endpoint", "server"),
        ("sql_endpoint", "database"),
    ],
)
def test_stale_capacity_and_sql_targets_are_not_overwritten(tmp_path, section, key):
    path = tmp_path / "fabric.yaml"
    original = yaml.safe_dump(
        {"fabric": {"auth": {"mode": "service_principal"}, section: {key: "old-target"}}}
    )
    path.write_text(original)
    with pytest.raises(setup.SetupError, match="different deployment"):
        setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    assert path.read_text() == original


def test_case_distinct_sql_database_name_is_not_overwritten(tmp_path):
    path = tmp_path / "fabric.yaml"
    original = yaml.safe_dump(
        {
            "fabric": {
                "auth": {"mode": "service_principal"},
                "sql_endpoint": {"database": "Warehouse"},
            }
        }
    )
    path.write_text(original)
    outputs = {
        **OUTPUTS,
        "fabric_lakehouse_sql_endpoint": {
            **OUTPUTS["fabric_lakehouse_sql_endpoint"],
            "database": "warehouse",
        },
    }

    with pytest.raises(setup.SetupError, match="SQL endpoint database.*different deployment"):
        setup.configure_fabric(path, outputs, ENVIRONMENT.copy(), None)

    assert path.read_text() == original


def test_equivalent_sql_hostname_and_database_uuid_bind_to_outputs(tmp_path):
    path = tmp_path / "fabric.yaml"
    database_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    path.write_text(
        yaml.safe_dump(
            {
                "fabric": {
                    "auth": {"mode": "service_principal"},
                    "sql_endpoint": {
                        "server": OUTPUTS["fabric_lakehouse_sql_endpoint"]["server"].upper(),
                        "database": database_id.upper(),
                    },
                }
            }
        )
    )
    outputs = {
        **OUTPUTS,
        "fabric_lakehouse_sql_endpoint": {
            **OUTPUTS["fabric_lakehouse_sql_endpoint"],
            "database": database_id,
        },
    }

    setup.configure_fabric(path, outputs, ENVIRONMENT.copy(), None)

    assert yaml.safe_load(path.read_text())["fabric"]["sql_endpoint"] == (
        outputs["fabric_lakehouse_sql_endpoint"]
    )


@pytest.mark.parametrize("field", ["server", "database"])
@pytest.mark.parametrize("invalid", [False, 0, [], {}])
def test_malformed_existing_sql_metadata_is_not_overwritten(tmp_path, field, invalid):
    path = tmp_path / "fabric.yaml"
    original = yaml.safe_dump(
        {
            "fabric": {
                "auth": {"mode": "service_principal"},
                "sql_endpoint": {field: invalid},
            }
        }
    )
    path.write_text(original)

    with pytest.raises(setup.SetupError, match=rf"fabric\.sql_endpoint\.{field} must be a string"):
        setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)

    assert path.read_text() == original


@pytest.mark.parametrize("field", ["server", "database"])
@pytest.mark.parametrize("invalid", [False, 0, [], {}])
def test_malformed_sql_output_is_not_used_to_write_config(tmp_path, field, invalid):
    path = tmp_path / "fabric.yaml"
    outputs = {
        **OUTPUTS,
        "fabric_lakehouse_sql_endpoint": {
            **OUTPUTS["fabric_lakehouse_sql_endpoint"],
            field: invalid,
        },
    }

    with pytest.raises(setup.SetupError, match=rf"Fabric SQL endpoint {field} output"):
        setup.configure_fabric(path, outputs, ENVIRONMENT.copy(), None)

    assert not path.exists()


def test_existing_sql_target_is_rejected_when_metadata_is_unavailable(tmp_path):
    path = tmp_path / "fabric.yaml"
    original = yaml.safe_dump(
        {
            "fabric": {
                "auth": {"mode": "service_principal"},
                "sql_endpoint": {"server": "unverified"},
            }
        }
    )
    path.write_text(original)
    with pytest.raises(setup.SetupError, match="Cannot verify existing Fabric SQL"):
        setup.configure_fabric(
            path, {**OUTPUTS, "fabric_lakehouse_sql_endpoint": None}, ENVIRONMENT.copy(), None
        )
    assert path.read_text() == original


@pytest.mark.parametrize("bad_id", [None, "", "bad", str(setup.UUID(int=0))])
def test_incomplete_fabric_ids_fail_before_writing(tmp_path, bad_id):
    path = tmp_path / "fabric.yaml"
    with pytest.raises(setup.SetupError):
        setup.configure_fabric(
            path, {**OUTPUTS, "fabric_workspace_id": bad_id}, ENVIRONMENT.copy(), None
        )
    assert not path.exists()


def test_existing_non_spn_config_is_not_overwritten(tmp_path):
    path = tmp_path / "fabric.yaml"
    original = "fabric:\n  auth:\n    mode: managed_identity\n"
    path.write_text(original)
    with pytest.raises(setup.SetupError, match="non-SPN"):
        setup.configure_fabric(path, OUTPUTS, ENVIRONMENT.copy(), None)
    assert path.read_text() == original


def test_opt_in_sync_requires_source_before_login(invocation):
    args, events, _ = invocation
    with pytest.raises(setup.SetupError, match="--source-data-root"):
        setup.main(args + ["--sync-inventory"])
    assert events == []


def test_requested_fabric_features_use_real_source_and_publish_flag(invocation):
    args, events, path = invocation
    source = path / "normalized"
    source.mkdir()
    setup.main(
        args
        + [
            "--stage",
            "fabric",
            "--sync-inventory",
            "--source-data-root",
            str(source),
            "--publish-data-agent",
        ]
    )
    commands = [cmd for cmd, _, _ in events]
    assert any("Sync operational ontology" in cmd for cmd in commands)
    assert commands[-1][-1] == "--publish"
    assert {
        key: events[-1][2][key]
        for key in (
            "AIOPS_DEPLOYMENT_TENANT_ID",
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
            "FABRIC_WORKSPACE_ID",
            "FABRIC_LAKEHOUSE_ID",
        )
    } == {
        "AIOPS_DEPLOYMENT_TENANT_ID": TENANT,
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": ENVIRONMENT["AZURE_SUBSCRIPTION_ID"],
        "FABRIC_WORKSPACE_ID": WORKSPACE,
        "FABRIC_LAKEHOUSE_ID": LAKEHOUSE,
    }
    config = yaml.safe_load((path / "fabric.yaml").read_text())["fabric"]
    assert config["source_data_root"] == str(source)


@pytest.mark.parametrize(
    "name",
    [
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
    ],
)
def test_fabric_setup_rejects_stale_deployment_bindings_before_publication(
    invocation, monkeypatch, name
):
    args, events, path = invocation
    monkeypatch.setenv(name, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")

    with pytest.raises(setup.SetupError, match=name):
        setup.main(args + ["--stage", "fabric", "--publish-data-agent"])

    assert not (path / "fabric.yaml").exists()
    assert not any("publish" in label for _, label, _ in events)


def test_replacing_existing_data_agent_requires_explicit_setup_flag(invocation):
    args, events, _ = invocation
    setup.main(
        args
        + [
            "--stage",
            "fabric",
            "--publish-data-agent",
            "--replace-existing-data-agent-definition",
        ]
    )
    assert events[-1][0][-2:] == ["--publish", "--replace-existing-definition"]


def test_data_agent_replacement_flag_requires_publish_opt_in(invocation):
    args, events, _ = invocation
    with pytest.raises(setup.SetupError, match="requires --publish-data-agent"):
        setup.main(args + ["--replace-existing-data-agent-definition"])
    assert events == []


def test_gold_publish_is_opt_in_and_uses_terraform_identity(invocation):
    args, events, path = invocation
    setup.main(args + ["--stage", "fabric", "--publish-gold-grounding-agent"])
    command, label, environment = events[-1]
    assert command[-2:] == [str(path / "fabric.yaml"), "--publish"]
    assert command[1].endswith("scripts/deploy-gold-grounding-agent.py")
    assert "not query acceptance" in label
    assert environment["FABRIC_GOLD_GROUNDING_AGENT_ID"] == GOLD_AGENT
    assert yaml.safe_load((path / "fabric.yaml").read_text())["fabric"][
        "gold_grounding_agent"
    ]["item_id"] == GOLD_AGENT


def test_gold_draft_replacement_requires_explicit_flag(invocation):
    args, events, _ = invocation
    setup.main(
        args
        + [
            "--stage",
            "fabric",
            "--publish-gold-grounding-agent",
            "--replace-existing-gold-grounding-definition",
        ]
    )
    assert events[-1][0][-2:] == ["--publish", "--replace-draft"]


def test_gold_draft_replacement_requires_publish_opt_in(invocation):
    args, events, _ = invocation
    with pytest.raises(setup.SetupError, match="requires --publish-gold-grounding-agent"):
        setup.main(args + ["--replace-existing-gold-grounding-definition"])
    assert events == []


@pytest.mark.parametrize("problem", ["missing-output", "stale-environment"])
def test_gold_setup_rejects_unverified_binding_before_publication(
    invocation, monkeypatch, problem
):
    args, events, path = invocation
    if problem == "missing-output":
        monkeypatch.setitem(OUTPUTS, "fabric_gold_grounding_agent_id", None)
    else:
        monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", LAKEHOUSE)
    with pytest.raises(setup.SetupError, match="Gold Data Agent|FABRIC_GOLD"):
        setup.main(args + ["--stage", "fabric", "--publish-gold-grounding-agent"])
    assert not (path / "fabric.yaml").exists()
    assert not any("publish" in label for _, label, _ in events)


def test_validation_roles_run_preview_before_apply_and_remove_contract(
    invocation, monkeypatch
):
    args, events, _ = invocation
    monkeypatch.setitem(OUTPUTS, "ontology_evidence_role_contract", {"targets": {}})
    setup.main(args + ["--stage", "fabric"])
    role_commands = [
        cmd for cmd, _, _ in events if any("reconcile_onelake" in item for item in cmd)
    ]
    assert len(role_commands) == 2
    assert "--apply" not in role_commands[0]
    assert role_commands[1][-1] == "--apply"
    contract = Path(role_commands[0][role_commands[0].index("--contract-file") + 1])
    assert not contract.exists()


def test_disabled_fabric_is_skipped_without_config(invocation, monkeypatch):
    args, events, path = invocation
    monkeypatch.setitem(OUTPUTS, "fabric_workspace_id", None)
    monkeypatch.setitem(OUTPUTS, "fabric_lakehouse_id", None)
    setup.main(args)
    assert not (path / "fabric.yaml").exists()
    assert not any(
        "publish governed remediation catalog" == label for _, label, _ in events
    )


def test_explicit_fabric_stage_fails_when_fabric_disabled(invocation, monkeypatch):
    args, events, _ = invocation
    monkeypatch.setitem(OUTPUTS, "fabric_workspace_id", None)
    monkeypatch.setitem(OUTPUTS, "fabric_lakehouse_id", None)
    with pytest.raises(setup.SetupError, match="Fabric is disabled"):
        setup.main(args + ["--stage", "fabric"])
    assert not any("publish" in label for _, label, _ in events)


def test_failure_stops_subsequent_steps_and_cleans_login(invocation, monkeypatch):
    args, events, _ = invocation
    original = setup.Setup.run

    def fail(self, cmd, label, *, capture=False):
        if label == "provision infrastructure":
            raise setup.SetupError("test provisioning failure")
        return original(self, cmd, label, capture=capture)

    monkeypatch.setattr(setup.Setup, "run", fail)
    with pytest.raises(setup.SetupError, match="provisioning failure"):
        setup.main(args)
    assert not Path(events[0][2]["AZURE_CONFIG_DIR"]).exists()
    assert not any("build" in label for _, label, _ in events)


def test_env_parser_is_literal_and_does_not_execute(tmp_path):
    path = tmp_path / "settings"
    path.write_text(
        "# comment\nexport KEY='$(touch should-not-exist)'\nJSON='{\"x\":1}'\n"
    )
    assert setup.read_env(path) == {
        "KEY": "$(touch should-not-exist)",
        "JSON": '{"x":1}',
    }


def test_diagnostics_redact_login_secret(monkeypatch, capsys):
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            a[0], 1, "", ENVIRONMENT["AZURE_CLIENT_SECRET"]
        ),
    )
    with pytest.raises(setup.SetupError, match="exit 1"):
        setup.Setup(ENVIRONMENT).run(["az", "login"], "SPN login", capture=True)
    assert ENVIRONMENT["AZURE_CLIENT_SECRET"] not in capsys.readouterr().err


def test_symlink_config_is_not_followed(tmp_path):
    target = tmp_path / "target"
    target.write_text("original")
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(setup.SetupError, match="symlink"):
        setup.private_write(link, "replacement")
    assert target.read_text() == "original"


def test_deploy_without_fabric_does_not_require_fabric_config(tmp_path):
    script = tmp_path / "infra/scripts/deploy.sh"
    script.parent.mkdir(parents=True)
    script.write_text((ROOT / "infra/scripts/deploy.sh").read_text())
    terraform = tmp_path / "infra/terraform"
    (terraform / ".terraform").mkdir(parents=True)
    env_file = tmp_path / "spn.env"
    env_file.write_text(
        "\n".join(f"{key}='{value}'" for key, value in ENVIRONMENT.items())
    )
    tools = tmp_path / "bin"
    tools.mkdir()
    fake_tf = tools / "terraform"
    fake_tf.write_text(
        '#!/bin/sh\nif [ "$1" = output ]; then '
        'printf \'{"fabric_workspace_id":{"value":null},'
        '"fabric_lakehouse_id":{"value":null}}\'; fi\n'
    )
    fake_tf.chmod(0o700)
    result = subprocess.run(
        ["bash", str(script), "apply"],
        text=True,
        capture_output=True,
        check=False,
        env={
            **os.environ,
            "PATH": f"{tools}:{os.environ['PATH']}",
            "AIOPS_ENV_FILE": str(env_file),
            "AIOPS_DEPLOYER_OBJECT_ID": CLIENT,
            "AIOPS_CAPTURE_APIM_SNAPSHOT": "false",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "Fabric disabled" in result.stdout


def test_both_mcp_apps_have_bootstrap_images():
    for filename in ("mcp_server.tf", "azure_mcp_server.tf"):
        source = (ROOT / "infra/terraform" / filename).read_text()
        image_line = next(line for line in source.splitlines() if "image  =" in line)
        assert "var.deploy_images ?" in image_line
        assert ": local.placeholder_image" in image_line


def test_manual_semantic_model_bootstrap_preserves_existing_protections():
    source = (ROOT / "infra/terraform/fabric.tf").read_text()
    model = source.split('resource "fabric_semantic_model" "aiops"', 1)[1].split(
        'resource "fabric_workspace_role_assignment"', 1
    )[0]
    assert "var.enable_fabric && var.enable_fabric_semantic_model" in model
    assert "prevent_destroy = true" in model
    assert "ignore_changes" in model
    variables = (ROOT / "infra/terraform/variables.tf").read_text()
    flag = variables.split('variable "enable_fabric_semantic_model"', 1)[1].split(
        'variable "fabric_capacity_sku"', 1
    )[0]
    assert "default     = true" in flag
