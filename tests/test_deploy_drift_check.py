"""The post-apply drift check accepts an app pinned to any digest in terraform.tfvars."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TFVARS = """image_tag = "v2"
api_image_digest = "sha256:api"
web_image_digest = "sha256:web"
mcp_server_image_digest = "sha256:mcp" # --only
azure_mcp_image_digest  = "sha256:azmcp"
"""


@pytest.mark.parametrize("images,drift", [
    (["api@sha256:api", "web@sha256:web", "mcp@sha256:mcp", "azure-mcp@sha256:azmcp", "other:v2"], False),
    (["mcp@sha256:old"], True),
])
def test_drift_check_accepts_recorded_digests(tmp_path, images, drift):
    script = (ROOT / "infra/scripts/deploy.sh").read_text()
    function = re.search(r"^report_running_images\(\) \{\n.*?^\}\n", script, re.DOTALL | re.MULTILINE)[0]
    (tmp_path / "terraform.tfvars").write_text(TFVARS)
    rows = "".join(f"app{index}\\tregistry/{image}\\n" for index, image in enumerate(images))
    harness = (
        "set -euo pipefail\n"
        "terraform() { echo rg; }\n"
        f"az() {{ printf '{rows}'; }}\n"
        "sleep() { :; }\n"
        f"{function}report_running_images\n"
    )
    result = subprocess.run(
        ["bash", "-c", harness], capture_output=True, text=True, check=False, timeout=30,
        env={**os.environ, "tf_dir": str(tmp_path)},
    )
    assert (result.returncode != 0) is drift, result.stdout + result.stderr
    assert ("DRIFT" in result.stdout) is drift
