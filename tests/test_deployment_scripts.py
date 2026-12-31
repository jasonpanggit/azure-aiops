"""Exercise deployment scripts with synthetic settings and offline CLI fakes."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.terraform_state_fixtures import initialized_local_state

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = {
    "AZURE_SUBSCRIPTION_ID": "11111111-1111-1111-1111-111111111111",
    "AZURE_TENANT_ID": "22222222-2222-2222-2222-222222222222",
    "AZURE_CLIENT_ID": "33333333-3333-3333-3333-333333333333",
    "AZURE_CLIENT_SECRET": "synthetic-secret",
    "NEXT_PUBLIC_ENTRA_CLIENT_ID": "44444444-4444-4444-4444-444444444444",
    "NEXT_PUBLIC_ENTRA_TENANT_ID": "22222222-2222-2222-2222-222222222222",
    "NEXT_PUBLIC_ENTRA_API_SCOPE": "api://synthetic-audience/access_as_user",
    "AIOPS_ENTRA_API_AUDIENCE": "synthetic-audience",
    "AIOPS_DATA_AGENT_OBO_AUDIENCE": "",
    "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": "",
    "AIOPS_ENTRA_GRANTS_JSON": '{"subject":[{"role":"admin"}]}',
    "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID": "55555555-5555-5555-5555-555555555555",
    "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID": "66666666-6666-6666-6666-666666666666",
}
PLAN_VARIABLES = {
    "subscription_id": "AZURE_SUBSCRIPTION_ID",
    "tenant_id": "AZURE_TENANT_ID",
    "client_id": "AZURE_CLIENT_ID",
    "client_secret": "AZURE_CLIENT_SECRET",
    "entra_web_client_id": "NEXT_PUBLIC_ENTRA_CLIENT_ID",
    "entra_api_audience": "AIOPS_ENTRA_API_AUDIENCE",
    "entra_api_user_scope": "NEXT_PUBLIC_ENTRA_API_SCOPE",
    "entra_data_agent_obo_audience": "AIOPS_DATA_AGENT_OBO_AUDIENCE",
    "entra_data_agent_obo_user_scope": "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE",
    "entra_grants_json": "AIOPS_ENTRA_GRANTS_JSON",
    "fabric_workspace_owner_object_id": "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID",
    "fabric_workspace_provisioning_group_object_id": (
        "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID"
    ),
}

SYNTHETIC_SAVED_PLAN = b"PK\x03\x04reviewed plan fixture"
CANDIDATE_SUFFIX_INPUT = "api_candidate_revision_suffix"

FAKE_CLI = """#!/usr/bin/env python3
import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
event = {"tool": tool, "args": args}
state = Path(os.environ["TEST_STATE"])
context = None
if os.environ.get("TEST_CAPTURE_BUILD_SOURCE"):
    if tool == "docker":
        context = Path(args[-1])
    elif tool == "az" and args[:2] == ["acr", "build"]:
        context = Path.cwd()
    if context is not None:
        event["source_files"] = {
            name: (context / name).read_text()
            for name in ("src/app.py", "src/untouched.py", "index.js")
            if (context / name).is_file()
        }
if (tool == "terraform" and args and args[0] in ("show", "apply")
        and os.environ.get("TEST_CAPTURE_PLAN_BYTES")):
    plan_path = Path(args[-1])
    event["plan_sha256"] = hashlib.sha256(plan_path.read_bytes()).hexdigest()
    event["plan_mode"] = stat.S_IMODE(plan_path.stat().st_mode)
    if args[0] == "show" and os.environ.get("TEST_MUTATE_ORIGINAL_PLAN"):
        Path(os.environ["TEST_MUTATE_ORIGINAL_PLAN"]).write_text("changed after inspection")
for arg in args:
    if arg.startswith("-var-file="):
        file = Path(arg.split("=", 1)[1])
        event["setup_variables"] = json.loads(file.read_text())
        event["setup_file_mode"] = stat.S_IMODE(file.stat().st_mode)
        if os.environ.get("TEST_REAL_TERRAFORM"):
            probe = subprocess.run(
                [os.environ["TEST_REAL_TERRAFORM"], "console", "-no-color",
                 "-var=tenant_id=wrong",
                 "-var=enable_fabric_data_agent_delegation_check=true",
                 "-var=enable_fabric_data_agent_obo_identity_attachment=true", arg],
                cwd=os.environ["TEST_PROBE_MODULE"],
                input=("jsonencode({tenant=var.tenant_id, "
                       "diagnostic=var.enable_fabric_data_agent_delegation_check, "
                       "attachment=var.enable_fabric_data_agent_obo_identity_attachment})\\n"),
                text=True, capture_output=True, check=False,
            )
            event["probe_code"] = probe.returncode
            event["probe_stdout"] = probe.stdout
            event["probe_stderr"] = probe.stderr
with Path(os.environ["TEST_LOG"]).open("a") as log:
    log.write(json.dumps(event) + "\\n")
if tool == "terraform":
    if args and args[0] == "show":
        print(os.environ["TEST_PLAN_JSON"])
    elif args and args[0] == "console":
        expression = sys.stdin.readline().strip()
        answers = {"var.copilot_rollout_mode": "compatibility", "var.api_image_digest": ""}
        if expression.startswith('var.api_candidate_revision_suffix =='):
            if os.environ.get("TEST_SUFFIX_CONSOLE_FAIL"):
                sys.exit(2)
            name = "api_candidate_revision_suffix"
            suffix = os.environ.get("TF_VAR_" + name, "")
            isolated = os.environ.get("TF_VAR_api_isolated_staging", "false")
            for path in [Path("terraform.tfvars.json"), *sorted(Path.cwd().glob("*.auto.tfvars.json"))]:
                if path.exists():
                    values = json.loads(path.read_text())
                    suffix = values.get(name, suffix)
                    isolated = values.get("api_isolated_staging", isolated)
            options = iter(args[1:])
            for option in options:
                flag, separator, value = option.lstrip("-").partition("=")
                if flag not in ("var", "var-file"):
                    continue
                if not separator:
                    value = next(options)
                if flag == "var-file":
                    values = json.loads(Path(value).read_text())
                    suffix = values.get(name, suffix)
                    isolated = values.get("api_isolated_staging", isolated)
                elif value.startswith(name + "="):
                    suffix = value.split("=", 1)[1]
                elif value.startswith("api_isolated_staging="):
                    isolated = value.split("=", 1)[1]
            answers[expression] = "unset" if suffix == "" and isolated in (False, "false") else "configured"
        if expression not in answers:
            sys.exit(2)
        print(json.dumps(answers[expression]))
    elif args[:2] == ["state", "list"]:
        print("azurerm_resource_group.example")
    elif args[:2] == ["output", "-json"]:
        print(os.environ.get("TEST_OUTPUT_JSON", "{}"))
    elif args[:3] == ["output", "-raw", "container_registry"]:
        print("syntheticregistry.azurecr.io")
elif tool == "az":
    if args[:2] == ["account", "show"]:
        if "--query" in args:
            name = args[args.index("--query") + 1]
            print(os.environ["TEST_ACTIVE_SUBSCRIPTION" if name == "id" else "TEST_ACTIVE_TENANT"])
        else:
            print(json.dumps({"id": os.environ["TEST_ACTIVE_SUBSCRIPTION"],
                              "tenantId": os.environ["TEST_ACTIVE_TENANT"]}))
    elif args[:3] == ["containerapp", "revision", "list"]:
        print(os.environ["TEST_REVISIONS_JSON"])
    elif args[:2] == ["acr", "show"]:
        registry_id = ("/subscriptions/" + os.environ["TEST_REGISTRY_SUBSCRIPTION"] +
                       "/resourceGroups/rg/providers/Microsoft.ContainerRegistry/registries/syntheticregistry")
        if "--query" in args:
            print(registry_id)
        else:
            print(json.dumps({"id": registry_id, "loginServer": "syntheticregistry.azurecr.io"}))
    elif args[:3] == ["acr", "repository", "list"]:
        if os.environ.get("TEST_REGISTRY_LIST_FAILURE"):
            sys.exit(1)
        if os.environ.get("TEST_REGISTRY_INVALID_JSON"):
            print("{}")
        else:
            print(json.dumps(sorted({path.name.split("__", 1)[0] for path in state.iterdir()})))
    elif args[:3] == ["acr", "repository", "show-tags"]:
        if os.environ.get("TEST_TAG_LIST_FAILURE"):
            sys.exit(1)
        repository = args[args.index("--repository") + 1]
        print(json.dumps([
            path.name.split("__", 1)[1] for path in state.iterdir()
            if path.name.startswith(repository + "__")
        ]))
    elif args[:3] == ["acr", "repository", "show"]:
        image = args[args.index("--image") + 1]
        if "@sha256:" in image and "TEST_REGISTRY_IMAGE_JSON" in os.environ:
            print(os.environ["TEST_REGISTRY_IMAGE_JSON"])
        else:
            exists = (state / image.replace(":", "__")).exists()
            if exists and "--query" in args and "--output" in args:
                print(json.dumps({"name": image.split(":", 1)[1], "digest": "sha256:" + "a" * 64}))
            sys.exit(0 if exists else 1)
    elif args[:2] == ["acr", "build"]:
        image = args[args.index("--image") + 1].replace(":", "__")
        (state / image).touch()
elif tool == "docker":
    if args[:2] == ["image", "inspect"]:
        print(os.environ["TEST_DOCKER_IMAGE_INSPECT"])
    elif args[0] == "create":
        print("a" * 64)
    elif args[0] == "cp":
        payload = base64.b64decode(os.environ["TEST_IMAGE_MANIFEST"])
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w") as archive:
            entry = tarfile.TarInfo("specialists.v1.json")
            entry.size = len(payload)
            archive.addfile(entry, io.BytesIO(payload))
        sys.stdout.buffer.write(output.getvalue())
    elif args[0] == "rm":
        print(args[-1])
    else:
        image = args[args.index("--tag") + 1].split("/")[-1].replace(":", "__")
        (state / image).touch()
if context is not None and os.environ.get("TEST_MUTATE_BUILD_CONTEXT") and "aiops-api" in image:
    (context / "src/app.py").write_text("tampered after build\\n")
"""


def _saved_plan(settings):
    return {
        "configuration": {"root_module": {
            "variables": {"enable_fabric": {"default": True}},
            "resources": [{
                "address": "azurerm_container_app.api",
                "expressions": {"template": [{}]},
            }],
        }},
        "variables": {
            "enable_fabric": {"value": True},
            "copilot_rollout_mode": {"value": "compatibility"},
            **{
                variable: {"value": settings[setting]}
                for variable, setting in PLAN_VARIABLES.items()
            },
        },
    }


@pytest.fixture
def offline_scripts(tmp_path):
    root = tmp_path / "repo"
    scripts = root / "infra" / "scripts"
    scripts.mkdir(parents=True)
    (root / "infra" / "terraform" / ".terraform").mkdir(parents=True)
    # deploy.sh needs the fixed local state path and an initialized local backend.
    state_environment = initialized_local_state(tmp_path, root / "infra" / "terraform")
    web = root / "web"
    web.mkdir()
    for name in (
        "deploy.sh", "build-and-push.sh", "build_source_context.py",
        "deployment_plan_guard.py",
        "import_api_live_environment.py", "setup-platform.py",
    ):
        (scripts / name).write_text((ROOT / "infra/scripts" / name).read_text())
    # An empty helper keeps the real account's staging journal out of these tests.
    (scripts / "staging_journal.py").write_text("")
    (web / "validate-entra-build.sh").write_text(
        (ROOT / "web/validate-entra-build.sh").read_text()
    )
    env_file = tmp_path / "setup.env"
    env_file.write_text(
        "\n".join(f"{key}='{value}'" for key, value in SETTINGS.items()) + "\n"
    )
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("terraform", "az", "docker"):
        path = tools / name
        path.write_text(FAKE_CLI)
        path.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    log = tmp_path / "commands.jsonl"
    plan = _saved_plan(SETTINGS)
    environment = {
        **os.environ,
        **state_environment,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "AIOPS_ENV_FILE": str(env_file),
        "AIOPS_DEPLOYER_OBJECT_ID": "synthetic-object",
        "AIOPS_CAPTURE_APIM_SNAPSHOT": "false",
        "AIOPS_DEFER_CATALOG_PUBLICATION": "true",
        "AIOPS_BUILD_MODE": "local",
        "TEST_LOG": str(log),
        "TEST_STATE": str(state),
        "TEST_PLAN_JSON": json.dumps(plan),
        "TEST_ACTIVE_SUBSCRIPTION": SETTINGS["AZURE_SUBSCRIPTION_ID"],
        "TEST_ACTIVE_TENANT": SETTINGS["AZURE_TENANT_ID"],
        "TEST_REGISTRY_SUBSCRIPTION": SETTINGS["AZURE_SUBSCRIPTION_ID"],
    }

    def run(script, *args, extra_env=None):
        result = subprocess.run(
            ["bash", str(scripts / script), *args],
            env={**environment, **(extra_env or {})},
            text=True,
            capture_output=True,
            check=False,
        )
        events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return result, events

    # The API image bakes the exact commit it was built from, so the fixture
    # repository needs a real HEAD and a clean worktree.
    git_environment = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    for git_args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "fixture"]):
        subprocess.run(
            ["git", "-C", str(root), *git_args],
            env=git_environment, check=True, capture_output=True,
        )
    return run, state, tmp_path


@pytest.mark.parametrize(
    "mismatch",
    # "subscription_id" (capacity binding) returns with the setup-platform slice.
    [None, "workspace_id", "lakehouse_id", "tenant_id", "client_id", "missing"],
)
def test_catalog_publication_verifies_target_and_ignores_ambient_json(
    offline_scripts, mismatch
):
    run, _, path = offline_scripts
    workspace = "77777777-7777-7777-7777-777777777777"
    lakehouse = "88888888-8888-8888-8888-888888888888"
    outputs = {
        "fabric_workspace_id": workspace,
        "fabric_lakehouse_id": lakehouse,
        "resource_group_name": "test-rg",
        "fabric_capacity_name": "test-capacity",
        "fabric_lakehouse_sql_endpoint": {"server": "sql.example.test", "database": "db"},
        "fabric_ontology_name": "TestOntology",
    }
    config = {
        "fabric": {
            "auth": {
                "mode": "service_principal",
                "tenant_id": SETTINGS["AZURE_TENANT_ID"],
                "client_id": SETTINGS["AZURE_CLIENT_ID"],
                "client_secret_env": "FABRIC_CLIENT_SECRET",
            },
            "workspace_id": workspace,
            "lakehouse_id": lakehouse,
            "capacity": {
                "subscription_id": SETTINGS["AZURE_SUBSCRIPTION_ID"],
                "resource_group": "test-rg",
                "capacity_name": "test-capacity",
            },
            "sql_endpoint": outputs["fabric_lakehouse_sql_endpoint"].copy(),
            "ontology": {"ontology_name": "TestOntology"},
        }
    }
    fabric = config["fabric"]
    if mismatch in {"workspace_id", "lakehouse_id"}:
        fabric[mismatch] = "99999999-9999-9999-9999-999999999999"
    elif mismatch in {"tenant_id", "client_id"}:
        fabric["auth"][mismatch] = "99999999-9999-9999-9999-999999999999"
    elif mismatch == "subscription_id":
        fabric["capacity"]["subscription_id"] = "99999999-9999-9999-9999-999999999999"
    elif mismatch == "missing":
        del fabric["auth"]["tenant_id"]
    config_path = path / "fabric.yaml"
    config_path.write_text(yaml.safe_dump(config))
    original = config_path.read_bytes()
    onboarding = path / "repo/src/onboarding"
    onboarding.mkdir(parents=True)
    (onboarding / "__init__.py").write_text("")
    (onboarding / "cli.py").write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "event = {'tool': 'catalog', 'override': os.environ.get('AIOPS_FABRIC_CONFIG_JSON')}\n"
        "with Path(os.environ['TEST_LOG']).open('a') as log:\n"
        "    log.write(json.dumps(event) + '\\n')\n"
    )
    result, events = run(
        "deploy.sh",
        "apply",
        extra_env={
            "AIOPS_DEFER_CATALOG_PUBLICATION": "false",
            "AIOPS_FABRIC_CONFIG": str(config_path),
            "AIOPS_FABRIC_CONFIG_JSON": '{"fabric":{"workspace_id":"stale"}}',
            "AIOPS_PYTHON": sys.executable,
            "TEST_OUTPUT_JSON": json.dumps({key: {"value": value} for key, value in outputs.items()}),
        },
    )
    catalog = [event for event in events if event["tool"] == "catalog"]
    if mismatch is None:
        assert result.returncode == 0, result.stderr
        assert catalog == [{"tool": "catalog", "override": None}]
    else:
        assert result.returncode != 0
        assert not catalog
    assert config_path.read_bytes() == original
    assert SETTINGS["AZURE_CLIENT_SECRET"] not in result.stdout + result.stderr


def test_catalog_publication_rejects_missing_terraform_outputs(offline_scripts):
    run, _, _ = offline_scripts
    result, events = run(
        "deploy.sh",
        "apply",
        extra_env={
            "AIOPS_DEFER_CATALOG_PUBLICATION": "false",
            "TEST_OUTPUT_JSON": json.dumps({"fabric_workspace_id": {"value": "workspace"}}),
        },
    )
    assert result.returncode != 0
    assert "missing Fabric Terraform outputs" in result.stderr
    assert not any(event["tool"] == "catalog" for event in events)


@pytest.mark.parametrize("command", ["plan", "apply", "destroy"])
def test_setup_var_file_overrides_other_values_without_exposing_secrets(
    offline_scripts, command
):
    run, _, _ = offline_scripts
    result, events = run(
        "deploy.sh",
        command,
        "-var=tenant_id=wrong-tenant",
        "-var=client_secret=wrong-secret",
        "-var=entra_api_audience=wrong-audience",
    )
    assert result.returncode == 0, result.stderr
    event = next(event for event in events if event["args"][0] == command)
    assert event["args"][-1].startswith("-var-file=")
    assert event["setup_file_mode"] == stat.S_IRUSR | stat.S_IWUSR
    assert event["setup_variables"] == {
        **{
            variable: SETTINGS[setting]
            for variable, setting in PLAN_VARIABLES.items()
        },
        "enable_fabric_data_agent_delegation_check": False,
        "enable_fabric_data_agent_obo_identity_attachment": False,
        CANDIDATE_SUFFIX_INPUT: "",
        "api_isolated_staging": False,
    }
    assert SETTINGS["AZURE_CLIENT_SECRET"] not in " ".join(event["args"])
    assert SETTINGS["AZURE_CLIENT_SECRET"] not in result.stdout + result.stderr
    assert not Path(event["args"][-1].split("=", 1)[1]).exists()


@pytest.mark.parametrize(
    ("setting", "reported_name"),
    [
        ("AZURE_SUBSCRIPTION_ID", "ARM_SUBSCRIPTION_ID"),
        ("AZURE_TENANT_ID", "ARM_TENANT_ID"),
        ("AZURE_CLIENT_ID", "ARM_CLIENT_ID"),
        ("AZURE_CLIENT_SECRET", "ARM_CLIENT_SECRET"),
        ("NEXT_PUBLIC_ENTRA_CLIENT_ID", "ENTRA_WEB_CLIENT_ID"),
        ("AIOPS_ENTRA_API_AUDIENCE", "ENTRA_API_AUDIENCE"),
        ("AIOPS_ENTRA_GRANTS_JSON", "ENTRA_GRANTS_JSON"),
    ],
)
@pytest.mark.parametrize("blank", [False, True])
def test_missing_required_setup_value_stops_before_terraform(
    offline_scripts, setting, reported_name, blank
):
    run, _, path = offline_scripts
    env_file = path / "setup.env"
    values = {key: value for key, value in SETTINGS.items() if key != setting}
    if blank:
        values[setting] = ""
    env_file.write_text("\n".join(f"{key}='{value}'" for key, value in values.items()) + "\n")

    result, events = run("deploy.sh", "plan")

    assert result.returncode != 0
    assert f"deploy: {reported_name} could not be read from " in result.stderr
    assert SETTINGS["AZURE_CLIENT_SECRET"] not in result.stdout + result.stderr
    assert events == []


def test_import_setup_vars_follow_user_options_before_resource_address(offline_scripts):
    run, _, _ = offline_scripts
    result, events = run(
        "deploy.sh", "import", "-var=tenant_id=wrong", "example.resource", "resource-id"
    )
    assert result.returncode == 0, result.stderr
    event = next(event for event in events if event["args"][0] == "import")
    assert event["args"][-3].startswith("-var-file=")
    assert event["args"][-2:] == ["example.resource", "resource-id"]
    assert event["setup_variables"]["tenant_id"] == SETTINGS["AZURE_TENANT_ID"]


def test_optional_setup_values_override_ambient_and_other_var_flags(offline_scripts):
    run, _, path = offline_scripts
    with (path / "setup.env").open("a") as env_file:
        env_file.write(
            "\nAIOPS_DEPLOYER_OBJECT_ID=setup-object\n"
            "AIOPS_APIM_NAME=setup-apim\n"
            "AIOPS_FOUNDRY_MODEL_CAPACITY=50\n"
            "AIOPS_AGENT_ORCHESTRATION_MODE=deterministic\n"
        )
    result, events = run(
        "deploy.sh", "plan", "-var=apim_name=other",
        extra_env={
            "AIOPS_DEPLOYER_OBJECT_ID": "ambient-object",
            "AIOPS_APIM_NAME": "ambient-apim",
            "TF_VAR_agent_orchestration_mode": "canonical",
            "TF_VAR_fabric_workspace_owner_object_id": "ambient-owner",
            "TF_VAR_fabric_workspace_provisioning_group_object_id": "ambient-group",
        },
    )
    assert result.returncode == 0, result.stderr
    variables = next(event["setup_variables"] for event in events if event["args"][0] == "plan")
    assert variables["deployer_object_id"] == "setup-object"
    assert variables["apim_name"] == "setup-apim"
    assert variables["foundry_model_capacity"] == "50"
    assert variables["agent_orchestration_mode"] == "deterministic"
    assert variables["fabric_workspace_owner_object_id"] == SETTINGS[
        "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID"
    ]
    assert variables["fabric_workspace_provisioning_group_object_id"] == SETTINGS[
        "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID"
    ]
    assert not any(event["tool"] == "az" for event in events)


@pytest.mark.parametrize(("command", "source"), [
    ("apply", "-var="),
    ("apply", "--var"),
    ("plan", "environment"),
    ("apply", "automatic-file"),
    ("apply", "explicit-file"),
    ("apply", "unknown"),
])
def test_ordinary_deployment_refuses_configured_or_unknown_candidate(offline_scripts, command, source):
    run, _, path = offline_scripts
    args = []
    env = {}
    value = "synthetic-candidate"
    if source == "-var=":
        args.append(f"-var={CANDIDATE_SUFFIX_INPUT}={value}")
    elif source == "--var":
        args.extend(("--var", f"{CANDIDATE_SUFFIX_INPUT}={value}"))
    elif source == "environment":
        env["TF_VAR_" + CANDIDATE_SUFFIX_INPUT] = value
    elif source == "automatic-file":
        automatic = path / "repo" / "infra" / "terraform" / "staging.auto.tfvars.json"
        automatic.write_text(json.dumps({CANDIDATE_SUFFIX_INPUT: value}))
    elif source == "explicit-file":
        var_file = path / "options.tfvars.json"
        var_file.write_text(json.dumps({CANDIDATE_SUFFIX_INPUT: value}))
        args.extend(("--var-file", str(var_file)))
    else:
        env["TEST_SUFFIX_CONSOLE_FAIL"] = "1"

    result, events = run("deploy.sh", command, *args, extra_env=env)

    assert result.returncode != 0
    assert "candidate suffix" in result.stderr
    assert value not in result.stderr
    assert [event["args"][0] for event in events] == ["console"]


def test_effective_empty_candidate_is_bound_by_protected_setup(offline_scripts):
    run, _, _ = offline_scripts
    result, events = run(
        "deploy.sh", "apply", f"--var={CANDIDATE_SUFFIX_INPUT}=",
        extra_env={"TF_VAR_" + CANDIDATE_SUFFIX_INPUT: "overridden-candidate"},
    )
    assert result.returncode == 0, result.stderr
    apply = next(event for event in events if event["args"][0] == "apply")
    assert apply["args"][-1].startswith("-var-file=")
    assert apply["setup_variables"][CANDIDATE_SUFFIX_INPUT] == ""
    assert apply["setup_variables"]["api_isolated_staging"] is False
    assert apply["setup_file_mode"] == 0o600


@pytest.mark.parametrize("command", ["apply", "destroy", "import"])
@pytest.mark.parametrize("source", ["cli", "environment", "auto-file", "explicit-file"])
def test_ordinary_deployment_refuses_isolated_mode(offline_scripts, source, command):
    run, _, path = offline_scripts
    args = []
    env = {}
    if source == "cli":
        args = ["--var=api_isolated_staging=true"]
    elif source == "environment":
        env["TF_VAR_api_isolated_staging"] = "true"
    elif source == "auto-file":
        var_file = path / "repo" / "infra" / "terraform" / "staging.auto.tfvars.json"
        var_file.write_text(json.dumps({"api_isolated_staging": True}))
    else:
        var_file = path / "isolated.tfvars.json"
        var_file.write_text(json.dumps({"api_isolated_staging": True}))
        args = ["-var-file", str(var_file)]
    if command == "import":
        args += ["azurerm_container_app.api", "/subscriptions/synthetic"]
    result, events = run("deploy.sh", command, *args, extra_env=env)
    assert result.returncode != 0
    assert "disabled isolated staging" in result.stderr
    assert not any(event["args"][0] == command for event in events)


@pytest.mark.parametrize("command", ["destroy", "import"])
def test_ordinary_operations_remain_available_without_staging(offline_scripts, command):
    run, _, _ = offline_scripts
    args = ["azurerm_container_app.api", "/subscriptions/synthetic"] if command == "import" else []
    result, events = run("deploy.sh", command, *args)
    assert result.returncode == 0, result.stderr
    assert any(event["args"][0] == command for event in events)


@pytest.mark.parametrize("command", ["destroy", "import"])
def test_ordinary_operations_refuse_candidate_suffix(offline_scripts, command):
    run, _, _ = offline_scripts
    args = ["-var=api_candidate_revision_suffix=candidate"]
    if command == "import":
        args += ["azurerm_container_app.api", "/subscriptions/synthetic"]
    result, events = run("deploy.sh", command, *args)
    assert result.returncode != 0
    assert not any(event["args"][0] == command for event in events)


@pytest.mark.parametrize("command", ["destroy", "import"])
def test_ordinary_operations_refuse_inherited_command_args(offline_scripts, command):
    run, _, _ = offline_scripts
    args = ["azurerm_container_app.api", "/subscriptions/synthetic"] if command == "import" else []
    result, events = run(
        "deploy.sh", command, *args,
        extra_env={f"TF_CLI_ARGS_{command}": "-var=api_isolated_staging=true"},
    )
    assert result.returncode != 0
    assert not any(event["args"][0] == command for event in events)


def test_saved_plan_checks_optional_setup_settings(offline_scripts):
    run, _, path = offline_scripts
    with (path / "setup.env").open("a") as env_file:
        env_file.write("\nAIOPS_APIM_NAME=setup-apim\n")
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run("deploy.sh", "apply", str(plan_file))
    assert result.returncode != 0
    assert "apim_name" in result.stderr
    assert not any(event["args"][0] == "apply" for event in events)


@pytest.mark.parametrize(
    "setting",
    [
        "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID",
        "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID",
    ],
)
def test_missing_fabric_principal_cannot_inherit_ambient_or_saved_plan(offline_scripts, setting):
    run, _, path = offline_scripts
    env_file = path / "setup.env"
    env_file.write_text(
        "\n".join(
            line for line in env_file.read_text().splitlines()
            if not line.startswith(f"{setting}=")
        )
        + "\n"
    )
    variable = next(name for name, name_setting in PLAN_VARIABLES.items() if name_setting == setting)
    result, events = run(
        "deploy.sh", "plan", extra_env={"TF_VAR_" + variable: "ambient-principal"}
    )
    assert result.returncode == 0, result.stderr
    plan_event = next(event for event in events if event["args"][0] == "plan")
    assert plan_event["setup_variables"][variable] == ""

    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run("deploy.sh", "apply", str(plan_file))
    assert result.returncode != 0
    assert setting in result.stderr
    assert not any(event["args"][0] == "apply" for event in events)


def test_real_terraform_reads_the_setup_file_after_other_var_flags(offline_scripts):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to verify var-file precedence")
    run, _, path = offline_scripts
    module = path / "probe"
    module.mkdir()
    (module / "variables.tf").write_text(
        "\n".join(f'variable "{name}" {{ type = string }}' for name in PLAN_VARIABLES)
        + '\nvariable "enable_fabric_data_agent_delegation_check" { type = bool }\n'
        + 'variable "enable_fabric_data_agent_obo_identity_attachment" { type = bool }\n'
        + f'variable "{CANDIDATE_SUFFIX_INPUT}" {{ type = string }}\n'
        + 'variable "api_isolated_staging" { type = bool }\n'
    )
    result, events = run(
        "deploy.sh", "plan",
        extra_env={"TEST_REAL_TERRAFORM": terraform, "TEST_PROBE_MODULE": str(module)},
    )
    assert result.returncode == 0, result.stderr
    event = next(event for event in events if event["args"][0] == "plan")
    assert event["probe_code"] == 0, event["probe_stderr"]
    assert json.loads(json.loads(event["probe_stdout"])) == {
        "tenant": SETTINGS["AZURE_TENANT_ID"],
        "diagnostic": False,
        "attachment": False,
    }


@pytest.mark.parametrize(
    "bad_variable", [None, "tenant_id", "client_secret", "entra_api_user_scope", "missing"]
)
def test_saved_plan_is_checked_before_apply(offline_scripts, bad_variable):
    run, _, path = offline_scripts
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    plan = _saved_plan(SETTINGS)
    if bad_variable == "missing":
        del plan["variables"]["subscription_id"]
    elif bad_variable:
        plan["variables"][bad_variable]["value"] = "other-deployment"
    result, events = run(
        "deploy.sh", "apply", "-auto-approve", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    commands = [event["args"][0] for event in events]
    if bad_variable:
        assert result.returncode != 0
        assert "apply" not in commands
        assert ("subscription_id" if bad_variable == "missing" else bad_variable) in result.stderr
        assert SETTINGS["AZURE_CLIENT_SECRET"] not in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert commands.index("show") < commands.index("apply")


def test_mistyped_command_is_rejected_before_terraform(offline_scripts):
    run, _, _ = offline_scripts
    result, events = run("deploy.sh", "aply")
    assert result.returncode != 0
    assert "unknown command 'aply'" in result.stderr
    assert events == []


@pytest.mark.parametrize(("weights", "selected"), [
    ((100,), "r0"), ((100, 0, 0), "r0"), ((0, 100), "r1"),
    ((50, 50), ""), ((99, 0), ""), ((0, 0), ""), ((100, None), ""),
])
def test_revision_admission_ignores_only_zero_traffic_rollback_targets(weights, selected):
    script = (ROOT / "infra/scripts/deploy.sh").read_text()
    function = script.split("validate_running_api_revision() {", 1)[1]
    program = function.split("python3 -c '", 1)[1].split("' 2>/dev/null", 1)[0]
    revisions = [{"name": f"r{index}", "properties": {
        "active": True, "healthState": "Healthy",
        **({} if weight is None else {"trafficWeight": weight}),
        "template": {"containers": [{"image": "image"}]},
    }} for index, weight in enumerate(weights)]
    result = subprocess.run(
        [sys.executable, "-c", program], input=json.dumps(revisions),
        text=True, capture_output=True, check=True,
    )
    assert result.stdout.split("\t")[0] == selected


@pytest.mark.parametrize(("mode", "allowed"), [
    ("compatibility", True), ("shadow", True), ("canary", False), ("default", False),
    (None, False),
])
def test_saved_plan_cannot_carry_an_authorization_release(offline_scripts, mode, allowed):
    # The console (checkout tfvars) still says compatibility; only the plan differs.
    run, _, path = offline_scripts
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    plan = _saved_plan(SETTINGS)
    if mode is None:
        del plan["variables"]["copilot_rollout_mode"]
    else:
        plan["variables"]["copilot_rollout_mode"]["value"] = mode
    result, events = run(
        "deploy.sh", "apply", "-auto-approve", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert (result.returncode == 0) is allowed, result.stderr
    assert ("apply" in [event["args"][0] for event in events]) is allowed
    if not allowed:
        assert "two-apply workflow" in result.stderr


@pytest.mark.parametrize(("case", "allowed"), [
    ("provider-computed", True),
    ("known-empty", True),
    ("candidate-input", False),
    ("malformed-input", False),
    ("nonempty-default", False),
    ("literal-template-suffix", False),
    ("missing-config", False),
    ("isolated-mode", False),
    ("invalid-isolated-mode", False),
    ("numeric-isolated-mode", False),
    ("missing-isolated-mode-value", False),
    ("missing-isolated-mode-declaration", False),
])
def test_saved_plan_requires_unset_candidate_configuration(offline_scripts, case, allowed):
    run, _, path = offline_scripts
    plan_file = path / "-saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    plan = _saved_plan(SETTINGS)
    root = plan["configuration"]["root_module"]
    template = root["resources"][0]["expressions"]["template"][0]
    if case in ("known-empty", "candidate-input", "malformed-input", "nonempty-default"):
        root["variables"][CANDIDATE_SUFFIX_INPUT] = {
            "default": "unapproved" if case == "nonempty-default" else ""
        }
        template["revision_suffix"] = {"references": [f"var.{CANDIDATE_SUFFIX_INPUT}"] * 2}
    if case in ("known-empty", "provider-computed"):
        plan["resource_changes"] = [{
            "address": "azurerm_container_app.api",
            "change": {
                "actions": ["update"],
                "before": {"template": [{"revision_suffix": "provider-generated"}]},
                "after": {"template": [{"revision_suffix": "provider-generated"}]},
            },
        }]
    elif case == "candidate-input":
        plan["variables"][CANDIDATE_SUFFIX_INPUT] = {"value": "unapproved"}
    elif case == "malformed-input":
        plan["variables"][CANDIDATE_SUFFIX_INPUT] = {}
    elif case == "literal-template-suffix":
        template["revision_suffix"] = {"constant_value": "unapproved"}
    elif case == "missing-config":
        del plan["configuration"]
    elif case in ("isolated-mode", "invalid-isolated-mode", "numeric-isolated-mode"):
        plan["variables"]["api_isolated_staging"] = {
            "value": {"isolated-mode": True, "invalid-isolated-mode": "true",
                      "numeric-isolated-mode": 0}[case]
        }
        plan["configuration"]["root_module"]["variables"]["api_isolated_staging"] = {"default": False}
    elif case == "missing-isolated-mode-value":
        plan["configuration"]["root_module"]["variables"]["api_isolated_staging"] = {"default": False}
    elif case == "missing-isolated-mode-declaration":
        plan["variables"]["api_isolated_staging"] = {"value": False}

    result, events = run(
        "deploy.sh", "apply", "--lock-timeout", "5s", "--", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )

    assert (result.returncode == 0) is allowed, result.stderr
    assert any(event["args"][0] == "apply" for event in events) is allowed
    assert any(event["args"][0] == "show" for event in events)
    if not allowed:
        assert "cannot prove an unset API candidate template suffix" in result.stderr
        assert "unapproved" not in result.stderr


@pytest.mark.parametrize("case", ["nonlocal", "ambiguous", "delimiter", "authorization-release"])
def test_saved_plan_replay_refuses_unbound_paths(offline_scripts, case):
    run, _, path = offline_scripts
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    args = [str(plan_file)]
    env = {}
    if case == "nonlocal":
        plan_file.write_text('{"remote_plan_format":1}')
        error = "must be a local Terraform plan archive"
    elif case == "ambiguous":
        args.append(str(path / "unresolved.tfplan"))
        error = "expected at most one existing saved plan"
    elif case == "delimiter":
        args = ["--"]
        error = "-- is only supported before a saved plan path"
    else:
        env["AIOPS_API_AUTHORIZATION_RELEASE"] = "1"
        error = "cannot replay a saved plan"

    result, events = run("deploy.sh", "apply", *args, extra_env=env)

    assert result.returncode != 0
    assert error in result.stderr
    assert not any(event["args"][0] in ("show", "apply") for event in events)


@pytest.mark.parametrize(
    ("scope", "expected_success"),
    [
        ("", False),
        ("api://other/access_as_user", False),
        ("api://synthetic-audience/.default", False),
        ("api://synthetic-audience/access as user", False),
        ("api://synthetic-audience/Records.Read/write:1!", True),
    ],
)
def test_saved_obo_plan_requires_a_valid_setup_scope(
    offline_scripts, scope, expected_success
):
    run, _, path = offline_scripts
    env_file = path / "setup.env"
    env_file.write_text(
        "\n".join(
            f"{key}='{scope if key == 'NEXT_PUBLIC_ENTRA_API_SCOPE' else value}'"
            for key, value in SETTINGS.items()
        )
        + "\n"
    )
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    plan = _saved_obo_plan({**SETTINGS, "NEXT_PUBLIC_ENTRA_API_SCOPE": scope})

    result, events = run(
        "deploy.sh", "apply", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert (result.returncode == 0) is expected_success, result.stderr
    assert any(event["args"][0] == "apply" for event in events) is expected_success
    if not expected_success:
        assert "NEXT_PUBLIC_ENTRA_API_SCOPE" in result.stderr


@pytest.mark.parametrize(
    ("enabled", "audience", "expected_success"),
    [
        (False, f"api://{SETTINGS['AZURE_CLIENT_ID']}", True),
        (True, f"api://{SETTINGS['AZURE_CLIENT_ID']}", False),
        (True, SETTINGS["AZURE_CLIENT_ID"], False),
        (True, f"API://{SETTINGS['AZURE_CLIENT_ID']}", False),
        (True, "api://separate-api-application", True),
    ],
)
def test_saved_obo_plan_rejects_the_deployment_application(
    offline_scripts, enabled, audience, expected_success
):
    run, _, path = offline_scripts
    settings = {
        **SETTINGS,
        "AIOPS_ENTRA_API_AUDIENCE": audience,
        "NEXT_PUBLIC_ENTRA_API_SCOPE": f"{audience}/access_as_user",
    }
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity"]["value"] = enabled

    result, events = run(
        "deploy.sh", "apply", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert (result.returncode == 0) is expected_success, result.stderr
    assert any(event["args"][0] == "apply" for event in events) is expected_success
    if not expected_success:
        assert "distinct from the deployment service principal" in result.stderr
        assert settings["AZURE_CLIENT_SECRET"] not in result.stderr


DEDICATED_OBO_APP = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _dedicated_obo_setup(**overrides):
    primary = SETTINGS["AZURE_CLIENT_ID"]
    return {
        **SETTINGS,
        "AIOPS_ENTRA_API_AUDIENCE": f"api://{primary}",
        "NEXT_PUBLIC_ENTRA_API_SCOPE": f"api://{primary}/access_as_user",
        "AIOPS_DATA_AGENT_OBO_AUDIENCE": f"api://{DEDICATED_OBO_APP}",
        "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": f"api://{DEDICATED_OBO_APP}/delegate",
        **overrides,
    }


def _saved_obo_plan(settings):
    plan = _saved_plan(settings)
    plan["variables"].update(
        enable_fabric_data_agent_obo_identity={"value": True},
        enable_fabric_data_agent_obo_identity_attachment={"value": False},
    )
    return plan


@pytest.mark.parametrize("saved", [False, True])
def test_attachment_does_not_require_image_or_promotion_preflight(
    offline_scripts, saved
):
    run, _, path = offline_scripts
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="true")
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"]["value"] = True
    plan["resource_changes"] = [
        {"address": "azurerm_container_app.api", "change": {"actions": ["update"]}},
        {"address": "azurerm_container_app.web", "change": {"actions": ["update"]}},
    ]
    if saved:
        plan_file = path / "saved.tfplan"
        plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
        args = (str(plan_file),)
    else:
        args = ("-auto-approve",)

    result, events = run(
        "deploy.sh", "apply", *args, extra_env={"TEST_PLAN_JSON": json.dumps(plan)}
    )
    assert result.returncode == 0, result.stderr
    assert any(event["tool"] == "terraform" and event["args"][0] == "apply" for event in events)
    assert not any(event["tool"] == "docker" for event in events)
    assert not any(
        event["tool"] == "az" and event["args"][:2] == ["containerapp", "revision"]
        for event in events
    )


@pytest.mark.parametrize("attachment", [False, True])
def test_saved_plan_uses_the_inspected_private_copy(offline_scripts, attachment):
    run, _, path = offline_scripts
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY=str(attachment).lower())
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"]["value"] = attachment
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh",
        "apply",
        str(plan_file),
        extra_env={
            "TEST_PLAN_JSON": json.dumps(plan),
            "TEST_CAPTURE_PLAN_BYTES": "true",
            "TEST_MUTATE_ORIGINAL_PLAN": str(plan_file),
        },
    )
    assert result.returncode == 0, result.stderr
    inspected = next(e for e in events if e["tool"] == "terraform" and e["args"][0] == "show")
    applied = next(e for e in events if e["tool"] == "terraform" and e["args"][0] == "apply")
    copied_plan = inspected["args"][-1]
    assert copied_plan == applied["args"][-1] != str(plan_file)
    assert inspected["plan_sha256"] == applied["plan_sha256"] == hashlib.sha256(SYNTHETIC_SAVED_PLAN).hexdigest()
    assert inspected["plan_mode"] == applied["plan_mode"] == 0o600
    assert plan_file.read_text() == "changed after inspection"
    assert not Path(copied_plan).exists()


def test_attachment_does_not_require_catalog_deferral(offline_scripts):
    run, _, path = offline_scripts
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="true")
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    result, events = run(
        "deploy.sh",
        "apply",
        "-auto-approve",
        extra_env={
            "AIOPS_DEFER_CATALOG_PUBLICATION": "false",
            "TEST_OUTPUT_JSON": json.dumps({"fabric_workspace_id": {"value": "workspace"}}),
        },
    )
    assert result.returncode != 0
    assert "missing Fabric Terraform outputs" in result.stderr
    assert any(event["tool"] == "terraform" and event["args"][0] == "apply" for event in events)


@pytest.mark.parametrize(
    ("overrides", "expected_success"),
    [
        ({}, True),
        ({"AIOPS_DATA_AGENT_OBO_AUDIENCE": ""}, False),
        ({"NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": ""}, False),
        ({"AIOPS_DATA_AGENT_OBO_AUDIENCE": f"API://{DEDICATED_OBO_APP}"}, False),
        ({"AIOPS_DATA_AGENT_OBO_AUDIENCE": f"api://{DEDICATED_OBO_APP.upper()}"}, False),
        (
            {
                "AIOPS_DATA_AGENT_OBO_AUDIENCE": f"api://{SETTINGS['AZURE_CLIENT_ID']}",
                "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": f"api://{SETTINGS['AZURE_CLIENT_ID']}/delegate",
            },
            False,
        ),
        (
            {
                "AIOPS_DATA_AGENT_OBO_AUDIENCE": f"api://{SETTINGS['NEXT_PUBLIC_ENTRA_CLIENT_ID']}",
                "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": f"api://{SETTINGS['NEXT_PUBLIC_ENTRA_CLIENT_ID']}/delegate",
            },
            False,
        ),
        ({"NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": f"api://{DEDICATED_OBO_APP}/.default"}, False),
        ({"NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": f"api://{DEDICATED_OBO_APP}/invalid scope"}, False),
        ({"NEXT_PUBLIC_ENTRA_CLIENT_ID": "invalid"}, False),
        (
            {
                "AZURE_CLIENT_ID": DEDICATED_OBO_APP,
                "AIOPS_ENTRA_API_AUDIENCE": f"api://{SETTINGS['AZURE_CLIENT_ID']}",
                "NEXT_PUBLIC_ENTRA_API_SCOPE": f"api://{SETTINGS['AZURE_CLIENT_ID']}/access_as_user",
            },
            False,
        ),
    ],
)
def test_saved_plan_validates_actual_dedicated_obo_application(
    offline_scripts, overrides, expected_success
):
    run, _, path = offline_scripts
    settings = _dedicated_obo_setup(**overrides)
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh", "apply", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(_saved_obo_plan(settings))},
    )
    assert (result.returncode == 0) is expected_success, result.stderr
    assert any(event["args"][0] == "apply" for event in events) is expected_success
    assert settings["AZURE_CLIENT_SECRET"] not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "variable",
    ["entra_data_agent_obo_audience", "entra_data_agent_obo_user_scope"],
)
@pytest.mark.parametrize("missing", [False, True])
def test_saved_plan_rejects_dedicated_bindings_that_differ_from_setup(
    offline_scripts, variable, missing
):
    run, _, path = offline_scripts
    settings = _dedicated_obo_setup()
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan = _saved_obo_plan(settings)
    if missing:
        del plan["variables"][variable]
    else:
        plan["variables"][variable]["value"] = "other"
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh", "apply", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert result.returncode != 0
    assert variable in result.stderr
    assert not any(event["args"][0] == "apply" for event in events)


def test_dedicated_setup_overrides_ambient_values(offline_scripts):
    run, _, path = offline_scripts
    settings = _dedicated_obo_setup()
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    result, events = run(
        "deploy.sh", "plan",
        extra_env={
            "TF_VAR_entra_data_agent_obo_audience": "api://ambient",
            "TF_VAR_entra_data_agent_obo_user_scope": "api://ambient/wrong",
        },
    )
    assert result.returncode == 0, result.stderr
    variables = next(event["setup_variables"] for event in events if event["args"][0] == "plan")
    assert variables["entra_data_agent_obo_audience"] == settings["AIOPS_DATA_AGENT_OBO_AUDIENCE"]
    assert variables["entra_data_agent_obo_user_scope"] == settings["NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE"]


def test_legacy_saved_plan_can_omit_empty_dedicated_bindings(offline_scripts):
    run, _, path = offline_scripts
    plan = _saved_obo_plan(SETTINGS)
    plan["variables"]["enable_fabric_data_agent_obo_identity"]["value"] = False
    del plan["variables"]["entra_data_agent_obo_audience"]
    del plan["variables"]["entra_data_agent_obo_user_scope"]
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh", "apply", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert result.returncode == 0, result.stderr
    assert any(event["args"][0] == "apply" for event in events)


def test_missing_optional_scope_does_not_inherit_ambient_or_break_legacy_plan(
    offline_scripts,
):
    run, _, path = offline_scripts
    env_file = path / "setup.env"
    env_file.write_text(
        "\n".join(
            line for line in env_file.read_text().splitlines()
            if not line.startswith("NEXT_PUBLIC_ENTRA_API_SCOPE=")
        )
        + "\n"
    )
    result, events = run(
        "deploy.sh", "plan",
        extra_env={"TF_VAR_entra_api_user_scope": "api://ambient/wrong"},
    )
    assert result.returncode == 0, result.stderr
    plan_event = next(event for event in events if event["args"][0] == "plan")
    assert plan_event["setup_variables"]["entra_api_user_scope"] == ""

    plan_file = path / "legacy.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    plan = _saved_plan(SETTINGS)
    del plan["variables"]["entra_api_user_scope"]
    result, events = run(
        "deploy.sh", "apply", str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert result.returncode == 0, result.stderr
    assert any(event["args"][0] == "apply" for event in events)


@pytest.mark.parametrize(
    "override",
    [
        {"TEST_ACTIVE_SUBSCRIPTION": "another-subscription"},
        {"TEST_ACTIVE_TENANT": "another-tenant"},
        {"TEST_REGISTRY_SUBSCRIPTION": "another-subscription"},
    ],
)
def test_build_rejects_a_different_cli_or_registry_target(offline_scripts, override):
    run, _, _ = offline_scripts
    result, events = run("build-and-push.sh", "test-tag", extra_env=override)
    assert result.returncode != 0
    assert not any(event["tool"] == "docker" for event in events)
    assert "does not match" in result.stderr or "not in the setup subscription" in result.stderr


def test_build_uses_setup_web_settings_not_ambient_values(offline_scripts):
    run, _, _ = offline_scripts
    result, events = run(
        "build-and-push.sh",
        "test-tag",
        extra_env={
            "NEXT_PUBLIC_ENTRA_CLIENT_ID": "ambient-other-deployment",
            "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": "ambient-should-not-enable",
        },
    )
    assert result.returncode == 0, result.stderr
    web = next(
        event for event in events
        if event["tool"] == "docker" and "/aiops-web:test-tag" in " ".join(event["args"])
    )
    assert f"NEXT_PUBLIC_ENTRA_CLIENT_ID={SETTINGS['NEXT_PUBLIC_ENTRA_CLIENT_ID']}" in web["args"]
    assert "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE=" in web["args"]
    assert "ambient-other-deployment" not in " ".join(web["args"])
    assert "ambient-should-not-enable" not in " ".join(web["args"])


@pytest.mark.parametrize(
    "configured_scope",
    [None, "api://77777777-7777-7777-7777-777777777777/delegate"],
)
def test_build_passes_only_the_optional_setup_data_agent_scope(
    offline_scripts, configured_scope
):
    run, _, path = offline_scripts
    env_file = path / "setup.env"
    lines = [
        line for line in env_file.read_text().splitlines()
        if not line.startswith("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE=")
    ]
    if configured_scope is not None:
        lines.append(f"NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE='{configured_scope}'")
    env_file.write_text("\n".join(lines) + "\n")
    result, events = run(
        "build-and-push.sh",
        "test-tag",
        extra_env={"NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE": "ambient-should-not-enable"},
    )
    assert result.returncode == 0, result.stderr
    web = next(
        event for event in events
        if event["tool"] == "docker" and "/aiops-web:test-tag" in " ".join(event["args"])
    )
    assert f"NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE={configured_scope or ''}" in web["args"]
    assert "ambient-should-not-enable" not in " ".join(web["args"])
    other_images = [
        event for event in events
        if event["tool"] == "docker" and "/aiops-web:test-tag" not in " ".join(event["args"])
    ]
    assert all(
        not any(arg.startswith("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE=") for arg in event["args"])
        for event in other_images
    )


def test_web_dockerfile_inlines_optional_data_agent_scope():
    dockerfile = (ROOT / "web/Dockerfile").read_text()
    assert "ARG NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE" in dockerfile
    assert "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE=$NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE" in dockerfile


def test_build_does_not_reuse_unverified_web_image(offline_scripts):
    run, state, _ = offline_scripts
    (state / "aiops-web__test-tag").touch()
    result, _ = run("build-and-push.sh", "test-tag")
    assert result.returncode != 0
    assert "existing web image" in result.stderr


def _candidate_manifest(path: Path) -> Path:
    root = path / "repo"
    (root / "src").mkdir()
    (root / "src/app.py").write_text("committed app\n")
    (root / "src/untouched.py").write_text("committed untouched\n")
    (root / "web/index.js").write_text("committed web\n")
    (root / "web/Dockerfile").write_text("FROM scratch\n")
    for name in ("Dockerfile", "Dockerfile.mcp", "Dockerfile.azure-mcp"):
        (root / name).write_text("FROM scratch\n")
    (root / "infra/terraform/terraform.tfvars").write_text('image_tag = "existing"\n')
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        [
            "git", "-C", str(root), "-c", "user.name=Test",
            "-c", "user.email=test@example.test", "commit", "-qm", "base",
        ],
        check=True,
    )
    (root / "src/app.py").write_text("selected app\n")
    (root / "src/untouched.py").write_text("unselected change\n")
    (root / "web/index.js").write_text("selected web\n")
    manifest = path / "source.json"
    result = subprocess.run(
        [
            sys.executable, str(root / "infra/scripts/build_source_context.py"),
            "create", "--root", str(root), "--output", str(manifest),
            "src/app.py", "web/index.js",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return manifest


@pytest.mark.parametrize("mode", ["local", "acr"])
def test_candidate_build_uses_only_bound_source_in_both_modes(offline_scripts, mode):
    run, state, path = offline_scripts
    manifest = _candidate_manifest(path)
    tfvars = path / "repo/infra/terraform/terraform.tfvars"
    original = tfvars.read_bytes()
    result, events = run(
        "build-and-push.sh", "candidate",
        extra_env={
            "AIOPS_BUILD_SOURCE_MANIFEST": str(manifest),
            "AIOPS_BUILD_MODE": mode,
            "TEST_CAPTURE_BUILD_SOURCE": "1",
        },
    )
    assert result.returncode == 0, result.stderr
    builds = [
        event for event in events
        if event["tool"] == "docker"
        or (event["tool"] == "az" and event["args"][:2] == ["acr", "build"])
    ]
    assert len(builds) == 4
    # Images build in parallel, so event order is not significant.
    captured = [event["source_files"] for event in builds]
    assert {
        "src/app.py": "selected app\n",
        "src/untouched.py": "committed untouched\n",
    } in captured
    assert {"index.js": "selected web\n"} in captured
    assert not any(
        "--cache-from" in event["args"] or "--cache-to" in event["args"]
        for event in builds
    )
    assert sorted(item.name for item in state.iterdir()) == [
        "aiops-api__candidate", "aiops-web__candidate",
        "azure-mcp__candidate", "mcp-server__candidate",
    ]
    assert tfvars.read_bytes() == original
    assert "reviewed source context sha256:" in result.stdout
    assert "terraform.tfvars was not changed" in result.stdout


@pytest.mark.parametrize(
    "override,existing",
    [
        ({}, "aiops-api"),
        ({}, "aiops-web"),
        ({}, "mcp-server"),
        ({}, "azure-mcp"),
        ({"TEST_REGISTRY_LIST_FAILURE": "1"}, None),
        ({"TEST_REGISTRY_INVALID_JSON": "1"}, None),
        ({"TEST_TAG_LIST_FAILURE": "1"}, "aiops-web"),
    ],
)
def test_candidate_build_rejects_existing_tags_or_unverifiable_registry(
    offline_scripts, override, existing
):
    run, state, path = offline_scripts
    manifest = _candidate_manifest(path)
    if existing:
        (state / f"{existing}__candidate").touch()
    result, events = run(
        "build-and-push.sh", "candidate",
        extra_env={"AIOPS_BUILD_SOURCE_MANIFEST": str(manifest), **override},
    )
    assert result.returncode != 0
    assert not any(event["tool"] == "docker" for event in events)
    assert not any(event["args"][:2] == ["acr", "build"] for event in events)


@pytest.mark.parametrize(
    "args,override",
    [
        (("candidate", "--deploy"), {}),
        (("candidate",), {"AIOPS_FORCE_REBUILD": "1"}),
    ],
)
def test_candidate_build_cannot_deploy_or_force_overwrite(offline_scripts, args, override):
    run, _, path = offline_scripts
    result, events = run(
        "build-and-push.sh", *args,
        extra_env={"AIOPS_BUILD_SOURCE_MANIFEST": str(path / "missing.json"), **override},
    )
    assert result.returncode != 0
    assert not any(event["tool"] == "docker" for event in events)


def test_candidate_build_stops_if_context_changes_during_build(offline_scripts):
    run, _, path = offline_scripts
    manifest = _candidate_manifest(path)
    result, events = run(
        "build-and-push.sh", "candidate",
        extra_env={
            "AIOPS_BUILD_SOURCE_MANIFEST": str(manifest),
            "TEST_CAPTURE_BUILD_SOURCE": "1",
            "TEST_MUTATE_BUILD_CONTEXT": "1",
        },
    )
    assert result.returncode != 0
    assert "source context changed" in result.stderr
    assert sum(event["tool"] == "docker" for event in events) == 1
