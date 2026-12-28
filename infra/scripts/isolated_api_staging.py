"""Operator-window staging for one pinned API revision.

The window is an operator assertion, not an Azure-enforced writer fence.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from isolated_api_staging_guard import (
    StagingGuardError,
    _inputs,
    validate_platform_observation,
    validate_staging_plan,
    validate_unstaged_state,
)
from staging_journal import Journal, JournalError, locked_journal

API_VERSION = "2025-07-01"
CONFIRMATION = "CONFIRM ISOLATED API STAGING"


class StageError(RuntimeError):
    """A staging prerequisite or verification failed."""


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise StageError(message)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        _check(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _json(raw: str) -> Any:
    try:
        return json.loads(raw, object_pairs_hook=_unique_pairs)
    except (ValueError, TypeError) as exc:
        raise StageError("invalid JSON response") from exc


def _run(arguments: list[str], *, timeout: int = 120) -> str:
    try:
        result = subprocess.run(
            arguments, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise StageError(f"{arguments[0]} {arguments[1]} timed out") from exc
    except OSError as exc:
        raise StageError(f"could not start {arguments[0]}") from exc
    _check(result.returncode == 0, f"{arguments[0]} {arguments[1]} failed (exit {result.returncode})")
    _check(len(result.stdout) <= 16_000_000, "command response exceeded limit")
    return result.stdout


def _instant(value: Any) -> datetime:
    _check(isinstance(value, str), "window timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise StageError("invalid window timestamp") from exc
    _check(parsed.utcoffset() is not None, "window timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _window(path: str) -> tuple[dict[str, Any], str]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            _check(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and info.st_mode & 0o077 == 0
                and info.st_size <= 8192,
                "window file must be a private owner-only regular file",
            )
            raw = stream.read(8193)
    except OSError as exc:
        raise StageError("cannot read the private operator window") from exc
    _check(len(raw) <= 8192, "window file is too large")
    try:
        data = _json(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise StageError("invalid window file encoding") from exc
    _check(isinstance(data, dict), "invalid window file")
    _check(
        set(data) == {
            "action", "operator", "authorization_reference", "starts_at", "ends_at",
            "resource_id", "serving_revision", "candidate_image", "candidate_suffix",
        }
        and data["action"] == "isolated-api-staging"
        and all(isinstance(value, str) and value.strip() for value in data.values()),
        "invalid window fields",
    )
    start, end = _instant(data["starts_at"]), _instant(data["ends_at"])
    now = datetime.now(UTC)
    _check(start <= now < end and end - start <= timedelta(hours=1), "operator window is not active")
    return data, hashlib.sha256(raw).hexdigest()


def _same_window(path: str, expected_hash: str) -> None:
    _, actual_hash = _window(path)
    _check(actual_hash == expected_hash, "operator window changed")


def _response(url: str) -> Any:
    return _json(_run(["az", "rest", "--method", "get", "--url", url, "--output", "json"]))


def _observe(resource_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    root = f"https://management.azure.com{resource_id}"
    app = _response(f"{root}?api-version={API_VERSION}")
    url = f"{root}/revisions?api-version={API_VERSION}"
    revisions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _ in range(100):
        parts = urlsplit(url)
        _check(
            parts.scheme == "https"
            and parts.netloc == "management.azure.com"
            and parts.path == f"{resource_id}/revisions"
            and not parts.fragment
            and url not in seen,
            "invalid revision pagination",
        )
        seen.add(url)
        page = _response(url)
        _check(isinstance(page, dict) and isinstance(page.get("value"), list), "invalid revision page")
        revisions.extend(page["value"])
        _check(len(revisions) <= 10000, "revision list exceeded limit")
        url = page.get("nextLink", "")
        _check(url is None or isinstance(url, str), "invalid revision nextLink")
        url = url or ""
        if not url:
            _check(isinstance(app, dict), "invalid app response")
            return app, revisions
    raise StageError("revision pagination did not complete")


def _serving_template(app: dict[str, Any], revisions: list[dict[str, Any]], name: str) -> dict[str, Any]:
    properties = app.get("properties")
    _check(isinstance(properties, dict) and isinstance(properties.get("template"), dict), "missing app template")
    rows = [row for row in revisions if isinstance(row, dict) and row.get("name") == name]
    _check(len(rows) == 1 and isinstance(rows[0].get("properties"), dict), "serving revision is ambiguous")
    template = rows[0]["properties"].get("template")
    _check(isinstance(template, dict) and template == properties["template"], "serving template does not match app template")
    return copy.deepcopy(template)


def _candidate_template(base: dict[str, Any], suffix: str, image: str) -> dict[str, Any]:
    result = copy.deepcopy(base)
    result["revisionSuffix"] = suffix
    containers = result.get("containers")
    _check(isinstance(containers, list) and len(containers) == 1 and isinstance(containers[0], dict), "unsupported container template")
    container = containers[0]
    container["image"] = image
    entries = container.get("env")
    _check(isinstance(entries, list), "missing candidate environment")
    for name, value in {
        "AIOPS_COPILOT_ROLLOUT_MODE": "compatibility",
        "AIOPS_COPILOT_CANARY_PERCENTAGE": "0",
        "AIOPS_API_IMAGE_DIGEST": image.rsplit("@", 1)[-1],
    }.items():
        matches = [item for item in entries if isinstance(item, dict) and item.get("name") == name]
        _check(len(matches) == 1 and not matches[0].get("secretRef"), "unsupported rollout environment")
        matches[0]["value"] = value
    return result


def _verify(
    app: dict[str, Any], revisions: list[dict[str, Any]], window: dict[str, Any],
    expected_template: dict[str, Any], *, candidate_expected: bool,
) -> None:
    resource_id = window["resource_id"]
    validate_platform_observation(
        app, revisions,
        resource_id=resource_id,
        serving_revision=window["serving_revision"],
        candidate_revision=resource_id.rsplit("/", 1)[1] + "--" + window["candidate_suffix"],
        candidate_image=window["candidate_image"],
        revision_suffix=window["candidate_suffix"],
        candidate_mode="compatibility",
        candidate_percentage="0",
        candidate_expected=candidate_expected,
        revisions_complete=True,
        expected_candidate_template=expected_template,
    )


def _pin_only(app: dict[str, Any], revisions: list[dict[str, Any]], window: dict[str, Any]) -> None:
    candidate = window["resource_id"].rsplit("/", 1)[1] + "--" + window["candidate_suffix"]
    _check(all(isinstance(row, dict) for row in revisions), "invalid revision list")
    _check(sum(row.get("name") == candidate for row in revisions) <= 1, "duplicate candidate")
    without_candidate = [row for row in revisions if row.get("name") != candidate]
    _verify(app, without_candidate, window, {}, candidate_expected=False)


def _validate_variable_args(arguments: list[str]) -> None:
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument in ("-var", "-var-file", "--var-file"):
            index += 1
            _check(index < len(arguments) and bool(arguments[index]), "missing Terraform variable argument")
        else:
            _check(
                argument.startswith(("-var=", "-var-file=", "--var-file="))
                and bool(argument.split("=", 1)[1]),
                "unsupported Terraform option",
            )
        index += 1


def _require_qualified_platform() -> None:
    raise StageError(
        "isolated staging is on HOLD: provider and live recovery verification are outstanding"
    )


def stage(window_path: str, variable_args: list[str]) -> None:
    _require_qualified_platform()
    _check(bool(window_path), "a separately authorized operator window is required")
    with locked_journal() as journal:
        journal.require_idle()
        _stage(journal, window_path, variable_args)


def _stage(journal: Journal, window_path: str, variable_args: list[str]) -> None:
    window, window_hash = _window(window_path)
    resource_id = window["resource_id"]
    _inputs(resource_id, window["candidate_image"], window["candidate_suffix"], "compatibility", "0")
    _validate_variable_args(variable_args)
    subscription = os.environ.get("ARM_SUBSCRIPTION_ID", "")
    _check(
        resource_id.casefold().startswith(f"/subscriptions/{subscription}/resourcegroups/".casefold())
        and bool(subscription),
        "window target does not match the deployment subscription",
    )
    _check(not any(os.environ.get(name) for name in os.environ if name.startswith("TF_CLI_ARGS")), "Terraform CLI argument overrides are not allowed")
    _check(
        not any(os.environ.get(name) for name in ("TF_WORKSPACE", "TF_DATA_DIR")),
        "alternate Terraform workspace or data directory is not allowed",
    )
    _check(sys.stdin.isatty(), "interactive operator confirmation is required")
    print(
        f"Target: {resource_id}\nServing: {window['serving_revision']}"
        f"\nCandidate image: {window['candidate_image']}\nCandidate suffix: {window['candidate_suffix']}"
        f"\nOperator: {window['operator']}\nWindow expiry: {window['ends_at']}"
        f"\nWindow reference: {window['authorization_reference']}\nWindow SHA-256: {window_hash}"
    )
    _check(input(f"Type {CONFIRMATION}: ") == CONFIRMATION, "operator did not confirm the window")
    _same_window(window_path, window_hash)
    state_hash = journal.state_hash()
    validate_unstaged_state(
        _json(_run(["terraform", "show", "-json", str(journal.state)])),
        resource_id=resource_id,
        serving_revision=window["serving_revision"],
    )
    pre_app, pre_revisions = _observe(resource_id)
    base = _serving_template(pre_app, pre_revisions, window["serving_revision"])
    expected = _candidate_template(base, window["candidate_suffix"], window["candidate_image"])
    _verify(pre_app, pre_revisions, window, expected, candidate_expected=False)

    with tempfile.TemporaryDirectory(prefix="aiops-isolated-stage-") as directory:
        plan_path = str(Path(directory) / "stage.tfplan")
        _run([
            "terraform", "plan", "-input=false", "-lock=true", "-target=azurerm_container_app.api",
            f"-state={journal.state}", f"-out={plan_path}", *variable_args,
            "-var=api_isolated_staging=true",
            f"-var=api_candidate_revision_suffix={window['candidate_suffix']}",
            "-var=copilot_rollout_mode=compatibility",
        ], timeout=900)
        plan_bytes = Path(plan_path).read_bytes()
        plan_hash = hashlib.sha256(plan_bytes).hexdigest()
        plan = _json(_run(["terraform", "show", "-json", plan_path]))
        validate_staging_plan(
            plan, resource_id=resource_id, image=window["candidate_image"],
            revision_suffix=window["candidate_suffix"], serving_revision=window["serving_revision"],
            mode="compatibility", percentage="0",
        )
        _same_window(window_path, window_hash)
        before_app, before_revisions = _observe(resource_id)
        _verify(before_app, before_revisions, window, expected, candidate_expected=False)
        _check(_serving_template(before_app, before_revisions, window["serving_revision"]) == base, "serving template drifted")
        _check(before_app.get("properties", {}).get("configuration") == pre_app.get("properties", {}).get("configuration"), "application configuration drifted")
        _check(journal.state_hash() == state_hash, "deployment state changed before candidate apply")
        _check(hashlib.sha256(Path(plan_path).read_bytes()).hexdigest() == plan_hash, "saved plan changed after inspection")
        journal.mark_pending({
            "resource_id": resource_id,
            "serving_revision": window["serving_revision"],
            "candidate_image": window["candidate_image"],
            "candidate_suffix": window["candidate_suffix"],
            "authorization_reference": window["authorization_reference"],
            "window_sha256": window_hash,
            "state_sha256_before": state_hash,
            "saved_plan_sha256": plan_hash,
            "recorded_at": datetime.now(UTC).isoformat(),
        })
        try:
            _same_window(window_path, window_hash)
            _check(journal.state_hash() == state_hash, "deployment state changed after marking pending")
            _check(hashlib.sha256(Path(plan_path).read_bytes()).hexdigest() == plan_hash, "saved plan changed after inspection")
            _run([
                "terraform", "apply", "-input=false", "-lock=true",
                f"-state={journal.state}", plan_path,
            ], timeout=900)
            _same_window(window_path, window_hash)
            post_app, post_revisions = _observe(resource_id)
            _verify(post_app, post_revisions, window, expected, candidate_expected=True)
            _check(post_app.get("properties", {}).get("configuration") == pre_app.get("properties", {}).get("configuration"), "application configuration drifted after apply")
        except (StageError, StagingGuardError, OSError, KeyboardInterrupt):
            print(
                "Apply may still be running or state/lock may be incomplete. "
                "The journal remains pending; operation status is unverified. "
                "Do not retry or force-unlock without investigating the operation and lock.",
                file=sys.stderr,
            )
            try:
                failure_app, failure_revisions = _observe(resource_id)
                _pin_only(failure_app, failure_revisions, window)
                print("Serving pin observed, but staging failed; state remains unverified. No automatic rollback attempted.", file=sys.stderr)
            except (StageError, StagingGuardError):
                print("Serving pin and staging state are unverified. No automatic rollback attempted; intervene.", file=sys.stderr)
            raise
    print("Isolated staging observed; journal remains pending until separately authorized operator reconciliation.")


def main() -> int:
    window_path = os.environ.get("AIOPS_ISOLATED_STAGE_WINDOW", "")
    if os.environ.get("AIOPS_API_AUTHORIZATION_RELEASE", "0") != "0":
        print("isolated staging cannot be combined with an authorization release", file=sys.stderr)
        return 1
    try:
        stage(window_path, sys.argv[1:])
    except (StageError, StagingGuardError, JournalError, OSError) as exc:
        print(f"isolated staging refused: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("isolated staging interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
