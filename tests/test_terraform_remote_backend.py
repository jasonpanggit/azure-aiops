"""Guards for the partially configured azurerm remote backend of infra/terraform.

Terraform is replaced by a recording fake, so these tests exercise deploy.sh's own
guards only. They do NOT exercise the real azurerm backend: Entra authentication,
blob leases, `init -migrate-state` (including what Terraform does to local state
files) and the contents of `.terraform/terraform.tfstate` written by a real init.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.test_api_authorization_deploy import _deploy_workspace, _terraform_log

REPO_ROOT = Path(__file__).resolve().parents[1]
TERRAFORM_DIR = REPO_ROOT / "infra" / "terraform"
BACKEND_TF = TERRAFORM_DIR / "backend.tf"
BACKEND_EXAMPLE = TERRAFORM_DIR / "backend.hcl.example"

_ASSIGNMENT = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$")
_CREDENTIAL_KEYS = {
    "access_key",
    "sas_token",
    "client_secret",
    "client_certificate_password",
    "oidc_token",
    "snapshot",
}


def _assignments(path: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _ASSIGNMENT.match(line)
        if match:
            found[match.group(1)] = match.group(2)
    return found


def _git_check_ignore(path: str) -> int:
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "--no-index", "-q", path],
        check=False,
    ).returncode


def _workspace(
    tmp_path: Path, *, initialized: bool = True
) -> tuple[Path, dict[str, str]]:
    script, environment = _deploy_workspace(tmp_path, mode="compatibility")
    environment.pop("AIOPS_TF_BACKEND_CONFIG", None)
    environment.pop("ARM_ACCESS_KEY", None)
    environment.pop("ARM_SAS_TOKEN", None)
    if not initialized:
        _marker(script).unlink()
    return script, environment


def _marker(script: Path) -> Path:
    return script.parents[1] / "terraform" / ".terraform" / "terraform.tfstate"


def _backend_file(tmp_path: Path, text: str = 'key = "example"\n') -> Path:
    path = tmp_path / "backend.hcl"
    path.write_text(text, encoding="utf-8")
    return path


def _run(
    script: Path, environment: dict[str, str], *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(script), *arguments],
        cwd=script.parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def _calls(environment: dict[str, str], prefix: str) -> list[str]:
    return [
        line
        for line in _terraform_log(environment).splitlines()
        if line.startswith(prefix)
    ]


def test_backend_block_is_azurerm_entra_auth_and_partial() -> None:
    text = BACKEND_TF.read_text(encoding="utf-8")
    assert 'backend "azurerm"' in text
    assert _assignments(BACKEND_TF) == {"use_azuread_auth": "true"}


def test_backend_example_has_only_placeholders_and_no_credentials() -> None:
    settings = _assignments(BACKEND_EXAMPLE)
    assert {"storage_account_name", "container_name", "key"} <= set(settings)
    assert not _CREDENTIAL_KEYS & set(settings)
    for name, value in settings.items():
        assert re.fullmatch(r'"[^"]*<[a-z-]+>[^"]*"', value), (
            f"{name} must be a placeholder, not a real value"
        )


def test_real_backend_config_is_ignored_and_example_is_not() -> None:
    assert _git_check_ignore("infra/terraform/backend.hcl") == 0
    assert _git_check_ignore("infra/terraform/dev.backend.hcl") == 0
    assert _git_check_ignore("infra/terraform/backend.hcl.example") == 1


def test_fresh_checkout_requires_backend_config_before_any_init(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path, initialized=False)

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "backend configuration" in result.stderr
    assert not _calls(environment, "init")


def test_fresh_checkout_passes_backend_config_file_to_init(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path, initialized=False)
    backend = _backend_file(tmp_path)
    environment["AIOPS_TF_BACKEND_CONFIG"] = str(backend)

    result = _run(script, environment, "plan")

    assert result.returncode == 0, result.stderr
    assert _calls(environment, "init") == [
        f"init -input=false -backend-config={backend}"
    ]


def test_empty_data_dir_is_not_an_initialized_backend(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path, initialized=False)
    assert _marker(script).parent.is_dir()

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "backend configuration" in result.stderr


def test_initialized_checkout_does_not_init_again(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)

    result = _run(script, environment, "plan")

    assert result.returncode == 0, result.stderr
    assert not _calls(environment, "init")


@pytest.mark.parametrize("command", ["plan", "output", "init"])
@pytest.mark.parametrize("variable", ["ARM_ACCESS_KEY", "ARM_SAS_TOKEN"])
def test_shared_key_credentials_are_refused_for_every_command(
    tmp_path: Path, command: str, variable: str
) -> None:
    script, environment = _workspace(tmp_path)
    environment[variable] = "not-a-real-credential"

    result = _run(script, environment, command)

    assert result.returncode != 0
    assert "Entra ID only" in result.stderr
    assert not _calls(environment, "init")
    assert not _calls(environment, "plan")


def test_initialized_backend_holding_credentials_is_refused(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    _marker(script).write_text(
        '{"backend":{"config":{"access_key":"not-a-real-credential"}}}',
        encoding="utf-8",
    )

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "Entra ID only" in result.stderr


def test_initialized_backend_with_key_lookup_mode_is_refused(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    _marker(script).write_text(
        '{"backend":{"config":{"access_key":null,"use_azuread_auth":false}}}',
        encoding="utf-8",
    )

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "Entra ID only" in result.stderr


def test_unreadable_initialized_backend_record_is_refused(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    _marker(script).write_text("not json", encoding="utf-8")

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "Entra ID only" in result.stderr


def test_commented_out_credentials_in_backend_config_are_allowed(
    tmp_path: Path,
) -> None:
    script, environment = _workspace(tmp_path, initialized=False)
    environment["AIOPS_TF_BACKEND_CONFIG"] = str(
        _backend_file(
            tmp_path, '# access_key = "x"\n/* sas_token = "x" */\nkey = "example"\n'
        )
    )

    result = _run(script, environment, "plan")

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("command", ["plan", "destroy", "import", "output", "init"])
@pytest.mark.parametrize(
    "variable", ["TF_CLI_ARGS", "TF_CLI_ARGS_init", "TF_CLI_ARGS_state_list"]
)
def test_terraform_environment_arguments_are_refused_for_every_command(
    tmp_path: Path, command: str, variable: str
) -> None:
    script, environment = _workspace(tmp_path)
    environment[variable] = "-backend-config=access_key=not-a-real-credential"

    result = _run(script, environment, command)

    assert result.returncode != 0
    assert "not supported for this operation" in result.stderr
    assert _terraform_log(environment) == ""


def test_initialized_backend_with_null_credentials_is_allowed(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    _marker(script).write_text(
        '{"backend":{"config":{"access_key":null,"sas_token":null}}}',
        encoding="utf-8",
    )

    result = _run(script, environment, "plan")

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "text",
    [
        'access_key = "x"\n',
        '  sas_token="x"\n',
        "use_azuread_auth = false\n",
        'key = "a"\n/* note */ access_key = "x"\n',
        'use_azuread_auth = "false" # not Entra\n',
    ],
)
def test_backend_config_file_with_shared_key_settings_is_refused(
    tmp_path: Path, text: str
) -> None:
    script, environment = _workspace(tmp_path, initialized=False)
    environment["AIOPS_TF_BACKEND_CONFIG"] = str(_backend_file(tmp_path, text))

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "Entra ID only" in result.stderr
    assert not _calls(environment, "init")


@pytest.mark.parametrize(
    "arguments",
    [
        ("-backend-config=access_key=x",),
        ("-backend-config", "sas_token=x"),
        ("-backend-config=use_azuread_auth=false",),
    ],
)
def test_explicit_init_inline_credential_overrides_are_refused(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    script, environment = _workspace(tmp_path, initialized=False)

    result = _run(script, environment, "init", *arguments)

    assert result.returncode != 0
    assert "Entra ID only" in result.stderr
    assert not _calls(environment, "init")


def test_explicit_init_validates_backend_config_files(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path, initialized=False)
    bad = _backend_file(tmp_path, 'access_key = "x"\n')

    result = _run(script, environment, "init", f"-backend-config={bad}")

    assert result.returncode != 0
    assert "Entra ID only" in result.stderr
    assert not _calls(environment, "init")


def test_committed_example_passes_the_entra_only_validation(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path, initialized=False)

    result = _run(script, environment, "init", f"-backend-config={BACKEND_EXAMPLE}")

    assert result.returncode == 0, result.stderr


def test_explicit_init_arguments_are_not_preceded_by_automatic_init(
    tmp_path: Path,
) -> None:
    script, environment = _workspace(tmp_path, initialized=False)

    result = _run(script, environment, "init", "-backend=false")

    assert result.returncode == 0, result.stderr
    assert _calls(environment, "init") == ["init -backend=false"]


@pytest.mark.parametrize("command", ["plan", "apply", "destroy", "import", "output"])
@pytest.mark.parametrize(
    "arguments",
    [("-state=x",), ("-state", "x"), ("-state-out=x",), ("-backup", "x")],
)
def test_legacy_local_state_options_are_refused(
    tmp_path: Path, command: str, arguments: tuple[str, ...]
) -> None:
    script, environment = _workspace(tmp_path)

    result = _run(script, environment, command, *arguments)

    assert result.returncode != 0
    assert "remote Terraform backend" in result.stderr
    assert _terraform_log(environment) == ""


@pytest.mark.parametrize("command", ["plan", "destroy"])
def test_empty_state_blocks_operational_commands(tmp_path: Path, command: str) -> None:
    script, environment = _workspace(tmp_path)
    environment["FAKE_STATE_ADDRESSES"] = ""

    result = _run(script, environment, command)

    assert result.returncode != 0
    assert "state is empty" in result.stderr
    assert not _calls(environment, command)


def test_empty_state_needs_explicit_bootstrap_opt_in(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    environment["FAKE_STATE_ADDRESSES"] = ""
    environment["AIOPS_TF_BOOTSTRAP_EMPTY_STATE"] = "1"

    result = _run(script, environment, "plan")

    assert result.returncode == 0, result.stderr
    assert "AIOPS_TF_BOOTSTRAP_EMPTY_STATE" in result.stderr


def test_expected_state_address_must_be_present(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    environment["AIOPS_TF_EXPECTED_STATE_ADDRESS"] = "azurerm_resource_group.other"

    missing = _run(script, environment, "plan")
    environment["AIOPS_TF_EXPECTED_STATE_ADDRESS"] = "azurerm_resource_group.example"
    present = _run(script, environment, "plan")

    assert missing.returncode != 0
    assert "azurerm_resource_group.other" in missing.stderr
    assert present.returncode == 0, present.stderr


def test_expected_state_address_is_also_required_during_bootstrap(
    tmp_path: Path,
) -> None:
    script, environment = _workspace(tmp_path)
    environment["FAKE_STATE_ADDRESSES"] = ""
    environment["AIOPS_TF_BOOTSTRAP_EMPTY_STATE"] = "1"
    environment["AIOPS_TF_EXPECTED_STATE_ADDRESS"] = "azurerm_resource_group.example"

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "azurerm_resource_group.example" in result.stderr


def test_state_listing_failure_surfaces_terraform_error(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    environment["FAKE_STATE_LIST_FAIL"] = "1"

    result = _run(script, environment, "plan")

    assert result.returncode != 0
    assert "Backend initialization required" in result.stderr
    assert "rollout mode" not in result.stderr


def test_fmt_needs_no_backend_setup_on_a_fresh_checkout(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path, initialized=False)

    result = _run(script, environment, "fmt", "-check")

    assert result.returncode == 0, result.stderr
    assert not _calls(environment, "init")


def test_validate_on_a_fresh_checkout_initializes_without_a_backend(
    tmp_path: Path,
) -> None:
    script, environment = _workspace(tmp_path, initialized=False)

    result = _run(script, environment, "validate")

    assert result.returncode == 0, result.stderr
    assert _calls(environment, "init") == ["init -backend=false -input=false"]


def test_legacy_state_scan_stops_at_the_saved_plan_boundary(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)
    plan = script.parents[1] / "terraform" / "-state=plan"
    plan.write_text("synthetic plan", encoding="utf-8")

    result = _run(script, environment, "apply", "--", "-state=plan")

    assert "remote Terraform backend" not in result.stderr


def test_legacy_state_scan_ignores_option_values(tmp_path: Path) -> None:
    script, environment = _workspace(tmp_path)

    result = _run(script, environment, "plan", "-var", "-state=x")

    assert "remote Terraform backend" not in result.stderr
