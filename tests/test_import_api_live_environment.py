from __future__ import annotations

import copy
import json
import stat
import subprocess

import pytest

from infra.scripts import import_api_live_environment as importer

SUBSCRIPTION = "11111111-1111-1111-1111-111111111111"
RESOURCE_GROUP = "validation-rg"
APP_NAME = "validation-api"
GROUP_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}"
APP_ID = f"{GROUP_ID}/providers/Microsoft.App/containerApps/{APP_NAME}"


def _live_app() -> dict:
    return {
        "id": APP_ID,
        "name": APP_NAME,
        "containers": [{
            "name": "api",
            "excluded_count": 0,
            "env": [
                {"name": "FIRST", "value": "literal"},
                {"name": "SECOND", "secretRef": "existing-secret"},
            ],
        }],
    }


def test_import_from_state_preserves_environment_and_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []
    written = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        if command[0] == "terraform":
            value = {
                "resource_group_name": RESOURCE_GROUP,
                "api_container_app_name": APP_NAME,
                "monitoring_workspace_binding": json.dumps({"subscription_id": SUBSCRIPTION}),
            }[command[-1]]
            return subprocess.CompletedProcess(command, 0, stdout=value)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(_live_app()))

    monkeypatch.setattr(importer.subprocess, "run", fake_run)
    monkeypatch.setattr(importer, "write_tfvars", lambda path, env: written.append((path, env)))
    assert importer.main(["--subscription-id", SUBSCRIPTION, "--from-terraform-state"]) == 0
    assert all("show" not in call for call in calls[:3])
    assert calls[3][calls[3].index("--subscription") + 1] == SUBSCRIPTION
    assert calls[3][calls[3].index("--resource-group") + 1] == RESOURCE_GROUP
    assert calls[3][calls[3].index("--name") + 1] == APP_NAME
    assert calls[3][calls[3].index("--query") + 1] == importer.LIVE_ENVIRONMENT_QUERY
    assert written[0][1] == [
        {"name": "FIRST", "value": "literal"},
        {"name": "SECOND", "secret_name": "existing-secret"},
    ]


def test_import_still_accepts_explicit_api_target(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    written = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(_live_app()))

    monkeypatch.setattr(importer.subprocess, "run", fake_run)
    monkeypatch.setattr(importer, "write_tfvars", lambda _path, env: written.append(env))
    assert importer.main([
        "--subscription-id", SUBSCRIPTION,
        "--resource-group", RESOURCE_GROUP,
        "--app-name", APP_NAME,
    ]) == 0
    assert len(calls) == 1 and calls[0][0] == "az"
    assert len(written) == 1


@pytest.mark.parametrize(
    "defect", ["containers", "environment-row", "duplicate", "projection", "assertion"]
)
def test_import_rejects_malformed_live_environment(defect: str) -> None:
    app = _live_app()
    if defect == "containers":
        app["containers"] = ["invalid"]
    elif defect == "projection":
        app["containers"][0].pop("excluded_count")
    elif defect == "assertion":
        app["containers"][0]["excluded_count"] = 1
    else:
        environment = app["containers"][0]["env"]
        environment.append("invalid" if defect == "environment-row" else copy.deepcopy(environment[0]))
    with pytest.raises(ValueError):
        importer.parse_live_environment(app, "api")


def test_import_rejects_an_assertion_returned_by_a_broken_projection() -> None:
    app = _live_app()
    app["containers"][0]["env"].append({"name": "AIOPS_GATEWAY_ASSERTION"})
    with pytest.raises(ValueError):
        importer.parse_live_environment(app, "api")


def test_import_rejects_live_resource_id_mismatch_before_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(command, **_kwargs):
        if command[0] == "terraform":
            value = {
                "resource_group_name": RESOURCE_GROUP,
                "api_container_app_name": APP_NAME,
                "monitoring_workspace_binding": json.dumps({"subscription_id": SUBSCRIPTION}),
            }[command[-1]]
            return subprocess.CompletedProcess(command, 0, stdout=value)
        payload = _live_app()
        payload["id"] = APP_ID.replace(RESOURCE_GROUP, "other-rg")
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload))

    written = []
    monkeypatch.setattr(importer.subprocess, "run", fake_run)
    monkeypatch.setattr(importer, "write_tfvars", lambda *_args: written.append(True))
    assert importer.main(["--subscription-id", SUBSCRIPTION, "--from-terraform-state"]) == 1
    assert written == []


def test_import_refuses_projection_with_retired_assertion(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _live_app()
    app["containers"][0]["excluded_count"] = 1
    written = []
    monkeypatch.setattr(
        importer.subprocess, "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command, 0, stdout=json.dumps(app)
        ),
    )
    monkeypatch.setattr(importer, "write_tfvars", lambda *_args: written.append(True))
    assert importer.main([
        "--subscription-id", SUBSCRIPTION,
        "--resource-group", RESOURCE_GROUP,
        "--app-name", APP_NAME,
    ]) == 1
    assert written == []


def test_import_does_not_replace_an_existing_snapshot(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(importer, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        importer.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], 0)
    )
    output = tmp_path / "existing.tfvars.json"
    output.write_text("existing", encoding="utf-8")
    with pytest.raises(FileExistsError):
        importer.write_tfvars(output, [{"name": "NEW", "value": "new"}])
    assert output.read_text(encoding="utf-8") == "existing"


def test_import_writes_a_new_private_snapshot(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importer, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        importer.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], 0)
    )
    output = tmp_path / "candidate.tfvars.json"
    environment = [{"name": "FIRST", "value": "value"}]
    importer.write_tfvars(output, environment)
    assert json.loads(output.read_text(encoding="utf-8")) == {
        "api_live_environment": environment
    }
    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_import_rejects_output_subscription_mismatch_before_live_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        value = {
            "resource_group_name": RESOURCE_GROUP,
            "api_container_app_name": APP_NAME,
            "monitoring_workspace_binding": json.dumps({"subscription_id": "other"}),
        }[command[-1]]
        return subprocess.CompletedProcess(command, 0, stdout=value)

    monkeypatch.setattr(importer.subprocess, "run", fake_run)
    assert importer.main(["--subscription-id", SUBSCRIPTION, "--from-terraform-state"]) == 1
    assert all(call[0] == "terraform" for call in calls)
