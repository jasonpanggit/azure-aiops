"""Pytest configuration and fixtures."""

import json
import sys
from pathlib import Path

import pytest
import yaml

# Put src/ at the FRONT of sys.path so the repo's own packages win.
#
# This is not merely convenience: the installed `openai-agents` distribution
# also provides a top-level `agents` package. If site-packages is searched
# first, `import agents.operations` resolves to that third-party package and
# fails, taking down collection for every test module that touches the API
# layer. Removing any existing entry before inserting guarantees priority
# even when something else has already appended src/ further down the path.
repo_root = Path(__file__).parent.parent
src_path = str(repo_root / "src")
while src_path in sys.path:
    sys.path.remove(src_path)
sys.path.insert(0, src_path)

# Several test modules share helpers via `from tests.foundry_test_fixtures import ...`.
# That absolute form only resolves if the repo root is importable, so add it too.
root_path = str(repo_root)
if root_path not in sys.path:
    sys.path.insert(1, root_path)


@pytest.fixture
def deployed_fabric_config():
    """Load the deployment template with a representative runtime binding."""
    from fabric.config import FabricRuntimeConfig

    path = repo_root / "fabric.config.deploy.yaml"
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    payload["fabric"].update(
        require_runtime_bindings=False,
        workspace_id="33333333-3333-4333-8333-333333333333",
        lakehouse_id="44444444-4444-4444-8444-444444444444",
    )
    return FabricRuntimeConfig.load(
        path, env={"AIOPS_FABRIC_CONFIG_JSON": json.dumps(payload)}
    )
