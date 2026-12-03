#!/usr/bin/env python3
"""Import the live API Container App environment into an ignored tfvars file."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = REPO_ROOT / "infra" / "terraform" / "api-live-env.auto.tfvars.json"
LIVE_ENVIRONMENT_QUERY = (
    "{id:id,name:name,containers:properties.template.containers[]."
    "{name:name,env:env[?name!='AIOPS_GATEWAY_ASSERTION'],"
    "excluded_count:length(env[?name=='AIOPS_GATEWAY_ASSERTION'])}}"
)


def _expected_app_id(subscription_id: str, resource_group: str, app_name: str) -> str:
    try:
        subscription = str(UUID(subscription_id))
    except ValueError as exc:
        raise ValueError("Subscription ID must be a UUID.") from exc
    if any(
        not value or value != value.strip() or value.startswith("-") or "/" in value
        for value in (resource_group, app_name)
    ):
        raise ValueError("The API target name or resource group is invalid.")
    return (
        f"/subscriptions/{subscription}/resourceGroups/{resource_group}"
        f"/providers/Microsoft.App/containerApps/{app_name}"
    )


def parse_live_environment(resource: dict[str, Any], container_name: str) -> list[dict[str, str]]:
    containers = resource.get("containers")
    if not isinstance(containers, list) or any(
        not isinstance(container, dict) for container in containers
    ):
        raise ValueError("The live container template is invalid.")
    if any(type(container.get("excluded_count")) is not int for container in containers):
        raise ValueError("The live environment projection is invalid.")
    if any(container["excluded_count"] != 0 for container in containers):
        raise ValueError("The retired gateway assertion is present; refusing the snapshot.")
    matches = [container for container in containers if container.get("name") == container_name]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one container named {container_name!r}.")

    environment = matches[0].get("env", [])
    if not isinstance(environment, list) or not environment or any(
        not isinstance(item, dict) for item in environment
    ):
        raise ValueError("The live container environment is empty or invalid.")

    imported: list[dict[str, str]] = []
    seen_names: set[str] = set()
    for item in environment:
        name = item.get("name")
        if not isinstance(name, str) or not name or name in seen_names:
            raise ValueError("The live environment contains an invalid or duplicate name.")
        seen_names.add(name)
        if name == "AIOPS_GATEWAY_ASSERTION":
            raise ValueError("The retired gateway assertion is present; refusing the snapshot.")

        if item.get("secretRef") is not None:
            secret_name = item["secretRef"]
            if (
                not isinstance(secret_name, str)
                or not secret_name
                or item.get("value") not in (None, "")
            ):
                raise ValueError(f"Environment entry {name!r} has an invalid secret reference.")
            imported.append({"name": name, "secret_name": secret_name})
        elif isinstance(item.get("value"), str):
            imported.append({"name": name, "value": item["value"]})
        else:
            raise ValueError(f"Environment entry {name!r} has no supported value or secret reference.")

    return imported


def write_tfvars(output: Path, environment: list[dict[str, str]]) -> None:
    relative_output = output.resolve().relative_to(REPO_ROOT)
    ignored = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", str(relative_output)],
        cwd=REPO_ROOT,
        check=False,
    )
    if ignored.returncode != 0:
        raise ValueError("Refusing to write imported environment data to a non-ignored path.")

    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".api-live-env-",
        suffix=".tmp",
        dir=output.parent,
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
            json.dump({"api_live_environment": environment}, temporary_file, indent=2)
            temporary_file.write("\n")
        os.link(temporary_name, output)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subscription-id", required=True)
    parser.add_argument("--resource-group")
    parser.add_argument("--app-name")
    parser.add_argument("--from-terraform-state", action="store_true")
    parser.add_argument("--container-name", default="api")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    if args.from_terraform_state:
        if args.resource_group or args.app_name:
            parser.error("--from-terraform-state cannot be combined with explicit targets")
    elif not args.resource_group or not args.app_name:
        parser.error("provide both --resource-group and --app-name, or --from-terraform-state")

    try:
        if args.from_terraform_state:
            outputs = {}
            for name in (
                "resource_group_name",
                "api_container_app_name",
                "monitoring_workspace_binding",
            ):
                result = subprocess.run(
                    [
                        "terraform",
                        f"-chdir={REPO_ROOT / 'infra' / 'terraform'}",
                        "output",
                        "-json" if name == "monitoring_workspace_binding" else "-raw",
                        name,
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if result.returncode != 0:
                    raise RuntimeError("Terraform could not read the required output.")
                outputs[name] = (
                    json.loads(result.stdout)
                    if name == "monitoring_workspace_binding"
                    else result.stdout.strip()
                )
            binding = outputs["monitoring_workspace_binding"]
            if (
                not isinstance(binding, dict)
                or str(binding.get("subscription_id") or "").casefold()
                != args.subscription_id.casefold()
            ):
                raise ValueError("Terraform outputs differ from the selected subscription.")
            resource_group = outputs["resource_group_name"]
            app_name = outputs["api_container_app_name"]
        else:
            resource_group, app_name = args.resource_group, args.app_name
        expected_id = _expected_app_id(args.subscription_id, resource_group, app_name)
        result = subprocess.run(
            [
                "az",
                "containerapp",
                "show",
                "--name",
                app_name,
                "--resource-group",
                resource_group,
                "--subscription",
                args.subscription_id,
                "--query",
                LIVE_ENVIRONMENT_QUERY,
                "--output",
                "json",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError("Azure CLI could not read the target Container App.")

        resource = json.loads(result.stdout)
        if (
            not isinstance(resource, dict)
            or str(resource.get("id") or "").casefold() != expected_id.casefold()
            or str(resource.get("name") or "").casefold() != app_name.casefold()
        ):
            raise ValueError("The live API differs from the selected target.")
        environment = parse_live_environment(resource, args.container_name)
        write_tfvars(args.output, environment)
    except (OSError, TypeError, ValueError, json.JSONDecodeError, RuntimeError) as error:
        print(f"Import failed: {error}", file=sys.stderr)
        return 1

    secret_count = sum("secret_name" in item for item in environment)
    print(
        f"Imported {len(environment)} environment entries "
        f"({secret_count} secret references) from {app_name}; "
        f"wrote protected, ignored file {args.output.resolve().relative_to(REPO_ROOT)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
