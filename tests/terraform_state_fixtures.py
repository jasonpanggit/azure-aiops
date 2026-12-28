"""Offline fixtures for deploy.sh's fixed local Terraform state path.

The state file here is a synthetic placeholder; no real state or tfvars are read.
"""

from __future__ import annotations

import json
from pathlib import Path


def make_state_path(root: Path, *, state_exists: bool = True) -> Path:
    """An owner-only state directory outside the fake checkout, as deploy.sh requires."""
    directory = root / "tf-state"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    state = directory.resolve() / "terraform.tfstate"
    if state_exists:
        state.write_text("{}", encoding="utf-8")
        state.chmod(0o600)
    return state


def write_backend_marker(terraform_dir: Path, state: Path) -> None:
    """What `terraform init -backend-config=path=...` records for the local backend."""
    data_dir = terraform_dir / ".terraform"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "terraform.tfstate").write_text(
        json.dumps({"backend": {"type": "local", "config": {"path": str(state)}}}),
        encoding="utf-8",
    )


def initialized_local_state(root: Path, terraform_dir: Path) -> dict[str, str]:
    """Create the state path and an initialized checkout; returns the env to use."""
    state = make_state_path(root)
    write_backend_marker(terraform_dir, state)
    return {"AIOPS_TF_STATE_PATH": str(state)}
