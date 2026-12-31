"""Exercise the release script with offline tools and real child processes."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMAGES = {"aiops-api", "aiops-web", "mcp-server", "azure-mcp"}


def digest_of(image: str) -> str:
    return "sha256:" + hashlib.sha256(image.encode()).hexdigest()


# --only name, image, recorded variable and deploy target.
PARTIAL = [
    ("api", "aiops-api", "api_image_digest", "azurerm_container_app.api"),
    ("web", "aiops-web", "web_image_digest", "azurerm_container_app.web"),
    ("mcp-server", "mcp-server", "mcp_server_image_digest", "azurerm_container_app.mcp_server"),
    ("azure-mcp", "azure-mcp", "azure_mcp_image_digest", "azurerm_container_app.azure_mcp"),
]


@pytest.fixture
def release(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "infra/scripts"
    scripts.mkdir(parents=True)
    shutil.copy(ROOT / "infra/scripts/build-and-push.sh", scripts)
    (repo / "infra/terraform").mkdir()
    tfvars = repo / "infra/terraform/terraform.tfvars"
    tfvars.write_text('image_tag = "old"\n')
    (repo / "web").mkdir()
    shutil.copy(ROOT / "web/validate-entra-build.sh", repo / "web")
    for filename in (
        "Dockerfile",
        "web/Dockerfile",
        "Dockerfile.mcp",
        "Dockerfile.azure-mcp",
    ):
        (repo / filename).write_text("FROM scratch\n")
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "."],
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "-qm",
            "fixture",
        ],
    ):
        subprocess.run(command, cwd=repo, check=True, capture_output=True)
    tools = tmp_path / "bin"
    tools.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    terraform = tools / "terraform"
    terraform.write_text("#!/bin/sh\nprintf 'test.azurecr.io\\n'\n")
    terraform.chmod(0o755)
    az = tools / "az"
    az.write_text(
        f"#!{sys.executable}\n"
        r"""
import hashlib
import json
import os
from pathlib import Path
import sys
import time

state = Path(os.environ["BUILD_TEST_STATE"])
args = sys.argv[1:]
if args[:2] == ["account", "show"]:
    query = args[args.index("--query") + 1]
    print({"id": "11111111-1111-1111-1111-111111111111", "tenantId": "test-tenant"}[query])
    sys.exit(0)
def event(kind, image):
    with (state / "events").open("a") as stream:
        stream.write(json.dumps([kind, image]) + "\n")
if args[:2] == ["acr", "show"]:
    print("/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/rg/providers/Microsoft.ContainerRegistry/registries/test")
    sys.exit(0)
if args[:3] == ["acr", "repository", "show"]:
    image = args[args.index("--image") + 1].split(":")[0]
    if os.environ.get("BUILD_TEST_EXISTING") == image:
        sys.exit(0)
    if not (state / (image + ".done")).exists():
        sys.exit(1)
    if os.environ.get("BUILD_TEST_MISSING") == image:
        sys.exit(1)
    event("verify", image)
    if "--output" in args:
        print(json.dumps({"name": "release-test", "digest": "sha256:" + hashlib.sha256(image.encode()).hexdigest()}))
elif args[:2] == ["acr", "build"]:
    assert Path(args[args.index("--file") + 1]).is_file()
    image = args[args.index("--image") + 1].split(":")[0]
    event("start", image)
    # The first batch must actually overlap, not merely claim parallelism.
    expected = int(os.environ.get("BUILD_TEST_EXPECT_OVERLAP", "1"))
    if image in ["aiops-api", "aiops-web", "mcp-server", "azure-mcp"][:expected]:
        deadline = time.monotonic() + 5
        while True:
            rows = [json.loads(line) for line in (state / "events").read_text().splitlines()]
            if sum(row[0] == "start" for row in rows) >= expected:
                break
            if time.monotonic() > deadline:
                event("timeout", image)
                sys.exit(8)
            time.sleep(.01)
    time.sleep(.05)
    assert Path(args[args.index("--file") + 1]).is_file()
    if os.environ.get("BUILD_TEST_FAIL") == image:
        event("fail", image)
        sys.exit(7)
    (state / (image + ".done")).touch()
    event("finish", image)
else:
    sys.exit("Unexpected az command: " + repr(args))
"""
    )
    az.chmod(0o755)
    # The setup file, not the ambient shell, owns the web build configuration.
    setup_file = tmp_path / "setup.env"
    setup_file.write_text(
        "AZURE_SUBSCRIPTION_ID=11111111-1111-1111-1111-111111111111\n"
        "AZURE_TENANT_ID=test-tenant\n"
        "NEXT_PUBLIC_ENTRA_CLIENT_ID=test-client\n"
        "NEXT_PUBLIC_ENTRA_TENANT_ID=test-tenant\n"
        "NEXT_PUBLIC_ENTRA_API_SCOPE=api://test/access\n"
        "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE=\n",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "BUILD_TEST_STATE": str(state),
        "AIOPS_ENV_FILE": str(setup_file),
        "AIOPS_BUILD_MODE": "acr",
        "AIOPS_BUILD_PARALLELISM": "2",
    }

    def run(extra_env=None, flags=(), seed=None):
        if seed is not None:
            tfvars.write_text(seed)
        result = subprocess.run(
            ["bash", str(scripts / "build-and-push.sh"), "release-test", *flags],
            cwd=repo,
            env={**env, **(extra_env or {})},
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
        events = state / "events"
        rows = (
            [json.loads(line) for line in events.read_text().splitlines()]
            if events.exists()
            else []
        )
        assert not list(repo.glob(".acr-build-context.*"))
        return result, rows, tfvars.read_text()

    return run


@pytest.mark.parametrize("parallelism", [1, 2, 3, 4])
def test_builds_overlap_within_bound_before_recording_release(release, parallelism):
    result, events, tfvars = release(
        {
            "AIOPS_BUILD_PARALLELISM": str(parallelism),
            "BUILD_TEST_EXPECT_OVERLAP": str(parallelism),
        }
    )
    assert result.returncode == 0, result.stderr
    active, peak = set(), 0
    for kind, image in events:
        if kind == "start":
            active.add(image)
            peak = max(peak, len(active))
        elif kind == "finish":
            active.remove(image)
    assert not active
    assert peak == parallelism
    assert {image for kind, image in events if kind == "finish"} == IMAGES
    assert {image for kind, image in events if kind == "verify"} == IMAGES
    assert events.index(["verify", "aiops-api"]) > max(
        i for i, row in enumerate(events) if row[0] == "finish"
    )
    assert 'image_tag     = "release-test"' in tfvars
    assert digest_of("aiops-api") in tfvars


def test_failed_batch_joins_siblings_without_recording_or_next_batch(release):
    result, events, tfvars = release(
        {
            "BUILD_TEST_FAIL": "aiops-api",
            "BUILD_TEST_EXPECT_OVERLAP": "2",
        },
        flags=("--deploy",),
    )
    assert result.returncode != 0
    assert ["finish", "aiops-web"] in events
    assert {image for kind, image in events if kind == "start"} == {
        "aiops-api",
        "aiops-web",
    }
    assert not any(kind == "verify" for kind, _ in events)
    assert tfvars == 'image_tag = "old"\n'
    assert "NOT recording or deploying" in result.stderr


def test_missing_manifest_does_not_record_release(release):
    result, _, tfvars = release({"BUILD_TEST_MISSING": "azure-mcp"})
    assert result.returncode != 0
    assert tfvars == 'image_tag = "old"\n'
    assert "tag is incomplete" in result.stderr


@pytest.mark.parametrize("name,image,variable,target", PARTIAL)
def test_only_builds_and_records_the_named_image(release, name, image, variable, target):
    result, events, tfvars = release(flags=(f"--only={name}",))
    assert result.returncode == 0, result.stderr
    assert {built for _, built in events} == {image}
    assert f'{variable} = "{digest_of(image)}"' in tfvars
    assert 'image_tag = "old"' in tfvars
    assert f"-target={target}" in result.stdout
    assert result.stdout.count("-target=") == 1


def test_only_replaces_recorded_values_for_each_named_image(release):
    result, events, tfvars = release(
        flags=("--only", "web,api"),
        seed='image_tag = "old"\n  api_image_digest   = "sha256:old"\n',
    )
    assert result.returncode == 0, result.stderr
    assert {image for _, image in events} == {"aiops-api", "aiops-web"}
    assert f'api_image_digest = "{digest_of("aiops-api")}"' in tfvars and "sha256:old" not in tfvars
    assert f'web_image_digest = "{digest_of("aiops-web")}"' in tfvars
    assert "deployment_source_revision = " in tfvars


@pytest.mark.parametrize("flags", [
    ("--only",), ("--only", ""), ("--only", ","), ("--only", "web,db"),
    ("--only", "web", "--deploy"), ("--only", "api", "--api-authorization-release"),
    ("--only", "web", "--only", "api"),
])
def test_only_rejects_bad_selections_before_building(release, flags):
    result, events, tfvars = release(flags=flags)
    assert result.returncode == 2, result.stderr
    assert not events
    assert tfvars == 'image_tag = "old"\n'


@pytest.mark.parametrize("name,image", [(name, image) for name, image, _, _ in PARTIAL])
def test_only_never_records_an_existing_tag(release, name, image):
    result, events, tfvars = release({"BUILD_TEST_EXISTING": image}, flags=("--only", name))
    assert result.returncode != 0
    assert ["start", image] not in events
    assert tfvars == 'image_tag = "old"\n'


def test_full_build_never_reuses_an_image_an_earlier_partial_build_left(release):
    first, _, _ = release(flags=("--only", "mcp-server"))
    assert first.returncode == 0, first.stderr
    full, _, tfvars = release()
    assert full.returncode != 0
    assert "mcp-server:release-test already exists" in full.stderr
    assert "# --only" in tfvars and 'image_tag = "old"' in tfvars


def test_full_build_releases_only_the_pins_that_only_made(release):
    result, _, tfvars = release(seed=(
        'mcp_server_image_digest = "sha256:partial" # --only\n'
        'azure_mcp_image_digest = "sha256:mine"\n'
    ))
    assert result.returncode == 0, result.stderr
    assert 'mcp_server_image_digest = ""' in tfvars
    assert 'azure_mcp_image_digest = "sha256:mine"' in tfvars


def test_full_build_moves_a_recorded_web_digest_forward(release):
    result, _, tfvars = release(seed='image_tag = "old"\nweb_image_digest = "sha256:old"\n')
    assert result.returncode == 0, result.stderr
    assert f'web_image_digest = "{digest_of("aiops-web")}"' in tfvars


def test_authorization_release_stays_api_only(release):
    result, events, tfvars = release(flags=("--api-authorization-release",))
    assert result.returncode == 0, result.stderr
    assert {image for _, image in events} == {"aiops-api"}
    assert 'image_tag = "old"' in tfvars
    assert digest_of("aiops-api") in tfvars


def test_existing_api_tag_is_not_overwritten(release):
    result, events, tfvars = release({"BUILD_TEST_EXISTING": "aiops-api"})
    assert result.returncode != 0
    assert ["start", "aiops-api"] not in events
    assert tfvars == 'image_tag = "old"\n'
    assert "refusing to reuse existing API tag" in result.stderr


@pytest.mark.parametrize("value", ["0", "5", "-1", "two", "2;exit 0"])
def test_invalid_parallelism_is_rejected(release, value):
    result, events, tfvars = release({"AIOPS_BUILD_PARALLELISM": value})
    assert result.returncode == 2
    assert not events
    assert tfvars == 'image_tag = "old"\n'


def test_api_dependency_ownership_does_not_duplicate_virtualenv_layer():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "COPY --from=builder --chown=10001:10001 /app/.venv /app/.venv" in dockerfile
    assert "find /app -path /app/.venv -prune -o -exec chown aiops:aiops {} +" in dockerfile
    assert "chown -R aiops:aiops /data /app" not in dockerfile
    assert "useradd --create-home --uid 10001 aiops" in dockerfile
    assert "USER aiops" in dockerfile
