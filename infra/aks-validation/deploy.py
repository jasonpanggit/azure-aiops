"""Preview or deploy the standalone AKS validation template using setup bindings."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "setup_platform", ROOT / "infra/scripts/setup-platform.py"
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("The setup module could not be loaded")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


def read_json(command: list[str], label: str) -> object:
    """Read one JSON response without printing unrelated subprocess output."""
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode:
        raise setup.SetupError(f"Could not read {label}; command exited {result.returncode}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise setup.SetupError(f"{label} did not return valid JSON") from exc


def verify_account(account: object, target: dict[str, str]) -> None:
    """Require the setup-selected service principal and tenant before deployment."""
    setup.verify_azure_cli_account(account, target)


def main(argv: list[str] | None = None) -> int:
    """Run an explicit what-if or create after validating all target bindings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("what-if", "create"))
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(os.environ.get("AIOPS_ENV_FILE", ROOT / "web/.env.local")),
    )
    args = parser.parse_args(argv)
    settings = setup.read_env(args.env_file)
    binding = read_json(
        ["terraform", f"-chdir={ROOT / 'infra/terraform'}", "output", "-json",
         "monitoring_workspace_binding"],
        "Terraform monitoring workspace binding",
    )
    target = setup.monitoring_workspace_target(binding, settings)
    account = read_json(
        ["az", "account", "show", "--subscription", target["subscription_id"], "--output", "json"],
        "Azure CLI account",
    )
    verify_account(account, target)
    directory = ROOT / "infra/aks-validation"
    command = [
        "az", "deployment", "sub", args.action,
        "--subscription", target["subscription_id"],
        "--name", f"aiops-aks-validation-{target['location']}",
        "--location", target["location"],
        "--no-prompt", "true",
        "--template-file", str(directory / "main.bicep"),
        "--parameters", f"@{directory / 'main.parameters.json'}",
        f"workspaceResourceId={target['workspace_resource_id']}",
        f"location={target['location']}",
    ]
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (setup.SetupError, OSError) as exc:
        print(f"aks-validation: {exc}", file=sys.stderr)
        raise SystemExit(1)
