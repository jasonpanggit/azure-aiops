"""Inert command-double coverage for operator-window staging."""

from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.terraform_state_fixtures import initialized_local_state
from tests.test_isolated_api_staging_guard import (
    IMAGE,
    RESOURCE_ID,
    SERVING,
    SUFFIX,
    _environment,
    _observations,
    _plan,
    _state_with_suffix,
)

SCRIPTS = Path(__file__).resolve().parents[1] / "infra" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import isolated_api_staging as staging
import staging_journal

_require_qualified_platform = staging._require_qualified_platform


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _commission_test_journal(home: Path) -> Path:
    lock = home / f"{staging_journal.NAME}.lock"
    lock.touch(mode=0o600)
    directory = home / staging_journal.NAME
    directory.mkdir(mode=0o700)
    record = directory / "journal.json"
    record.write_text('{"version":1,"pending":null}\n')
    record.chmod(0o600)
    return directory


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    # Exercise the dormant draft only with inert command doubles.
    monkeypatch.setattr(staging, "_require_qualified_platform", lambda: None)
    directory = _commission_test_journal(tmp_path)
    journal = staging_journal.Journal(directory)
    journal.state.write_text("synthetic input state")
    journal.state.chmod(0o600)
    monkeypatch.setattr(staging_journal, "account_home", tmp_path.resolve)
    now = datetime.now(UTC)
    window = {
        "action": "isolated-api-staging",
        "operator": "example-operator",
        "authorization_reference": "example-approval",
        "starts_at": (now - timedelta(minutes=1)).isoformat(),
        "ends_at": (now + timedelta(minutes=10)).isoformat(),
        "resource_id": RESOURCE_ID,
        "serving_revision": SERVING,
        "candidate_image": IMAGE,
        "candidate_suffix": SUFFIX,
    }
    window_file = tmp_path / "window.json"
    window_file.write_text(json.dumps(window), encoding="utf-8")
    window_file.chmod(0o600)
    app, revisions = _observations()
    serving_template = {
        "revisionSuffix": "serving",
        "containers": [{"name": "api", "image": "registry.example/old:tag", "env": _environment()}],
    }
    app["properties"]["template"] = deepcopy(serving_template)
    revisions[0]["properties"]["template"] = deepcopy(serving_template)
    candidate_template = deepcopy(serving_template)
    candidate_template["revisionSuffix"] = SUFFIX
    candidate_template["containers"][0]["image"] = IMAGE
    revisions[1]["properties"]["template"] = candidate_template
    (tmp_path / "app.json").write_text(json.dumps(app), encoding="utf-8")
    (tmp_path / "before.json").write_text(json.dumps({"value": revisions[:1]}), encoding="utf-8")
    (tmp_path / "after.json").write_text(json.dumps({"value": revisions}), encoding="utf-8")
    (tmp_path / "plan.json").write_text(json.dumps(_plan()), encoding="utf-8")
    (tmp_path / "state.json").write_text(
        json.dumps(_state_with_suffix("serving")), encoding="utf-8"
    )
    (tmp_path / "plan-bytes").write_bytes(b"saved-plan")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    executable = f"""#!{sys.executable} -I
import json, os, sys
from pathlib import Path
root = Path(os.environ["FAKE_ROOT"])
tool = Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / "log").open("a") as out:
    out.write(json.dumps([tool, *args]) + "\\n")
if tool == "terraform":
    if args[0] == "plan":
        path = next(x[5:] for x in args if x.startswith("-out="))
        Path(path).write_bytes((root / "plan-bytes").read_bytes())
    elif args[:2] == ["show", "-json"]:
        is_plan = Path(args[2]).name == "stage.tfplan"
        print((root / ("plan.json" if is_plan else "state.json")).read_text())
        if is_plan and (root / "mutate-plan").exists():
            Path(args[2]).write_bytes(b"altered-plan")
    elif args[0] == "apply":
        journal = json.loads((root / ".aiops-api-staging" / "journal.json").read_text())
        assert journal["pending"]["resource_id"] == {RESOURCE_ID!r}
        if Path(args[-1]).read_bytes() != (root / "plan-bytes").read_bytes():
            sys.exit(9)
        (root / "applied").touch()
        if (root / "apply-fail").exists():
            sys.exit(7)
    else:
        sys.exit(8)
elif tool == "az":
    url = args[args.index("--url") + 1]
    if "/revisions?" in url:
        name = "after.json" if (root / "applied").exists() else "before.json"
    else:
        name = "app.json"
    print((root / name).read_text())
else:
    sys.exit(8)
"""
    for name in ("terraform", "az"):
        path = fake_bin / name
        path.write_text(executable, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_ROOT", str(tmp_path))
    monkeypatch.setenv("ARM_SUBSCRIPTION_ID", "example")
    for name in tuple(os.environ):
        if name.startswith("TF_CLI_ARGS"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(sys, "stdin", _Terminal(staging.CONFIRMATION + "\n"))
    real_run = subprocess.run

    def guarded_run(args, **kwargs):
        assert args[0] in ("terraform", "az")
        return real_run([str(fake_bin / args[0]), *args[1:]], **kwargs)

    monkeypatch.setattr(staging.subprocess, "run", guarded_run)
    return {"root": tmp_path, "window": window_file, "app": app, "revisions": revisions, "journal": journal}


def test_staging_hold_prevents_command_execution(staged: dict, monkeypatch) -> None:
    monkeypatch.setattr(staging, "_require_qualified_platform", _require_qualified_platform)
    with pytest.raises(staging.StageError, match="on HOLD"):
        staging.stage(str(staged["window"]), [])
    assert not _log(staged["root"])


def _log(root: Path) -> list[list[str]]:
    file = root / "log"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


def test_staging_applies_only_the_inspected_saved_plan(staged: dict) -> None:
    staging.stage(str(staged["window"]), ["-var-file=example.tfvars"])
    calls = _log(staged["root"])
    plan = next(call for call in calls if call[:2] == ["terraform", "plan"])
    show = next(call for call in calls if call[:3] == ["terraform", "show", "-json"] and call[-1].endswith(".tfplan"))
    apply = next(call for call in calls if call[:2] == ["terraform", "apply"])
    assert next(item[5:] for item in plan if item.startswith("-out=")) == show[-1] == apply[-1]
    assert "-lock=true" in plan and "-lock=true" in apply
    assert "-var=api_isolated_staging=true" in plan
    assert plan.index("-var=api_isolated_staging=true") > plan.index("-var-file=example.tfvars")
    state = f"-state={staged['journal'].state}"
    assert state in plan and state in apply
    assert staged["journal"].read()["serving_revision"] == SERVING
    assert sum(call[0] == "az" for call in calls) == 6


@pytest.mark.parametrize("mutate", [False, True])
def test_staging_journals_real_local_plan_archive_without_azure(
    staged: dict, tmp_path: Path, mutate: bool
) -> None:
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required for the local saved-plan archive test")
    module = tmp_path / "local-only-module"
    module.mkdir()
    (module / "main.tf").write_text(
        'resource "terraform_data" "offline" { input = "synthetic" }\n',
        encoding="utf-8",
    )
    (module / "cli.tfrc").write_text(
        'provider_installation { filesystem_mirror { path = "/nonexistent" } }\n',
        encoding="utf-8",
    )
    archive = module / "offline.tfplan"
    env = {
        "HOME": str(module),
        "TMPDIR": str(module),
        "PATH": "/usr/bin:/bin",
        "TF_CLI_CONFIG_FILE": str(module / "cli.tfrc"),
        "TF_IN_AUTOMATION": "1",
        "CHECKPOINT_DISABLE": "1",
    }

    def tf(*args: str) -> str:
        process = subprocess.Popen(
            [terraform, f"-chdir={module}", *args],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            stdout, stderr = process.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        assert process.returncode == 0, stderr
        return stdout

    tf("init", "-backend=false", "-get=false", "-input=false", "-no-color")
    tf("plan", "-input=false", "-refresh=false", "-no-color", f"-out={archive}")
    native_plan = json.loads(tf("show", "-json", str(archive)))
    assert [row["address"] for row in native_plan["resource_changes"]] == ["terraform_data.offline"]
    plan_bytes = archive.read_bytes()
    assert plan_bytes.startswith(b"PK\x03\x04")
    root = staged["root"]
    (root / "plan-bytes").write_bytes(plan_bytes)
    if mutate:
        (root / "mutate-plan").touch()
        with pytest.raises(staging.StageError, match="saved plan changed"):
            staging.stage(str(staged["window"]), [])
        assert staged["journal"].read() is None
        assert not (root / "applied").exists()
    else:
        staging.stage(str(staged["window"]), [])
        assert staged["journal"].read()["saved_plan_sha256"] == hashlib.sha256(plan_bytes).hexdigest()
        assert (root / "applied").exists()


@pytest.mark.parametrize("failure", ["changed-plan", "wrong-image", "pin-drift", "unsupported-option"])
def test_staging_refuses_before_apply_on_drift(staged: dict, failure: str) -> None:
    root = staged["root"]
    args = ["-var-file=example.tfvars"]
    if failure == "changed-plan":
        (root / "mutate-plan").touch()
    elif failure == "wrong-image":
        plan = _plan()
        plan["resource_changes"][0]["change"]["after"]["template"][0]["container"][0]["image"] = "wrong"
        (root / "plan.json").write_text(json.dumps(plan))
    elif failure == "pin-drift":
        app = staged["app"]
        app["properties"]["configuration"]["ingress"]["traffic"][0]["weight"] = 99
        (root / "app.json").write_text(json.dumps(app))
    else:
        args = ["-lock=false"]
    with pytest.raises((staging.StageError, staging.StagingGuardError)):
        staging.stage(str(staged["window"]), args)
    assert not (root / "applied").exists()
    assert staged["journal"].read() is None


def test_apply_failure_checks_pin_without_attempting_rollback(staged: dict, capsys) -> None:
    root = staged["root"]
    (root / "apply-fail").touch()
    with pytest.raises(staging.StageError):
        staging.stage(str(staged["window"]), [])
    assert "No automatic rollback attempted" in capsys.readouterr().err
    calls = _log(root)
    assert sum(call[:2] == ["terraform", "apply"] for call in calls) == 1
    assert sum(call[0] == "az" for call in calls) == 6
    assert staged["journal"].read()["candidate_suffix"] == SUFFIX


@pytest.mark.parametrize("error", ["timeout", "interrupt"])
def test_interrupted_apply_reports_indeterminate_state_without_retry(
    staged: dict, monkeypatch: pytest.MonkeyPatch, capsys, error: str
) -> None:
    guarded_run = staging.subprocess.run
    attempts = []

    def interrupt_apply(args, **kwargs):
        if args[:2] == ["terraform", "apply"]:
            assert staged["journal"].read()["candidate_image"] == IMAGE
            attempts.append(args)
            if error == "timeout":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            raise KeyboardInterrupt
        return guarded_run(args, **kwargs)

    monkeypatch.setattr(staging.subprocess, "run", interrupt_apply)
    with pytest.raises(staging.StageError if error == "timeout" else KeyboardInterrupt):
        staging.stage(str(staged["window"]), [])
    output = capsys.readouterr().err
    assert "state/lock may be incomplete" in output
    assert "No automatic rollback attempted" in output
    assert len(attempts) == 1
    first_record = staged["journal"].read()
    assert first_record["resource_id"] == RESOURCE_ID
    with pytest.raises(staging_journal.JournalError, match="pending"):
        staging.stage(str(staged["window"]), [])
    assert staged["journal"].read() == first_record


def test_journal_persist_failure_prevents_apply(staged: dict, monkeypatch) -> None:
    def fail_sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("synthetic directory fsync failure")
        original_sync(fd)

    original_sync = os.fsync
    monkeypatch.setattr(staging_journal.os, "fsync", fail_sync)
    with pytest.raises(OSError, match="synthetic directory fsync failure"):
        staging.stage(str(staged["window"]), [])
    assert not (staged["root"] / "applied").exists()
    assert staged["journal"].read()["resource_id"] == RESOURCE_ID


def test_operator_status_does_not_clear_an_unresolved_operation(staged: dict, capsys) -> None:
    with staging_journal.locked_journal() as journal:
        journal.mark_pending({"resource_id": RESOURCE_ID})
    assert staging_journal.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out) == {"pending": {"resource_id": RESOURCE_ID}}
    assert staging_journal.main(["clear"]) == 1
    assert staged["journal"].read() == {"resource_id": RESOURCE_ID}
    assert not _log(staged["root"])


def test_unusual_home_does_not_hold_uncommissioned_deployments(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "absent"
    monkeypatch.setattr(staging_journal, "account_home", lambda: home)
    assert staging_journal.lock_path() is None
    home.symlink_to(tmp_path, target_is_directory=True)
    assert staging_journal.lock_path() is None
    _commission_test_journal(tmp_path)
    with pytest.raises(staging_journal.JournalError, match="not canonical"):
        staging_journal.lock_path()


def test_post_apply_pin_mismatch_reports_unverified_without_rollback(staged: dict, capsys) -> None:
    root = staged["root"]
    revisions = staged["revisions"]
    revisions[0]["properties"]["trafficWeight"] = 0
    (root / "after.json").write_text(json.dumps({"value": revisions}))
    with pytest.raises(staging.StagingGuardError):
        staging.stage(str(staged["window"]), [])
    assert "Serving pin and staging state are unverified" in capsys.readouterr().err
    calls = _log(root)
    assert sum(call[:2] == ["terraform", "apply"] for call in calls) == 1
    assert staged["journal"].read()["candidate_suffix"] == SUFFIX


@pytest.mark.parametrize("next_link", [0, "https://example.com/escape", "?relative"])
def test_incomplete_or_untrusted_pagination_refuses_before_apply(staged: dict, next_link) -> None:
    root = staged["root"]
    (root / "before.json").write_text(json.dumps({
        "value": staged["revisions"][:1], "nextLink": next_link,
    }))
    with pytest.raises(staging.StageError):
        staging.stage(str(staged["window"]), [])
    assert not (root / "applied").exists()


def test_window_target_must_match_deployment_subscription(staged: dict, monkeypatch) -> None:
    monkeypatch.setenv("ARM_SUBSCRIPTION_ID", "different")
    with pytest.raises(staging.StageError, match="subscription"):
        staging.stage(str(staged["window"]), [])
    assert not _log(staged["root"])


def test_existing_staged_state_refuses_another_stage(staged: dict) -> None:
    (staged["root"] / "state.json").write_text(json.dumps(_state_with_suffix(SUFFIX)))
    with pytest.raises(staging.StagingGuardError):
        staging.stage(str(staged["window"]), [])
    assert not any(call[:2] == ["terraform", "plan"] for call in _log(staged["root"]))


def test_window_must_be_private_and_interactively_confirmed(staged: dict, monkeypatch) -> None:
    staged["window"].chmod(0o644)
    with pytest.raises(staging.StageError, match="private"):
        staging.stage(str(staged["window"]), [])
    staged["window"].chmod(0o600)
    monkeypatch.setattr(sys, "stdin", io.StringIO(staging.CONFIRMATION + "\n"))
    with pytest.raises(staging.StageError, match="interactive"):
        staging.stage(str(staged["window"]), [])
    assert not _log(staged["root"])


@pytest.mark.parametrize(("authorization_release", "message"), [
    ("0", "isolated staging is on HOLD"),
    ("1", "cannot be combined with an authorization release"),
])
def test_wrapper_dispatches_after_protected_setup_without_staging(
    tmp_path: Path, authorization_release: str, message: str
) -> None:
    repo = tmp_path / "repo"
    scripts = repo / "infra" / "scripts"
    scripts.mkdir(parents=True)
    (repo / "infra" / "terraform").mkdir()
    for name in ("deploy.sh", "isolated_api_staging.py", "isolated_api_staging_guard.py"):
        shutil.copy(SCRIPTS / name, scripts / name)
    (scripts / "staging_journal.py").write_text(
        "class Journal: pass\n"
        "class JournalError(Exception): pass\n"
        "def locked_journal():\n"
        "    raise AssertionError('unexpected journal access')\n"
        "if __name__ == '__main__':\n"
        "    raise AssertionError('unexpected journal access')\n",
        encoding="utf-8",
    )
    env_file = tmp_path / "setup.env"
    env_file.write_text(
        "\n".join(f"{name}=example" for name in (
            "AZURE_SUBSCRIPTION_ID", "AZURE_TENANT_ID", "AZURE_CLIENT_ID",
            "AZURE_CLIENT_SECRET", "NEXT_PUBLIC_ENTRA_CLIENT_ID", "NEXT_PUBLIC_ENTRA_TENANT_ID",
            "AIOPS_ENTRA_API_AUDIENCE", "AIOPS_ENTRA_GRANTS_JSON",
        )),
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name in ("terraform", "az"):
        command = fake_bin / name
        command.write_text('#!/bin/sh\ntouch "$UNEXPECTED_CALL"\nexit 99\n', encoding="utf-8")
        command.chmod(0o700)
    python = fake_bin / "python3"
    python.write_text(
        f"""#!{sys.executable} -I
import json
import os
import stat
import sys
from pathlib import Path
args = sys.argv[1:]
if any(arg.endswith("/isolated_api_staging.py") for arg in args):
    setup = Path(args[-1].removeprefix("-var-file="))
    assert stat.S_IMODE(setup.stat().st_mode) == 0o600
    assert json.loads(setup.read_text())["subscription_id"] == "example"
    Path(os.environ["DISPATCHED"]).touch()
os.execv(sys.executable, [sys.executable, *args])
""",
        encoding="utf-8",
    )
    python.chmod(0o700)
    invoked = tmp_path / "unexpected"
    dispatched = tmp_path / "dispatched"
    result = subprocess.run(
        ["/bin/bash", str(scripts / "deploy.sh"), "isolated-api-staging"],
        env={
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "AIOPS_ENV_FILE": str(env_file),
            "AIOPS_API_AUTHORIZATION_RELEASE": authorization_release,
            "DISPATCHED": str(dispatched),
            "UNEXPECTED_CALL": str(invoked),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert message in result.stderr
    assert dispatched.exists()
    assert not invoked.exists()
    assert not list(tmp_path.glob("aiops-setup-vars.*"))


@pytest.mark.parametrize(("status", "command", "override"), [
    ("uncommissioned", "plan", None),
    ("uncommissioned", "apply", None),
    ("uncommissioned", "destroy", None),
    ("uncommissioned", "import", None),
    ("idle", "apply", None),
    ("pending", "apply", "saved.tfplan"),
    ("pending", "apply", "-state=alternate.tfstate"),
    ("pending", None, None),
    ("pending", "plan", None),
    ("pending", "destroy", None),
    ("pending", "import", None),
    ("pending", "init", "-reconfigure"),
    ("pending", "output", None),
    ("busy", "apply", None),
    ("missing", "apply", None),
    ("missing-record", "apply", None),
    ("invalid", "apply", None),
    ("unsafe-mode", "apply", None),
    ("unsafe-link", "apply", None),
])
def test_wrapper_honors_staging_journal(
    tmp_path: Path, status: str, command: str | None, override: str | None
) -> None:
    repo = tmp_path / "repo"
    scripts = repo / "infra" / "scripts"
    scripts.mkdir(parents=True)
    (repo / "infra" / "terraform" / ".terraform").mkdir(parents=True)
    state_environment = initialized_local_state(tmp_path, repo / "infra" / "terraform")
    for name in ("deploy.sh", "staging_journal.py"):
        shutil.copy(SCRIPTS / name, scripts / name)
    account_home = tmp_path / "account"
    account_home.mkdir()
    if status != "uncommissioned":
        directory = _commission_test_journal(account_home)
        record = directory / "journal.json"
        if status == "pending":
            staging_journal.Journal(directory).mark_pending({"resource_id": RESOURCE_ID})
        elif status in ("missing", "missing-record", "unsafe-link"):
            record.unlink()
            if status == "missing":
                directory.rmdir()
            elif status == "unsafe-link":
                record.symlink_to(account_home / f"{staging_journal.NAME}.lock")
        elif status == "invalid":
            record.write_text('{"version":1,"pending":null,"pending":null}')
        elif status == "unsafe-mode":
            record.chmod(0o644)
    env_file = tmp_path / "setup.env"
    env_file.write_text(
        "\n".join(f"{name}=example" for name in (
            "AZURE_SUBSCRIPTION_ID", "AZURE_TENANT_ID", "AZURE_CLIENT_ID",
            "AZURE_CLIENT_SECRET", "NEXT_PUBLIC_ENTRA_CLIENT_ID", "NEXT_PUBLIC_ENTRA_TENANT_ID",
            "AIOPS_ENTRA_API_AUDIENCE", "AIOPS_ENTRA_GRANTS_JSON",
        )),
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    terraform = fake_bin / "terraform"
    terraform.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$1" >> "$FAKE_LOG"\n'
        'case "$1" in\n'
        'console) read -r expr; case "$expr" in '
        '\'var.copilot_rollout_mode\') echo \'"compatibility"\' ;; '
        'var.api_candidate_revision_suffix*) echo \'"unset"\' ;; '
        '\'var.api_image_digest\') echo \'""\' ;; *) exit 9 ;; esac ;;\n'
        'state) echo azurerm_resource_group.example ;;\n'
        'plan|apply|destroy|import)\n'
        '  if [ "$FAKE_EXPECT_LOCK" = "1" ]; then\n'
        '    python3 -I -c \'import fcntl, os\n'
        'with open(os.environ["FAKE_ACCOUNT_HOME"] + "/.aiops-api-staging.lock") as lock:\n'
        '    try:\n'
        '        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n'
        '    except BlockingIOError:\n'
        '        raise SystemExit(0)\n'
        '    raise SystemExit(9)\' || exit 9\n'
        '  fi\n'
        '  exit 0 ;;\n'
        '*) exit 9 ;;\nesac\n',
        encoding="utf-8",
    )
    terraform.chmod(0o700)
    python = fake_bin / "python3"
    python.write_text(
        f"""#!{sys.executable} -I
import importlib.util
import os
import sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == "-I":
    args = args[1:]
if args[0].endswith("/staging_journal.py"):
    spec = importlib.util.spec_from_file_location("staging_journal", args[0])
    journal = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(journal)
    journal.account_home = lambda: Path(os.environ["FAKE_ACCOUNT_HOME"])
    sys.exit(journal.main(args[1:]))
os.execv(sys.executable, [sys.executable, "-I", *args])
""",
        encoding="utf-8",
    )
    python.chmod(0o700)
    azure = fake_bin / "az"
    azure.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    azure.chmod(0o700)
    args = ["-lock-timeout=5s", "azurerm_container_app.api", RESOURCE_ID] if command == "import" else []
    if override:
        args.insert(0, override)
        if override == "saved.tfplan":
            (repo / "infra" / "terraform" / override).write_text("synthetic alternate plan")
    log = tmp_path / "calls"

    def run():
        return subprocess.run(
            ["/bin/bash", str(scripts / "deploy.sh"), *([command, *args] if command else [])],
            env={
                "PATH": f"{fake_bin}:/usr/bin:/bin",
                "HOME": str(tmp_path),
                "TMPDIR": str(tmp_path),
                "AIOPS_ENV_FILE": str(env_file),
                "AIOPS_CAPTURE_APIM_SNAPSHOT": "false",
                "AIOPS_DEFER_CATALOG_PUBLICATION": "true",
                "FAKE_LOG": str(log),
                **state_environment,
                "FAKE_ACCOUNT_HOME": str(account_home),
                "FAKE_EXPECT_LOCK": "1" if status == "idle" else "0",
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )

    if status == "busy":
        with (account_home / f"{staging_journal.NAME}.lock").open() as anchor:
            fcntl.flock(anchor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = run()
    else:
        result = run()

    if status in ("uncommissioned", "idle"):
        assert result.returncode == 0, result.stderr
        # plan/apply/destroy also pass the non-empty remote-state gate before Terraform.
        expected = {
            "plan": ["console", "console", "console", "state", command],
            "apply": ["console", "console", "console", "state", command],
            "destroy": ["console", "state", command],
        }.get(command, ["console", command])
        assert log.read_text().splitlines() == expected
    else:
        assert result.returncode == 1, result.stderr
        diagnostic = {
            "pending": "pending",
            "busy": "another deployment wrapper",
            "missing": "is missing",
            "missing-record": "cannot read or lock",
            "invalid": "duplicate",
            "unsafe-mode": "unsafe staging journal",
            "unsafe-link": "cannot read or lock",
        }
        assert diagnostic[status] in result.stderr
        assert not log.exists()
