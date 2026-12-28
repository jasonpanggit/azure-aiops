"""Guards for the fixed local Terraform state path of infra/terraform.

Terraform is replaced by a recording fake, so these tests exercise deploy.sh's own
guards only. They do NOT exercise: Terraform's real state locking (an OS file lock
on one machine) or what a real apply writes to the state file; behavior against
Azure; or restoring a backup by hand. The one test that runs the real `terraform`
binary only covers the backend record that `deploy.sh` relies on, and is skipped
when Terraform is not installed.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.terraform_state_fixtures import make_state_path
from tests.test_api_authorization_deploy import _deploy_workspace, _terraform_log

REPO_ROOT = Path(__file__).resolve().parents[1]
TERRAFORM_DIR = REPO_ROOT / "infra" / "terraform"
BACKEND_TF = TERRAFORM_DIR / "backend.tf"
BACKEND_EXAMPLE = TERRAFORM_DIR / "backend.local.hcl.example"
APPLY = ("apply", "-target=azurerm_container_app.api", "-auto-approve")

_ASSIGNMENT = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$")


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


class _Workspace:
    def __init__(self, tmp_path: Path, *, initialized: bool, state_exists: bool):
        self.tmp_path = tmp_path
        self.script, self.environment = _deploy_workspace(
            tmp_path, mode="compatibility"
        )
        self.terraform_dir = self.script.parents[1] / "terraform"
        self.state = Path(self.environment["AIOPS_TF_STATE_PATH"])
        self.environment["AIOPS_DEFER_CATALOG_PUBLICATION"] = "true"
        self.marker = self.terraform_dir / ".terraform" / "terraform.tfstate"
        if not initialized:
            self.marker.unlink()
        if not state_exists:
            self.state.unlink()

    def run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.script), *arguments],
            cwd=self.script.parents[2],
            env=self.environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def calls(self, prefix: str) -> list[str]:
        return [
            line
            for line in _terraform_log(self.environment).splitlines()
            if line.startswith(prefix)
        ]

    @property
    def backups(self) -> Path:
        return self.state.parent / "backups"


@pytest.fixture
def workspace(tmp_path: Path) -> _Workspace:
    return _Workspace(tmp_path, initialized=True, state_exists=True)


@pytest.fixture
def fresh(tmp_path: Path) -> _Workspace:
    return _Workspace(tmp_path, initialized=False, state_exists=True)


def _point_at(workspace: _Workspace, path: Path) -> None:
    workspace.environment["AIOPS_TF_STATE_PATH"] = str(path)


def test_backend_block_is_partial_local() -> None:
    text = BACKEND_TF.read_text(encoding="utf-8")
    assert 'backend "local" {}' in text
    assert "azurerm" not in re.sub(r"(?m)^\s*#.*$", "", text)
    assert _assignments(BACKEND_TF) == {}


def test_backend_example_has_only_a_placeholder_path() -> None:
    settings = _assignments(BACKEND_EXAMPLE)
    assert set(settings) == {"path"}
    assert "<" in settings["path"]


def test_state_tfvars_and_real_backend_path_are_never_tracked() -> None:
    for ignored in (
        "infra/terraform/backend.local.hcl",
        "infra/terraform/dev.local.hcl",
        "infra/terraform/terraform.tfstate",
        "infra/terraform/terraform.tfstate.backup",
        "infra/terraform/prod.tfvars",
        "infra/terraform/terraform.tfvars.json",
        "anywhere/else/terraform.tfstate",
        "anywhere/else/terraform.tfstate.1234.backup",
    ):
        assert _git_check_ignore(ignored) == 0, ignored
    assert _git_check_ignore("infra/terraform/backend.local.hcl.example") == 1
    tracked = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "*.tfstate*", "*.tfstate"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert tracked.strip() == ""


def test_real_terraform_local_backend_record_matches_what_deploy_checks(
    tmp_path: Path,
) -> None:
    terraform = shutil.which("terraform")
    if terraform is None:
        pytest.skip("terraform is not installed")
    root = tmp_path / "root"
    root.mkdir()
    shutil.copy2(BACKEND_TF, root / "backend.tf")
    state = make_state_path(tmp_path, state_exists=False)
    environment = {"PATH": "/usr/bin:/bin", "TF_DATA_DIR": str(tmp_path / "data")}

    init = subprocess.run(
        [terraform, "init", "-input=false", f"-backend-config=path={state}"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert init.returncode == 0, init.stderr
    backend = json.loads((tmp_path / "data" / "terraform.tfstate").read_text())[
        "backend"
    ]
    assert backend["type"] == "local"
    assert backend["config"]["path"] == str(state)
    assert not backend["config"]["workspace_dir"]
    listing = subprocess.run(
        [terraform, "state", "list"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    # An absent state file is an error, not an empty list; deploy.sh handles it.
    assert listing.returncode != 0


def test_no_configured_state_path_is_refused_before_terraform(
    workspace: _Workspace,
) -> None:
    workspace.environment.pop("AIOPS_TF_STATE_PATH")

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "no Terraform state path configured" in result.stderr
    assert _terraform_log(workspace.environment) == ""


@pytest.mark.parametrize("command", ["plan", "apply", "destroy", "import", "output"])
def test_relative_state_path_is_refused(workspace: _Workspace, command: str) -> None:
    _point_at(workspace, Path("terraform.tfstate"))

    result = workspace.run(command)

    assert result.returncode != 0
    assert "must be absolute" in result.stderr
    assert _terraform_log(workspace.environment) == ""


def test_state_path_inside_the_checkout_is_refused(workspace: _Workspace) -> None:
    inside = make_state_path(workspace.terraform_dir)
    _point_at(workspace, inside)

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "inside the checkout" in result.stderr
    assert _terraform_log(workspace.environment) == ""


def test_symlink_into_the_checkout_is_resolved_and_refused(
    workspace: _Workspace,
) -> None:
    inside = make_state_path(workspace.terraform_dir).parent
    link = workspace.tmp_path / "link"
    link.symlink_to(inside)
    _point_at(workspace, link / "terraform.tfstate")

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "inside the checkout" in result.stderr


def test_state_path_inside_another_git_clone_is_refused(workspace: _Workspace) -> None:
    clone = workspace.tmp_path / "other-clone"
    (clone / ".git").mkdir(parents=True)
    _point_at(workspace, make_state_path(clone))

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "git checkout" in result.stderr
    assert _terraform_log(workspace.environment) == ""


def test_state_path_with_parent_components_is_refused(workspace: _Workspace) -> None:
    _point_at(workspace, workspace.state.parent / ".." / "tf-state" / "terraform.tfstate")

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "'..'" in result.stderr


def test_missing_state_directory_is_refused(workspace: _Workspace) -> None:
    _point_at(workspace, workspace.tmp_path / "missing" / "terraform.tfstate")

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "does not exist" in result.stderr


def test_state_directory_must_be_owner_only(workspace: _Workspace) -> None:
    workspace.state.parent.chmod(0o755)

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "chmod 700" in result.stderr
    assert _terraform_log(workspace.environment) == ""


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604])
def test_state_file_must_be_owner_only(workspace: _Workspace, mode: int) -> None:
    workspace.state.chmod(mode)

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "chmod 600" in result.stderr
    assert _terraform_log(workspace.environment) == ""


def test_state_file_symlink_is_refused(workspace: _Workspace) -> None:
    target = workspace.tmp_path / "elsewhere"
    target.write_text("{}", encoding="utf-8")
    target.chmod(0o600)
    workspace.state.unlink()
    workspace.state.symlink_to(target)

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "not a symlink" in result.stderr


def test_state_path_and_backend_config_together_are_ambiguous(
    workspace: _Workspace,
) -> None:
    config = workspace.tmp_path / "x.local.hcl"
    config.write_text(f'path = "{workspace.state}"\n', encoding="utf-8")
    workspace.environment["AIOPS_TF_BACKEND_CONFIG"] = str(config)

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "only one of" in result.stderr


def test_backend_config_file_supplies_the_state_path(workspace: _Workspace) -> None:
    config = workspace.tmp_path / "x.local.hcl"
    config.write_text(
        f'# shared state\npath = "{workspace.state}" # one fixed path\n',
        encoding="utf-8",
    )
    workspace.environment.pop("AIOPS_TF_STATE_PATH")
    workspace.environment["AIOPS_TF_BACKEND_CONFIG"] = str(config)

    result = workspace.run("plan")

    assert result.returncode == 0, result.stderr


def test_default_backend_local_hcl_in_the_checkout_is_used(
    workspace: _Workspace,
) -> None:
    (workspace.terraform_dir / "backend.local.hcl").write_text(
        f'path = "{workspace.state}"\n', encoding="utf-8"
    )
    workspace.environment.pop("AIOPS_TF_STATE_PATH")

    result = workspace.run("plan")

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "text",
    [
        'path = "/x/terraform.tfstate"\nworkspace_dir = "/x/ws"\n',
        'path = "/x/a"\npath = "/x/b"\n',
        'key = "value"\n',
        "path = /x/terraform.tfstate\n",
        '/* c */ path = "/x/terraform.tfstate"\n',
        "",
    ],
)
def test_backend_config_file_must_hold_only_a_path(
    workspace: _Workspace, text: str
) -> None:
    config = workspace.tmp_path / "bad.local.hcl"
    config.write_text(text, encoding="utf-8")
    workspace.environment.pop("AIOPS_TF_STATE_PATH")
    workspace.environment["AIOPS_TF_BACKEND_CONFIG"] = str(config)

    result = workspace.run("plan")

    assert result.returncode != 0
    assert _terraform_log(workspace.environment) == ""


def test_relative_backend_config_path_is_refused(workspace: _Workspace) -> None:
    workspace.environment.pop("AIOPS_TF_STATE_PATH")
    workspace.environment["AIOPS_TF_BACKEND_CONFIG"] = "backend.local.hcl"

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "absolute" in result.stderr


def test_fresh_checkout_inits_with_the_fixed_state_path(fresh: _Workspace) -> None:
    result = fresh.run("plan")

    assert result.returncode == 0, result.stderr
    assert fresh.calls("init") == [f"init -input=false -backend-config=path={fresh.state}"]


def test_empty_data_dir_is_not_an_initialized_backend(fresh: _Workspace) -> None:
    assert fresh.marker.parent.is_dir()

    result = fresh.run("plan")

    assert result.returncode == 0, result.stderr
    assert len(fresh.calls("init")) == 1


def test_initialized_checkout_does_not_init_again(workspace: _Workspace) -> None:
    result = workspace.run("plan")

    assert result.returncode == 0, result.stderr
    assert not workspace.calls("init")


@pytest.mark.parametrize(
    "record",
    [
        '{"backend":{"type":"azurerm","config":{"key":"x"}}}',
        '{"backend":{"type":"local","config":{"path":"/other/terraform.tfstate"}}}',
        '{"backend":{"type":"local","config":{"path":"terraform.tfstate"}}}',
        '{"backend":{"type":"local","config":{"path":"%s","workspace_dir":"ws"}}}',
        "{}",
        "not json",
    ],
)
def test_initialized_backend_must_be_local_at_the_fixed_path(
    workspace: _Workspace, record: str
) -> None:
    workspace.marker.write_text(record.replace("%s", str(workspace.state)), encoding="utf-8")

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "init -reconfigure" in result.stderr
    assert not workspace.calls("plan")


def test_explicit_init_passes_the_fixed_path_and_rechecks_the_record(
    fresh: _Workspace,
) -> None:
    result = fresh.run("init", "-reconfigure")

    assert result.returncode == 0, result.stderr
    assert fresh.calls("init") == [
        f"init -input=false -backend-config=path={fresh.state} -reconfigure"
    ]


@pytest.mark.parametrize(
    "arguments",
    [("-backend-config=path=/x",), ("-backend-config", "x.hcl")],
)
def test_explicit_init_cannot_override_the_state_path(
    fresh: _Workspace, arguments: tuple[str, ...]
) -> None:
    result = fresh.run("init", *arguments)

    assert result.returncode != 0
    assert "not supported" in result.stderr
    assert not fresh.calls("init")


def test_init_without_a_backend_needs_no_state_path(fresh: _Workspace) -> None:
    fresh.environment.pop("AIOPS_TF_STATE_PATH")

    result = fresh.run("init", "-backend=false")

    assert result.returncode == 0, result.stderr
    assert fresh.calls("init") == ["init -backend=false"]


@pytest.mark.parametrize(
    "arguments",
    [
        ("-backend=false", "-backend=true"),
        ("-backend=false", "-backend=true", "-backend-config=path=/x"),
        ("-backend=false", "-backend-config=path=/x"),
        ("-backend=true", "-backend=false"),
    ],
)
def test_conflicting_init_backend_flags_cannot_bypass_the_guards(
    fresh: _Workspace, arguments: tuple[str, ...]
) -> None:
    fresh.environment.pop("AIOPS_TF_STATE_PATH")

    result = fresh.run("init", *arguments)

    assert result.returncode != 0
    assert not fresh.calls("init")


@pytest.mark.parametrize("command", ["fmt", "validate"])
def test_fmt_and_validate_need_no_state_path(fresh: _Workspace, command: str) -> None:
    fresh.environment.pop("AIOPS_TF_STATE_PATH")
    arguments = ("-check",) if command == "fmt" else ()

    result = fresh.run(command, *arguments)

    assert result.returncode == 0, result.stderr
    if command == "validate":
        assert fresh.calls("init") == ["init -backend=false -input=false"]
    else:
        assert not fresh.calls("init")


@pytest.mark.parametrize("command", ["plan", "destroy", "import", "output", "init"])
@pytest.mark.parametrize("variable", ["TF_CLI_ARGS", "TF_CLI_ARGS_init", "TF_CLI_ARGS_state_list"])
def test_terraform_environment_arguments_are_refused(
    workspace: _Workspace, command: str, variable: str
) -> None:
    workspace.environment[variable] = "-state=elsewhere"

    result = workspace.run(command)

    assert result.returncode != 0
    assert "not supported for this operation" in result.stderr
    assert _terraform_log(workspace.environment) == ""


@pytest.mark.parametrize("command", ["plan", "apply", "destroy", "import", "output"])
@pytest.mark.parametrize(
    "arguments",
    [("-state=x",), ("-state", "x"), ("-state-out=x",), ("-backup", "x")],
)
def test_legacy_local_state_options_are_refused(
    workspace: _Workspace, command: str, arguments: tuple[str, ...]
) -> None:
    result = workspace.run(command, *arguments)

    assert result.returncode != 0
    assert "fixed local state path" in result.stderr
    assert _terraform_log(workspace.environment) == ""


@pytest.mark.parametrize("command", ["apply", "destroy", "import"])
@pytest.mark.parametrize("argument", ["-lock=false", "-lock=0", "--lock=false"])
def test_disabling_the_state_lock_is_refused_for_writers(
    workspace: _Workspace, command: str, argument: str
) -> None:
    result = workspace.run(command, argument)

    assert result.returncode != 0
    assert "state lock must stay enabled" in result.stderr
    assert _terraform_log(workspace.environment) == ""


def test_a_read_only_plan_may_skip_the_lock(workspace: _Workspace) -> None:
    result = workspace.run("plan", "-lock=false")

    assert result.returncode == 0, result.stderr


def test_legacy_state_scan_stops_at_the_saved_plan_boundary(
    workspace: _Workspace,
) -> None:
    (workspace.terraform_dir / "-state=plan").write_text("synthetic plan", encoding="utf-8")

    result = workspace.run("apply", "--", "-state=plan")

    assert "fixed local state path" not in result.stderr


def test_legacy_state_scan_ignores_option_values(workspace: _Workspace) -> None:
    result = workspace.run("plan", "-var", "-state=x")

    assert "fixed local state path" not in result.stderr


@pytest.mark.parametrize("name", ["terraform.tfstate", "terraform.tfstate.backup"])
def test_stale_state_inside_the_checkout_is_refused(
    workspace: _Workspace, name: str
) -> None:
    (workspace.terraform_dir / name).write_text("{}", encoding="utf-8")

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "inside the checkout" in result.stderr
    assert _terraform_log(workspace.environment) == ""


def test_non_default_workspace_is_refused(workspace: _Workspace) -> None:
    workspace.environment["TF_WORKSPACE"] = "staging"

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "workspace 'staging'" in result.stderr


def test_selected_workspace_file_is_refused(workspace: _Workspace) -> None:
    (workspace.marker.parent / "environment").write_text("staging", encoding="utf-8")

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "workspace 'staging'" in result.stderr


@pytest.mark.parametrize("command", ["plan", "destroy"])
def test_empty_state_blocks_operational_commands(
    workspace: _Workspace, command: str
) -> None:
    workspace.environment["FAKE_STATE_ADDRESSES"] = ""

    result = workspace.run(command)

    assert result.returncode != 0
    assert "state at" in result.stderr and "is empty" in result.stderr
    assert not workspace.calls(command)


def test_absent_state_file_blocks_without_asking_terraform(
    tmp_path: Path,
) -> None:
    absent = _Workspace(tmp_path, initialized=True, state_exists=False)

    result = absent.run("plan")

    assert result.returncode != 0
    assert "is empty" in result.stderr
    assert not absent.calls("state")


def test_absent_state_needs_the_explicit_bootstrap_opt_in(tmp_path: Path) -> None:
    absent = _Workspace(tmp_path, initialized=True, state_exists=False)
    absent.environment["AIOPS_TF_BOOTSTRAP_EMPTY_STATE"] = "1"

    result = absent.run("plan")

    assert result.returncode == 0, result.stderr
    assert "AIOPS_TF_BOOTSTRAP_EMPTY_STATE" in result.stderr


def test_empty_state_needs_explicit_bootstrap_opt_in(workspace: _Workspace) -> None:
    workspace.environment["FAKE_STATE_ADDRESSES"] = ""
    workspace.environment["AIOPS_TF_BOOTSTRAP_EMPTY_STATE"] = "1"

    result = workspace.run("plan")

    assert result.returncode == 0, result.stderr
    assert "AIOPS_TF_BOOTSTRAP_EMPTY_STATE" in result.stderr


def test_expected_state_address_must_be_present(workspace: _Workspace) -> None:
    workspace.environment["AIOPS_TF_EXPECTED_STATE_ADDRESS"] = "azurerm_resource_group.other"
    missing = workspace.run("plan")
    workspace.environment["AIOPS_TF_EXPECTED_STATE_ADDRESS"] = "azurerm_resource_group.example"
    present = workspace.run("plan")

    assert missing.returncode != 0
    assert "azurerm_resource_group.other" in missing.stderr
    assert present.returncode == 0, present.stderr


def test_expected_state_address_is_also_required_during_bootstrap(
    workspace: _Workspace,
) -> None:
    workspace.environment["FAKE_STATE_ADDRESSES"] = ""
    workspace.environment["AIOPS_TF_BOOTSTRAP_EMPTY_STATE"] = "1"
    workspace.environment["AIOPS_TF_EXPECTED_STATE_ADDRESS"] = "azurerm_resource_group.example"

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "azurerm_resource_group.example" in result.stderr


def test_state_listing_failure_surfaces_terraform_error(workspace: _Workspace) -> None:
    workspace.environment["FAKE_STATE_LIST_FAIL"] = "1"

    result = workspace.run("plan")

    assert result.returncode != 0
    assert "could not list Terraform state" in result.stderr
    assert "rollout mode" not in result.stderr


def _backup_files(workspace: _Workspace) -> list[Path]:
    return sorted(workspace.backups.glob("terraform.tfstate.*")) if workspace.backups.exists() else []


def test_apply_takes_a_hashed_timestamped_owner_only_backup(
    workspace: _Workspace,
) -> None:
    content = b'{"serial": 7, "resources": []}'
    workspace.state.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    result = workspace.run(*APPLY)

    assert result.returncode == 0, result.stderr
    (backup,) = _backup_files(workspace)
    assert re.fullmatch(
        rf"terraform\.tfstate\.\d{{8}}T\d{{6}}Z\.{digest}", backup.name
    )
    assert backup.read_bytes() == content
    assert backup.stat().st_mode & 0o777 == 0o600
    assert workspace.backups.stat().st_mode & 0o777 == 0o700
    assert str(backup) in result.stdout


@pytest.mark.parametrize("command", ["destroy", "import"])
def test_destroy_and_import_are_backed_up_too(
    workspace: _Workspace, command: str
) -> None:
    arguments = ("azurerm_container_app.api", "id") if command == "import" else ()

    result = workspace.run(command, *arguments)

    assert result.returncode == 0, result.stderr
    assert len(_backup_files(workspace)) == 1


@pytest.mark.parametrize("command", ["plan", "output"])
def test_read_only_commands_take_no_backup(workspace: _Workspace, command: str) -> None:
    result = workspace.run(command)

    assert result.returncode == 0, result.stderr
    assert _backup_files(workspace) == []


def test_backups_are_pruned_to_the_newest_n(workspace: _Workspace) -> None:
    workspace.backups.mkdir(mode=0o700)
    for index in range(5):
        old = workspace.backups / f"terraform.tfstate.2020010{index}T000000Z.{str(index) * 64}"
        old.write_text("old", encoding="utf-8")
    unrelated = workspace.backups / "notes.txt"
    unrelated.write_text("keep me", encoding="utf-8")
    workspace.environment["AIOPS_TF_BACKUP_KEEP"] = "3"

    result = workspace.run(*APPLY)

    assert result.returncode == 0, result.stderr
    names = [path.name for path in _backup_files(workspace)]
    assert len(names) == 3
    assert names[0].startswith("terraform.tfstate.20200103T000000Z")
    assert not any("20200100T" in name or "20200102T" in name for name in names)
    assert unrelated.read_text() == "keep me"


@pytest.mark.parametrize("keep", ["0", "-1", "many"])
def test_invalid_backup_retention_stops_before_apply(
    workspace: _Workspace, keep: str
) -> None:
    workspace.environment["AIOPS_TF_BACKUP_KEEP"] = keep

    result = workspace.run(*APPLY)

    assert result.returncode != 0
    assert "AIOPS_TF_BACKUP_KEEP" in result.stderr
    assert not workspace.calls("apply")


def test_a_concurrent_deploy_writer_is_refused_before_backup(
    workspace: _Workspace,
) -> None:
    lock_path = workspace.state.parent / ".deploy.lock"
    with lock_path.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

        result = workspace.run(*APPLY)

    assert result.returncode != 0
    assert "holds" in result.stderr
    assert not workspace.calls("apply")
    assert _backup_files(workspace) == []


def test_the_new_backup_survives_pruning_with_retention_one(
    workspace: _Workspace,
) -> None:
    workspace.backups.mkdir(mode=0o700)
    future = workspace.backups / f"terraform.tfstate.20990101T000000Z.{'f' * 64}"
    future.write_text("odd clock", encoding="utf-8")
    workspace.environment["AIOPS_TF_BACKUP_KEEP"] = "1"

    result = workspace.run(*APPLY)

    assert result.returncode == 0, result.stderr
    (remaining,) = _backup_files(workspace)
    assert remaining != future
    assert remaining.read_bytes() == workspace.state.read_bytes()


def test_unsafe_backup_directory_stops_before_apply(workspace: _Workspace) -> None:
    workspace.backups.mkdir(mode=0o755)
    workspace.backups.chmod(0o755)

    result = workspace.run(*APPLY)

    assert result.returncode != 0
    assert "owner-only" in result.stderr
    assert not workspace.calls("apply")


def test_apply_without_a_state_file_has_nothing_to_back_up(tmp_path: Path) -> None:
    absent = _Workspace(tmp_path, initialized=True, state_exists=False)
    absent.environment["AIOPS_TF_BOOTSTRAP_EMPTY_STATE"] = "1"

    result = absent.run(*APPLY)

    assert result.returncode == 0, result.stderr
    assert "nothing to back up" in result.stdout
    assert _backup_files(absent) == []


def test_terraform_runs_with_an_owner_only_umask(workspace: _Workspace) -> None:
    fake = workspace.script.parents[2] / "fake-bin" / "terraform"
    fake.write_text('#!/bin/sh\numask > "$UMASK_FILE"\n', encoding="utf-8")
    umask_file = workspace.tmp_path / "umask"
    workspace.environment["UMASK_FILE"] = str(umask_file)

    result = workspace.run("output")

    assert result.returncode == 0, result.stderr
    assert umask_file.read_text().strip().lstrip("0") == "77"
