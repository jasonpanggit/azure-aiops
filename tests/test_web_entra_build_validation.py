"""Offline checks for required workbench image build arguments."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"
BUILD_ARGUMENTS = {
    "NEXT_PUBLIC_ENTRA_CLIENT_ID": "workbench-client",
    "NEXT_PUBLIC_ENTRA_TENANT_ID": "example-tenant",
    "NEXT_PUBLIC_ENTRA_API_SCOPE": "api://example-api/access_as_user",
}


def _validate(arguments):
    return subprocess.run(
        ["/bin/sh", str(WEB / "validate-entra-build.sh")],
        env=arguments,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


@pytest.mark.parametrize("name", BUILD_ARGUMENTS)
@pytest.mark.parametrize("value", [None, "", " \t"])
def test_missing_or_blank_required_build_argument_is_rejected(name, value):
    arguments = dict(BUILD_ARGUMENTS)
    if value is None:
        del arguments[name]
    else:
        arguments[name] = value

    result = _validate(arguments)

    assert result.returncode != 0
    assert f"{name} must not be blank" in result.stderr


def test_explicit_nonblank_build_arguments_are_accepted():
    result = _validate(BUILD_ARGUMENTS)

    assert result.returncode == 0, result.stderr


def test_builder_runs_validation_before_building():
    dockerfile = (WEB / "Dockerfile").read_text(encoding="utf-8")
    for name in BUILD_ARGUMENTS:
        assert f"ARG {name}\n" in dockerfile

    copy = dockerfile.index("COPY validate-entra-build.sh ./validate-entra-build.sh")
    validate = dockerfile.index("RUN sh ./validate-entra-build.sh")
    build = dockerfile.index("RUN npm run build")
    assert copy < validate < build
