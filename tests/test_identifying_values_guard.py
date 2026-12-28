"""Keep personally and environment-identifying values out of the public repository tree.

The repository is public. Tenant and subscription IDs are configuration, never source: code, Terraform, scripts,
configs, docs and planning text must not carry them, and tests may only use clearly synthetic IDs. User-name home
paths, the current developer's account name, personal Microsoft e-mail addresses and Azure subscription display names
are blocked in every tracked text file.

The scan is a static ``git grep`` over tracked files (working-tree content); it performs no network access. Git
history is permanent and out of scope. The allowlist below names the tracked files that still carry such values and
why they cannot be edited. Failures report file:line locations only, never the matched content.

Known limitation: a bare 8-hex prefix of a retired ID (for example in prose) is not detected, because a digest of a
32-bit prefix would be trivially reversible. Full GUIDs, GUIDs bound to tenant/subscription keywords and
``/subscriptions/<GUID>`` resource paths are detected.
"""

from __future__ import annotations

import getpass
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# SHA-256 of the lower-cased tenant and subscription GUIDs that were previously committed. Digests, not values, so
# this guard never re-publishes them; a 122-bit GUID cannot be recovered from its hash.
KNOWN_ID_DIGESTS = frozenset(
    {
        "b8da78f561b3e6ac833a32f530fa53a7b0de438557b7e9f09bd55819f28bc0b6",
        "cb706f2bbc7f295c74639bb207425f0f7852c170cb7c76e5e19f6c6244770253",
        "4a9f2fbdcbde11c08a0a0128ebb04119a48163ee142d39747d4723e1a841e8cc",
        "75e8312daae6a7228d5a8767b34e07f5db1afcbbc80ed420d8dbff6a2f7914e0",
    }
)
PERSONAL_EMAIL = r"[A-Za-z0-9._+-]+@microsoft\.com"
SUBSCRIPTION_DISPLAY_NAME = r"ME-[A-Za-z]+MCAP[0-9]+-[A-Za-z0-9]+-[0-9]+"

# Tracked files that still carry such values. Keep this list minimal: every entry needs evidence that editing the
# file breaks a consumer, and an entry is removed as soon as the file is cleaned.
ALLOWED_FILES = {
    ".planning/phases/13-autonomous-ontology-discovery-and-fabric-synchronization/13-07-LIVE-RBAC.json": (
        "needs owner decision: bytes are sha256-hashed at scripts/validate_ontology_discovery_live.py:2571 and the "
        "digest is recorded at .planning/eval/ontology-discovery-shadow-2026-09-07.json:7299"
    ),
    ".planning/phases/13-autonomous-ontology-discovery-and-fabric-synchronization/13-22-PLAN.md": (
        "needs owner decision: plan bytes are sha256-hashed at src/ontology_discovery/maintenance_release.py:453-456 "
        "and compared to the attestation plan_manifest_digest at :458 (prefix 13, plans 1-22, :89-:96). No hash of it is "
        "recorded in the repository and the corpus check currently denies earlier, so cleaning it is likely safe"
    ),
    "graphify-out/.graphify_python": (
        "owner-accepted: path-only content (local interpreter path) in the generated Graphify index, which the "
        "project deliberately tracks so the index travels with each branch"
    ),
    "graphify-out/manifest.json": (
        "owner-accepted: Graphify keys its change tracker by absolute source path, so the home directory name is "
        "rewritten on every run; the index is tracked so it travels with each branch"
    ),
}
ALLOWED_PREFIXES: dict[str, str] = {}

GENERIC_HOME_NAMES = frozenset(
    {"john", "alice", "bob", "me", "u", "u2", "ux", "xxx", "you", "user", "runner", "example", "linuxbrew", "name"}
)
GENERIC_ACCOUNTS = frozenset(
    {"root", "user", "runner", "ubuntu", "vsts", "administrator", "admin", "vscode", "node", "docker", "github"}
)
# A home directory root, not a path segment such as ``app/home/cache``.
HOME_PATH = re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home)/([A-Za-z0-9._-]+)")
GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_KEYWORD = r"(tenant|subscription)[A-Za-z_-]*"
# A GUID bound to a tenant/subscription keyword (assignment, argument, prose, JSON) or inside a
# /subscriptions/ or /tenants/ resource path.
TENANT_SUBSCRIPTION_GUID = rf"{_KEYWORD}[\"'` :=(,/[]+{GUID}"
# The same binding when a YAML/JSON/HCL list or value is continued on following lines.
_MULTILINE_PREFILTER = rf"{_KEYWORD}[\"'`]?[[:space:]]*[:=][[:space:]]*[[(]?[[:space:]]*$"
_MULTILINE_BINDING = re.compile(
    rf"{_KEYWORD}[\"'`]?\s*[:=]\s*[\[(]?(?:\s|#[^\n]*|[\"',\-\[])*({GUID})", re.IGNORECASE
)
_FLAT_BINDING = re.compile(TENANT_SUBSCRIPTION_GUID, re.IGNORECASE)
_GUID_RE = re.compile(GUID)
# Exact, obviously fake GUIDs that existing tests use as fixtures.
_PLACEHOLDER_GUIDS = frozenset(
    {
        "12345678-1234-1234-1234-123456789012",
        "12345678-1234-1234-1234-123456789abc",
        "87654321-4321-4321-4321-210987654321",
        "abcdefab-1234-5678-90ab-abcdef123456",
        "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        "11111111-2222-3333-4444-555555555555",
        "11111111-2222-4333-8444-555555555555",
    }
)
_V4_PLACEHOLDER = re.compile(r"^00000000-0000-4000-8000-0{11}[0-9a-f]$", re.IGNORECASE)
_TEST_PATH = re.compile(r"(^|/)(tests?|e2e|__tests__|fixtures)/|\.(test|spec)\.[A-Za-z]+$")
_SCAN_EXCLUDES = (":(exclude)*.lock", ":(exclude)*package-lock.json")

Hit = tuple[str, int]


def is_synthetic_guid(value: str) -> bool:
    """A GUID with at most three distinct hex digits, or a known fake used by tests, is a placeholder."""
    lowered = value.lower()
    return (
        len(set(lowered.replace("-", ""))) <= 3
        or lowered in _PLACEHOLDER_GUIDS
        or bool(_V4_PLACEHOLDER.match(lowered))
    )


def is_allowed(path: str) -> bool:
    return path in ALLOWED_FILES or any(path.startswith(prefix) for prefix in ALLOWED_PREFIXES)


def is_test_path(path: str) -> bool:
    return bool(_TEST_PATH.search(path))


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _grep(pattern: str, *flags: str) -> list[tuple[str, int, str]]:
    result = _git("grep", "-I", "-n", "-i", "-E", "--no-color", *flags, "-e", pattern, "--", ".", *_SCAN_EXCLUDES)
    assert result.returncode in (0, 1), result.stderr
    hits = []
    for line in result.stdout.splitlines():
        path, number, text = line.split(":", 2)
        if not is_allowed(path):
            hits.append((path, int(number), text))
    return hits


def _fail_on(message: str, hits: list[Hit]) -> None:
    if hits:
        # Locations only: matched content must never be echoed into test output.
        locations = ", ".join(f"{path}:{number}" for path, number in sorted(set(hits))[:20])
        pytest.fail(f"{message}: {locations}", pytrace=False)


def _binding_hits(*, tests: bool) -> list[Hit]:
    hits: list[Hit] = []
    for path, number, text in _grep(TENANT_SUBSCRIPTION_GUID):
        if is_test_path(path) != tests:
            continue
        for match in _FLAT_BINDING.finditer(text):
            if not is_synthetic_guid(_GUID_RE.search(match.group(0)).group(0)):
                hits.append((path, number))
    prefilter = _git(
        "grep", "-I", "-l", "-i", "-E", "-e", _MULTILINE_PREFILTER, "--", ".", *_SCAN_EXCLUDES
    )
    for path in prefilter.stdout.splitlines():
        if is_allowed(path) or is_test_path(path) != tests:
            continue
        content = (REPO_ROOT / path).read_text(encoding="utf-8", errors="replace")
        for match in _MULTILINE_BINDING.finditer(content):
            if not is_synthetic_guid(match.group(2)):
                hits.append((path, content.count("\n", 0, match.start(2)) + 1))
    return hits


@pytest.fixture(scope="module", autouse=True)
def _require_git_checkout() -> None:
    if shutil.which("git") is None or _git("rev-parse", "--is-inside-work-tree").returncode != 0:
        if os.environ.get("CI"):
            pytest.fail("the identifying-values guard needs a git checkout in CI")
        pytest.skip("not a git checkout")


def test_known_tenant_and_subscription_ids_are_absent() -> None:
    hits: list[Hit] = []
    for path, number, text in _grep(GUID, "-o"):
        if hashlib.sha256(text.strip().lower().encode()).hexdigest() in KNOWN_ID_DIGESTS:
            hits.append((path, number))
    _fail_on("a previously committed tenant or subscription ID is back in the tree", hits)


def test_current_developer_account_name_is_absent() -> None:
    names = {getpass.getuser(), Path.home().name}
    names = {name.lower() for name in names if len(name) >= 4 and name.lower() not in GENERIC_ACCOUNTS}
    if not names:
        pytest.skip("no identifying local account name")
    hits = [(path, number) for path, number, _ in _grep("|".join(re.escape(name) for name in names), "-w")]
    _fail_on("the local account name appears in a tracked file; use ~ or <repo>", hits)


def test_personal_email_and_subscription_display_names_are_absent() -> None:
    hits = [(path, number) for path, number, _ in _grep(f"{PERSONAL_EMAIL}|{SUBSCRIPTION_DISPLAY_NAME}")]
    _fail_on("personal e-mail address or subscription display name found; use a placeholder", hits)


def test_home_directory_paths_do_not_embed_a_user_name() -> None:
    hits: list[Hit] = []
    for path, number, text in _grep(r"(^|[^A-Za-z0-9_.-])/(Users|home)/[A-Za-z0-9._<$-]+"):
        for match in HOME_PATH.finditer(text):
            name = match.group(1)
            if name.strip(".") and name.lower() not in GENERIC_HOME_NAMES:
                hits.append((path, number))
    _fail_on("home path with a user name found; use ~ or <repo>", hits)


def test_no_tenant_or_subscription_guid_literals_outside_tests() -> None:
    _fail_on(
        "tenant or subscription GUID literal outside tests; read it from configuration "
        "or use <TENANT_ID>/<SUBSCRIPTION_ID>",
        _binding_hits(tests=False),
    )


def test_tests_only_use_synthetic_tenant_and_subscription_guids() -> None:
    _fail_on("test tenant or subscription GUID is not synthetic", _binding_hits(tests=True))


def test_allowlisted_files_exist() -> None:
    tracked = set(_git("ls-files", "-z").stdout.split("\0"))
    missing = sorted(path for path in ALLOWED_FILES if path not in tracked)
    assert not missing, f"stale allowlist entries; remove them: {missing}"


_REALISTIC = "3f2c9a1e-5b7d-4c80-9e12-a1b2c3d4e5f6"  # random, not a real tenant or subscription


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("00000000-0000-0000-0000-000000000001", True),
        ("00000000-0000-0000-0000-0000000000a1", True),
        ("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", True),
        ("00000000-0000-4000-8000-000000000002", True),
        (_REALISTIC, False),
        # Sharing a placeholder-looking prefix is not enough.
        ("12345678-9abc-4def-8123-456789abcdef", False),
    ],
)
def test_synthetic_guid_classification(value: str, expected: bool) -> None:
    assert is_synthetic_guid(value) is expected


@pytest.mark.parametrize(
    "text",
    [
        f'tenant_id = "{_REALISTIC}"',
        f"subscription: {_REALISTIC}",
        f'"subscriptions": ["{_REALISTIC}"]',
        f"/subscriptions/{_REALISTIC}/resourceGroups/rg",
        f"AZURE_TENANT_ID={_REALISTIC}",
        f"az account set --subscription {_REALISTIC}",
        f"corrected tenant `{_REALISTIC}`",
    ],
)
def test_tenant_subscription_pattern_matches_common_forms(text: str) -> None:
    assert _FLAT_BINDING.search(text)


def test_multiline_binding_matches_continued_lists() -> None:
    yaml_list = f"subscriptions:\n  # pinned\n  - \"{_REALISTIC}\"\n"
    assert _MULTILINE_BINDING.search(yaml_list)
    json_list = f'"tenant_id": [\n  "{_REALISTIC}"\n]'
    assert _MULTILINE_BINDING.search(json_list)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cd " + "/Users" + "/someone/work", True),
        ("`" + "/home" + "/someone/.cache`", True),
        ("C:" + "/Users" + "/someone/AppData", True),
        ("app" + "/home" + "/cache and mount/home/data", False),
    ],
)
def test_home_path_pattern_matches_roots_only(text: str, expected: bool) -> None:
    assert bool(HOME_PATH.search(text)) is expected
