#!/usr/bin/env python3
"""Exact offline and live parity gate for the Operations specialist contract.

The committed manifest (``src/operations/specialists.v1.json``) is the single
source of truth for the twelve reviewed specialists. This script proves that
every other authority still agrees with it:

* ``--offline`` compares the manifest against the Python runtime projections,
  the governed Operations MCP catalog, the Azure MCP grants, the API/UI
  catalog projection, the Terraform/Container Apps projection, and the
  packaged artifact layout. It needs no credentials and no network.
* ``--live`` additionally reads the deployed Foundry agent versions and the
  ``tools/list`` catalogs of the Operations and Azure MCP servers, and fails
  on any extra grant, missing grant, grant naming a tool that does not exist
  live, or mutation-capable grant.

Live mode is **read-only**. When the live services are not configured it
reports an explicit ``blocked`` outcome with exit code 3 -- never a pass --
so a promotion cannot be justified by an unverifiable gate. A matching
configuration also remains blocked until caller-specific authorization can
be verified; the deployment principal's catalog is not that proof.

Exit codes:
    0  pass
    1  fail
    3  blocked (live gate not configured; offline parity still runnable)

Output is a single JSON document containing only specialist IDs, tool names,
server labels, statuses, and counts. No credential, token, endpoint secret, or
tool argument is ever read into the report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = str(REPO_ROOT / "src")
# Put src/ at the FRONT of sys.path so the repo's own packages win. The
# installed `openai-agents` distribution also provides a top-level `agents`
# package, and site-packages is searched before any .pth-appended entry, so a
# plain "append if missing" would silently resolve `agents.operations` to the
# third-party package. Remove any existing entry first, exactly as
# tests/conftest.py does.
while SRC_ROOT in sys.path:
    sys.path.remove(SRC_ROOT)
sys.path.insert(0, SRC_ROOT)

from operations import specialist_manifest as manifest_module
from operations.autonomous_investigation import AGENTS, agent_catalog
from operations.foundry_agent import SPECIALIST_IDS, specialist_catalog
from operations.mcp_server import (
    REVIEWED_TOOLS,
    reviewed_tools_for_specialist,
)
from operations.specialist_manifest import (
    LOCKED_SPECIALIST_IDS,
    load_specialist_manifest,
)
from operations.tools import TOOL_REGISTRY

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_BLOCKED = 3

PACKAGED_MANIFEST_PATH = "operations/specialists.v1.json"
CONTAINER_MANIFEST_PATH = "/app/src/operations/specialists.v1.json"

OPERATIONS_SERVER_LABEL = "operations-mcp"
AZURE_SERVER_LABEL = "azure-mcp"

# Credential-bearing variables are only ever tested for presence. Their values
# are never read into the report, logged, or echoed.
#
# MCP_APIM_AUDIENCE is required, not defaulted: the Foundry data plane and the
# APIM MCP gateway are different services with different audiences, and
# reusing one service's access token against the other both leaks a credential
# across a trust boundary and produces meaningless 401s that look like parity
# failures. FOUNDRY_CANDIDATE_MAPPING is required because the live gate
# validates exact, pinned provider version IDs -- there is no defensible
# "just check the newest one" fallback.
LIVE_REQUIRED_ENV = (
    "FOUNDRY_PROJECT_ENDPOINT",
    "AZURE_TENANT_ID",
    "AZURE_CLIENT_ID",
    "AZURE_CLIENT_SECRET",
    "OPERATIONS_MCP_SERVER_URL",
    "AZURE_MCP_SERVER_URL",
    "FOUNDRY_OPERATIONS_MCP_CONNECTION_ID",
    "FOUNDRY_AZURE_MCP_CONNECTION_ID",
    "MCP_APIM_AUDIENCE",
    "FOUNDRY_CANDIDATE_MAPPING",
)

# Foundry's own data-plane audience. Overridable for sovereign clouds, but it
# is never used for the APIM MCP endpoints.
DEFAULT_FOUNDRY_AUDIENCE = "https://ai.azure.com"

# Service labels used in failure records. These are controlled constants, not
# URLs -- a report never carries an endpoint, token, or header.
FOUNDRY_SERVICE = "foundry"

# Restates the manifest loader's read-only contract so a *live* catalog can be
# screened before any grant is accepted, plus the mutating azmcp verb suffixes
# the loader's pinned read-only allowlist already excludes. Markers are
# deliberately suffix-anchored where a bare word would false-positive on a
# read tool (e.g. arm_get_deployment_status is a read).
MUTATION_MARKERS = (
    "approve",
    "create",
    "delete",
    "execute",
    "mutation",
    "patch_apply",
    "restart",
    "update",
    "write",
    "whatif",
    "_apply",
    "_send",
    "_set",
    "_start",
    "_stop",
)
READ_ONLY_EXECUTE_TOOLS = frozenset({"arm_execute_query"})

HTTP_TIMEOUT_SECONDS = 20

PROJECT_CONNECTION_ID_PATTERN = re.compile(
    r"^/subscriptions/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"/resourcegroups/[^/?#]+/providers/microsoft\.cognitiveservices"
    r"/accounts/[^/?#]+/projects/[^/?#]+/connections/[^/?#]+$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def is_mutation_capable(tool: str) -> bool:
    """Return whether a tool name reads as mutation-capable."""

    normalized = tool.casefold()
    if normalized in READ_ONLY_EXECUTE_TOOLS:
        return False
    return any(marker in normalized for marker in MUTATION_MARKERS)


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def _check(name: str, failures: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "name": name,
        "status": "pass" if not failures else "fail",
        "failures": failures,
    }


def _failure(kind: str, **fields: Any) -> dict[str, Any]:
    return {"kind": kind, **fields}


def compare_grants(
    *,
    specialist_id: str,
    server: str,
    expected: tuple[str, ...] | list[str],
    granted: tuple[str, ...] | list[str],
    live_catalog: tuple[str, ...] | list[str],
) -> list[dict[str, Any]]:
    """Compare one specialist's effective grants against the reviewed set.

    Fails on a grant the manifest does not authorize, a manifest grant that is
    absent from the deployment, a grant naming a tool the live server does not
    publish, and any mutation-capable tool in either set. A mismatch never
    widens to the broader set -- it is reported and the promotion is held.
    """

    expected_set = set(expected)
    granted_set = set(granted)
    live_set = set(live_catalog)
    failures: list[dict[str, Any]] = []

    extra = sorted(granted_set - expected_set)
    if extra:
        failures.append(
            _failure("extra_grant", specialist=specialist_id, server=server, tools=extra)
        )

    missing = sorted(expected_set - granted_set)
    if missing:
        failures.append(
            _failure(
                "missing_grant", specialist=specialist_id, server=server, tools=missing
            )
        )

    nonexistent = sorted((expected_set | granted_set) - live_set)
    if nonexistent:
        failures.append(
            _failure(
                "nonexistent_live_tool",
                specialist=specialist_id,
                server=server,
                tools=nonexistent,
            )
        )

    mutating = sorted(
        tool for tool in expected_set | granted_set if is_mutation_capable(tool)
    )
    if mutating:
        failures.append(
            _failure(
                "mutation_capable_grant",
                specialist=specialist_id,
                server=server,
                tools=mutating,
            )
        )

    return failures


# ---------------------------------------------------------------------------
# Offline checks
# ---------------------------------------------------------------------------


def _check_runtime_projection(manifest) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []

    if manifest.specialist_ids != LOCKED_SPECIALIST_IDS:
        failures.append(_failure("locked_portfolio_mismatch"))
    if SPECIALIST_IDS != LOCKED_SPECIALIST_IDS:
        failures.append(_failure("foundry_specialist_ids_mismatch"))

    expected = {item["id"]: item for item in manifest.runtime_projection()}
    actual = {agent.id: agent.to_dict() for agent in AGENTS}
    if actual != expected:
        failures.append(
            _failure(
                "runtime_projection_mismatch",
                specialists=sorted(
                    specialist_id
                    for specialist_id in set(expected) | set(actual)
                    if expected.get(specialist_id) != actual.get(specialist_id)
                ),
            )
        )
    return _check("runtime_projection", failures)


def _check_operations_grants(manifest) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []

    if set(REVIEWED_TOOLS) != set(TOOL_REGISTRY):
        failures.append(_failure("reviewed_catalog_registry_mismatch"))

    for specialist_id, expected in manifest.operations_mcp_grants().items():
        failures.extend(
            compare_grants(
                specialist_id=specialist_id,
                server=OPERATIONS_SERVER_LABEL,
                expected=expected,
                granted=reviewed_tools_for_specialist(specialist_id),
                live_catalog=tuple(TOOL_REGISTRY),
            )
        )
    return _check("operations_mcp_grants", failures)


def _check_azure_grants(manifest) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []

    for specialist_id, expected in manifest.azure_mcp_grants().items():
        mutating = sorted(tool for tool in expected if is_mutation_capable(tool))
        if mutating:
            failures.append(
                _failure(
                    "mutation_capable_grant",
                    specialist=specialist_id,
                    server=AZURE_SERVER_LABEL,
                    tools=mutating,
                )
            )
    return _check("azure_mcp_grants", failures)


def _check_api_catalog(manifest) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    expected = {item["id"]: item for item in manifest.catalog_projection()}

    runtime = {
        specialist_id: {
            key: value
            for key, value in entry.items()
            if key in {"id", "display_name", "purpose", "ui_metadata", "page_mappings"}
        }
        for specialist_id, entry in (
            (item["id"], item) for item in agent_catalog()
        )
    }
    if runtime != expected:
        failures.append(_failure("api_catalog_mismatch"))

    foundry_ids = {item["id"] for item in specialist_catalog()}
    if foundry_ids != set(LOCKED_SPECIALIST_IDS):
        failures.append(_failure("foundry_catalog_mismatch"))

    pages = manifest.page_mapping_projection()
    unmapped = sorted(
        specialist.id
        for specialist in manifest.specialists
        if not any(specialist.id in candidates for candidates in pages.values())
    )
    if unmapped:
        failures.append(_failure("unmapped_specialist", specialists=unmapped))
    return _check("api_catalog_and_page_mappings", failures)


def _terraform_registry_keys(foundry_tf: str) -> set[str]:
    start = foundry_tf.index("  foundry_tool_registry = {")
    block = foundry_tf[start : foundry_tf.index("\n  }\n", start)]
    return set(
        re.findall(
            r"^\s{4}([a-z][a-z0-9_-]*)\s*=\s*\{\s*server\s*=", block, flags=re.MULTILINE
        )
    )


def _check_terraform_projection(manifest) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    foundry_tf = _read("infra/terraform/foundry.tf")
    container_app = _read("infra/terraform/container_apps.tf")
    container_tf = container_app + "\n" + _read("infra/terraform/deployment_bindings.tf")
    variables_tf = _read("infra/terraform/variables.tf")

    if "jsondecode(file(local.specialist_manifest_path))" not in foundry_tf:
        failures.append(_failure("terraform_does_not_decode_manifest"))

    tool_names = {
        tool
        for specialist in manifest.specialists
        for tool in (*specialist.operations_mcp_tools, *specialist.azure_mcp_tools)
    }
    restated = sorted(tool for tool in tool_names if f'"{tool}"' in foundry_tf)
    if restated:
        failures.append(_failure("terraform_restates_grants", tools=restated))

    registry = _terraform_registry_keys(foundry_tf)
    if registry != tool_names:
        failures.append(
            _failure(
                "terraform_registry_mismatch",
                tools=sorted(registry.symmetric_difference(tool_names)),
            )
        )

    for local_name in (
        "foundry_specialist_agent_names",
        "foundry_specialist_agent_versions",
        "foundry_specialist_deployment",
        "foundry_specialist_role_prompts",
    ):
        if f"  {local_name} = {{" not in foundry_tf:
            failures.append(_failure("terraform_missing_projection", tools=[local_name]))

    if "local.foundry_specialist_activation" not in container_tf:
        failures.append(_failure("container_apps_not_manifest_derived"))
    if "AIOPS_SPECIALIST_MANIFEST_DIGEST" not in container_tf:
        failures.append(_failure("container_apps_missing_manifest_digest"))
    if (
        "for_each = local.api_bootstrap_environment_names" not in container_app
        or "value = local.api_bootstrap_environment[env.value]" not in container_app
        or "local.api_snapshot_specialists_match" not in container_app
    ):
        failures.append(_failure("container_apps_specialist_binding_unverified"))
    hardcoded = sorted(
        specialist.id
        for specialist in manifest.specialists
        if f'"FOUNDRY_{specialist.id.upper()}_AGENT_NAME"' in container_tf
    )
    if hardcoded:
        failures.append(
            _failure("container_apps_hardcodes_specialist", specialists=hardcoded)
        )

    # Legacy compatibility window: the previous eight-specialist input must
    # still be accepted so existing tfvars plan and the prior revision stays
    # selectable for rollback.
    if 'variable "foundry_specialists"' not in variables_tf:
        failures.append(_failure("legacy_specialist_input_removed"))
    if "FOUNDRY_SPECIALISTS_LEGACY_JSON" not in container_tf:
        failures.append(_failure("legacy_rollback_metadata_removed"))
    return _check("terraform_projection", failures)


MODEL_CONTRACT_DIVERGENCE = "acknowledged_deployment_name_distinct_from_contract_model"
DEPLOYMENT_MODEL_SOURCE = "var.foundry_model_name"


# Staged rollout controls (Plan 11-12 Task 2). The canonical OrchestrationService
# is introduced compatibility -> shadow -> canary -> default and can be reversed
# to the prior revision/mode without rewriting threads or ledgers. The offline
# gate proves the Terraform seam and the operator runbook agree on every stage,
# the automatic hold, and the separately reviewed legacy-retirement condition.
ROLLOUT_MODES = ("compatibility", "shadow", "canary", "default")


def _check_rollout_controls() -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    container_app = _read("infra/terraform/container_apps.tf")
    container_tf = container_app + "\n" + _read("infra/terraform/deployment_bindings.tf")
    variables_source = container_tf + "\n" + _read("infra/terraform/variables.tf")

    # A single reviewed variable selects the rollout stage, constrained to the
    # four modes; a big-bang cutover is unrepresentable.
    if 'variable "copilot_rollout_mode"' not in variables_source:
        failures.append(_failure("rollout_mode_variable_missing"))
    else:
        for mode in ROLLOUT_MODES:
            if f'"{mode}"' not in variables_source:
                failures.append(_failure("rollout_mode_absent", mode=mode))

    # The mode and its bounded canary traffic reach the running revision as
    # environment, and a rollback fallback mode is retained.
    for token in (
        "AIOPS_COPILOT_ROLLOUT_MODE",
        "AIOPS_COPILOT_CANARY_PERCENTAGE",
        "AIOPS_COPILOT_ROLLBACK_MODE",
    ):
        if token not in container_tf:
            failures.append(_failure("rollout_env_missing", token=token))

    if 'variable "copilot_canary_percentage"' not in variables_source:
        failures.append(_failure("canary_percentage_variable_missing"))

    # Legacy page-anchored planners must remain selectable for rollback
    # throughout Phase 11; this plan never deletes them.
    if '"deterministic"' not in variables_source:
        failures.append(_failure("legacy_deterministic_mode_removed"))

    # The operator runbook must document every stage, the automatic hold, the
    # deterministic rollback, and the separately reviewed retirement gate.
    try:
        runbook = _read("docs/runbooks/copilot-orchestration-rollout.md")
    except FileNotFoundError:
        failures.append(_failure("rollout_runbook_missing"))
        runbook = ""
    runbook_lower = runbook.lower()
    for stage in ROLLOUT_MODES:
        if stage not in runbook_lower:
            failures.append(_failure("runbook_missing_stage", stage=stage))
    for token in ("hold", "rollback", "30", "shadow", "canary"):
        if token not in runbook_lower:
            failures.append(_failure("runbook_missing_procedure", token=token))
    if "zero" not in runbook_lower or "v1" not in runbook_lower:
        failures.append(_failure("runbook_missing_retirement_gate"))

    return _check("rollout_controls", failures)


def contract_models(manifest) -> list[str]:
    """Return the distinct model names the manifest declares."""

    return sorted({specialist.foundry.model for specialist in manifest.specialists})


def _check_model_contract(manifest) -> dict[str, Any]:
    """Validate the acknowledged contract-model / deployment-name distinction.

    The manifest's ``foundry.model`` is a *contract* declaration; the value an
    agent is actually deployed against is the Azure model DEPLOYMENT name
    (``var.foundry_model_name``). Forcing them equal would point every agent at
    a deployment that does not exist, so the divergence is deliberate -- but it
    must be an explicitly validated and reported distinction, not an unchecked
    field that merely looks like it is being verified.
    """

    failures: list[dict[str, Any]] = []
    foundry_tf = _read("infra/terraform/foundry.tf")

    models = contract_models(manifest)
    if len(models) != 1:
        # More than one contract model means "the contract model" is not a
        # single reviewable fact and the divergence cannot be acknowledged.
        failures.append(_failure("contract_model_not_singular", tools=models))

    # The projection must carry BOTH, so neither can be silently dropped.
    if not re.search(
        r"^\s*contract_model\s*=\s*specialist\.foundry\.model\s*$",
        foundry_tf,
        flags=re.MULTILINE,
    ):
        failures.append(_failure("contract_model_not_projected"))
    if not re.search(
        r"^\s*model\s*=\s*var\.foundry_model_name\s*$", foundry_tf, flags=re.MULTILINE
    ):
        failures.append(_failure("deployment_model_not_variable_derived"))

    # The live gate is what actually proves the deployed model; wire it or the
    # distinction is unverifiable end to end.
    if "FOUNDRY_MODEL_DEPLOYMENT_NAME" not in foundry_tf:
        failures.append(_failure("deployment_model_not_passed_to_live_gate"))

    return _check("model_contract", failures)


def _check_package_contents() -> dict[str, Any]:
    failures: list[dict[str, Any]] = []

    loader_path = Path(manifest_module.__file__).with_name("specialists.v1.json")
    if not loader_path.exists():
        failures.append(_failure("loader_manifest_missing"))
    elif not loader_path.as_posix().endswith(PACKAGED_MANIFEST_PATH):
        failures.append(_failure("loader_manifest_path_unstable"))

    wheel = tomllib.loads(_read("pyproject.toml"))["tool"]["hatch"]["build"]["targets"][
        "wheel"
    ]
    if "src/operations" not in wheel.get("packages", []):
        failures.append(_failure("wheel_missing_operations_package"))
    if (
        wheel.get("force-include", {}).get("src/operations/specialists.v1.json")
        != PACKAGED_MANIFEST_PATH
    ):
        failures.append(_failure("wheel_manifest_path_not_pinned"))

    dockerfile = _read("Dockerfile")
    if CONTAINER_MANIFEST_PATH not in dockerfile:
        failures.append(_failure("container_manifest_not_verified"))
    return _check("package_contents", failures)


def run_offline() -> dict[str, Any]:
    """Run every credential-free parity check against the committed manifest."""

    manifest = load_specialist_manifest()
    checks = [
        _check_runtime_projection(manifest),
        _check_operations_grants(manifest),
        _check_azure_grants(manifest),
        _check_api_catalog(manifest),
        _check_terraform_projection(manifest),
        _check_model_contract(manifest),
        _check_package_contents(),
        _check_rollout_controls(),
    ]
    failures = [failure for check in checks for failure in check["failures"]]
    models = contract_models(manifest)
    return {
        "mode": "offline",
        "status": "pass" if not failures else "fail",
        "contract_version": manifest.contract_version,
        "runtime_contract_version": manifest.runtime_contract_version,
        "specialist_count": len(manifest.specialists),
        "specialists": list(manifest.specialist_ids),
        # The contract model and the Azure model DEPLOYMENT name are
        # deliberately different things. Reporting both, side by side, is what
        # keeps that an acknowledged distinction rather than hidden drift.
        "model_contract": {
            "contract_model": models[0] if len(models) == 1 else None,
            "contract_models": models,
            "deployment_model_source": DEPLOYMENT_MODEL_SOURCE,
            "divergence": MODEL_CONTRACT_DIVERGENCE,
        },
        "checks": checks,
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# Live checks (read-only)
# ---------------------------------------------------------------------------


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str]) -> Any:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        body = response.read()
        if not body and "id" not in payload:
            return None
        return json.loads(body.decode("utf-8"))


def _get_json(url: str, headers: dict[str, str]) -> Any:
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _access_token(env: dict[str, str], *, scope: str) -> str:
    """Acquire a token for one explicit audience."""

    data = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": env["AZURE_CLIENT_ID"],
            "client_secret": env["AZURE_CLIENT_SECRET"],
            "scope": scope,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"https://login.microsoftonline.com/{env['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))["access_token"]


def _mcp_result(payload: Any, request_id: int) -> dict[str, Any]:
    if (
        not isinstance(payload, dict)
        or payload.get("jsonrpc") != "2.0"
        or type(payload.get("id")) is not type(request_id)
        or payload.get("id") != request_id
        or "error" in payload
        or not isinstance(payload.get("result"), dict)
    ):
        raise ValueError("MCP service returned an invalid response")
    return payload["result"]


def _verify_direct_azure_gateway_denial(
    url: str, token: str
) -> tuple[bool, list[dict[str, Any]]]:
    """Verify that the deployment caller cannot bypass request mediation."""

    try:
        _post_json(
            url,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            {"Authorization": "Bearer " + token},
        )
    except urllib.error.HTTPError as error:
        if error.code in {401, 403}:
            return True, []
        return False, [
            _failure(
                "direct_gateway_denial_unexpected_status",
                server=AZURE_SERVER_LABEL,
                status=error.code,
            )
        ]
    except (urllib.error.URLError, OSError, ValueError) as error:
        failure = _live_failure(error, service=AZURE_SERVER_LABEL)
        failure["kind"] = "direct_gateway_denial_unverified"
        return False, [failure]
    return False, [_failure("direct_gateway_call_allowed", server=AZURE_SERVER_LABEL)]


def _bridge_needs_initialization(error: urllib.error.HTTPError) -> bool:
    if error.code != 503:
        return False
    try:
        body = json.loads(error.read(4096))
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(body, dict) and body.get("error") == (
        "bridge error: Azure MCP child is not initialized; client must reinitialize"
    )


def _live_tool_catalog(url: str, token: str) -> tuple[str, ...]:
    headers = {"Authorization": "Bearer " + token}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    try:
        payload = _post_json(url, request, headers)
    except urllib.error.HTTPError as error:
        if not _bridge_needs_initialization(error):
            raise
        initialized = _post_json(
            url,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "aiops-specialist-parity", "version": "1"},
                },
            },
            headers,
        )
        protocol = _mcp_result(initialized, 2).get("protocolVersion")
        if not isinstance(protocol, str) or protocol not in {
            "2024-11-05", "2025-03-26", "2025-06-18",
        }:
            raise ValueError("MCP service negotiated an unsupported protocol")
        notification = _post_json(
            url,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers,
        )
        if notification is not None:
            raise ValueError("MCP initialization notification returned a response")
        payload = _post_json(url, request, headers)

    names: list[str] = []
    seen_names: set[str] = set()
    seen_cursors: set[str] = set()
    for page in range(100):
        result = _mcp_result(payload, 1)
        tools = result.get("tools")
        if not isinstance(tools, list) or any(
            not isinstance(tool, dict) for tool in tools
        ):
            raise ValueError("MCP service returned an invalid tool catalog")
        for tool in tools:
            name = tool.get("name")
            if not isinstance(name, str) or not name or name in seen_names:
                raise ValueError("MCP service returned an invalid or duplicate tool name")
            names.append(name)
            seen_names.add(name)
        cursor = result.get("nextCursor")
        if cursor is None:
            return tuple(names)
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise ValueError("MCP service returned an invalid catalog cursor")
        if page == 99:
            raise ValueError("MCP tool catalog exceeds the page limit")
        seen_cursors.add(cursor)
        payload = _post_json(
            url,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"cursor": cursor}},
            headers,
        )
    raise ValueError("MCP tool catalog exceeds the page limit")


def _deployed_agent_name(specialist, env: dict[str, str]) -> str:
    override = env.get(f"FOUNDRY_{specialist.id.upper()}_AGENT_NAME", "").strip()
    if override:
        return override
    prefix = env.get("FOUNDRY_AGENT_NAME_PREFIX", "aiops-")
    suffix = env.get("FOUNDRY_AGENT_NAME_SUFFIX", "-agent")
    return f"{prefix}{specialist.foundry.name}{suffix}"


def _connection_matches(actual: Any, expected: str, *, allow_name: bool) -> bool:
    if not isinstance(actual, str) or not actual.strip():
        return False
    actual = actual.strip().rstrip("/").casefold()
    expected = expected.strip().rstrip("/").casefold()
    if not PROJECT_CONNECTION_ID_PATTERN.fullmatch(expected):
        return False
    if actual == expected:
        return True
    return allow_name and "/" not in actual and actual == expected.rsplit("/", 1)[-1]


def _agent_allowed_tools(
    definition: Any,
    *,
    specialist_id: str,
    server_urls: dict[str, str],
    connections: dict[str, str],
    search_connection: str,
    search_index: str,
) -> tuple[dict[str, tuple[str, ...]], list[dict[str, Any]]]:
    granted: dict[str, tuple[str, ...]] = {
        OPERATIONS_SERVER_LABEL: (),
        AZURE_SERVER_LABEL: (),
    }
    failures: list[dict[str, Any]] = []
    if not isinstance(definition, dict):
        return granted, [_failure("malformed_agent_definition", specialist=specialist_id)]
    if specialist_id == "executive_summary" and definition.get("kind") != "prompt":
        return granted, [_failure("malformed_agent_definition", specialist=specialist_id)]
    tools = definition.get("tools", [])
    if not isinstance(tools, list) or (
        specialist_id == "executive_summary" and "tools" not in definition
    ):
        return granted, [_failure("malformed_agent_tools", specialist=specialist_id)]

    seen_servers: set[str] = set()
    search_seen = False
    for tool in tools:
        if not isinstance(tool, dict):
            failures.append(_failure("malformed_agent_tool", specialist=specialist_id))
            continue
        if tool.get("type") == "azure_ai_search":
            if specialist_id == "executive_summary" or search_seen or not search_connection:
                failures.append(
                    _failure("unexpected_agent_tool", specialist=specialist_id)
                )
            else:
                search = tool.get("azure_ai_search")
                indexes = search.get("indexes") if isinstance(search, dict) else None
                if (
                    not isinstance(indexes, list)
                    or len(indexes) != 1
                    or not isinstance(indexes[0], dict)
                    or set(indexes[0]) != {"project_connection_id", "index_name", "query_type"}
                    or not _connection_matches(
                        indexes[0].get("project_connection_id"),
                        search_connection,
                        allow_name=False,
                    )
                    or indexes[0].get("index_name") != search_index
                    or indexes[0].get("query_type") != "vector_semantic_hybrid"
                ):
                    failures.append(
                        _failure("azure_ai_search_mismatch", specialist=specialist_id)
                    )
            search_seen = True
            continue
        if tool.get("type") != "mcp":
            failures.append(_failure("unexpected_agent_tool", specialist=specialist_id))
            continue

        label = tool.get("server_label")
        if not isinstance(label, str) or label not in granted:
            failures.append(_failure("unexpected_mcp_server", specialist=specialist_id))
            continue
        if label in seen_servers:
            failures.append(
                _failure("duplicate_mcp_server", specialist=specialist_id, server=label)
            )
            continue
        seen_servers.add(label)

        server_url = tool.get("server_url")
        if (
            not isinstance(server_url, str)
            or server_url.strip().rstrip("/") != server_urls[label].strip().rstrip("/")
        ):
            failures.append(
                _failure("mcp_server_url_mismatch", specialist=specialist_id, server=label)
            )
        if not _connection_matches(
            tool.get("project_connection_id"), connections[label], allow_name=True
        ):
            failures.append(
                _failure("project_connection_mismatch", specialist=specialist_id, server=label)
            )
        if tool.get("require_approval") != "never":
            failures.append(
                _failure("mcp_approval_policy_mismatch", specialist=specialist_id, server=label)
            )

        allowed_tools = tool.get("allowed_tools")
        if isinstance(allowed_tools, dict):
            allowed_tools = (
                allowed_tools["tool_names"]
                if set(allowed_tools) == {"tool_names"}
                else None
            )
        if (
            not isinstance(allowed_tools, list)
            or not allowed_tools
            or any(
                not isinstance(name, str) or not name or name != name.strip()
                for name in allowed_tools
            )
            or len(allowed_tools) != len(set(allowed_tools))
        ):
            failures.append(
                _failure("malformed_mcp_grants", specialist=specialist_id, server=label)
            )
            continue
        granted[label] = tuple(allowed_tools)
    if search_connection and specialist_id != "executive_summary" and not search_seen:
        failures.append(_failure("missing_azure_ai_search_tool", specialist=specialist_id))
    return granted, failures


def _coordinator_tool_failures(definition: Any) -> list[dict[str, Any]]:
    if not isinstance(definition, dict):
        return [_failure("malformed_agent_definition", specialist="operations_copilot")]
    tools = definition.get("tools", [])
    if not isinstance(tools, list) or tools:
        return [_failure("coordinator_tool_boundary_violation", specialist="operations_copilot")]
    return []


def _secure_service_urls(env: dict[str, str]) -> list[dict[str, Any]]:
    """Reject credential-bearing requests to non-HTTPS service URLs."""

    failures: list[dict[str, Any]] = []
    for variable, service in (
        ("FOUNDRY_PROJECT_ENDPOINT", FOUNDRY_SERVICE),
        ("OPERATIONS_MCP_SERVER_URL", OPERATIONS_SERVER_LABEL),
        ("AZURE_MCP_SERVER_URL", AZURE_SERVER_LABEL),
    ):
        parsed = urllib.parse.urlsplit(env[variable])
        if parsed.scheme.casefold() != "https" or not parsed.netloc:
            failures.append(_failure("insecure_service_url", service=service))
    return failures


def _connection_configuration_failures(env: dict[str, str]) -> list[dict[str, Any]]:
    connections = {
        OPERATIONS_SERVER_LABEL: env["FOUNDRY_OPERATIONS_MCP_CONNECTION_ID"].strip(),
        AZURE_SERVER_LABEL: env["FOUNDRY_AZURE_MCP_CONNECTION_ID"].strip(),
    }
    search_connection = env.get("FOUNDRY_AI_SEARCH_CONNECTION_ID", "").strip()
    search_index = env.get("FOUNDRY_AI_SEARCH_INDEX_NAME", "").strip()
    failures: list[dict[str, Any]] = []
    if bool(search_connection) != bool(search_index):
        failures.append(_failure("invalid_search_configuration", service=FOUNDRY_SERVICE))
    if search_connection:
        connections["azure-ai-search"] = search_connection

    valid_ids: list[str] = []
    for server, connection in connections.items():
        if not PROJECT_CONNECTION_ID_PATTERN.fullmatch(connection.rstrip("/")):
            failures.append(_failure("invalid_expected_connection", server=server))
        else:
            valid_ids.append(connection.rstrip("/").casefold())
    parents = {connection.rsplit("/connections/", 1)[0] for connection in valid_ids}
    names = [connection.rsplit("/", 1)[-1] for connection in valid_ids]
    if len(parents) > 1 or len(names) != len(set(names)):
        failures.append(_failure("ambiguous_expected_connections", service=FOUNDRY_SERVICE))
    return failures


def _oauth_scope(audience: str) -> str:
    """Normalize an Entra audience into a client-credentials scope."""

    audience = audience.strip().rstrip("/")
    return audience if audience.endswith("/.default") else f"{audience}/.default"


def _live_failure(error: Exception, *, service: str) -> dict[str, Any]:
    """Return a controlled failure for a configured live-service error."""

    if isinstance(error, urllib.error.HTTPError):
        kind = (
            "live_auth_rejected"
            if error.code in {401, 403}
            else "live_service_error"
        )
        return _failure(
            kind,
            service=service,
            status=error.code,
            error_type=type(error).__name__,
        )
    return _failure(
        "live_service_error",
        service=service,
        status=0,
        error_type=type(error).__name__,
    )


def _candidate_mapping(
    path: str,
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """Load exact provider IDs emitted by the candidate rollout."""

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    agents = payload.get("agents")
    if not isinstance(agents, dict):
        raise TypeError("candidate mapping has no agents map")

    result: dict[str, dict[str, str]] = {}
    for specialist_id, entry in agents.items():
        if not isinstance(specialist_id, str) or not isinstance(entry, dict):
            raise TypeError("candidate mapping entry is malformed")
        agent_name = entry.get("agent_name")
        provider_version_id = entry.get("provider_version_id")
        if not isinstance(agent_name, str) or not agent_name.strip():
            raise ValueError("candidate mapping has no agent name")
        if not isinstance(provider_version_id, str) or not _is_provider_version(
            provider_version_id.strip()
        ):
            raise ValueError("candidate mapping has an invalid provider version id")
        result[specialist_id] = {
            "agent_name": agent_name.strip(),
            "provider_version_id": provider_version_id.strip(),
        }
    coordinator = payload.get("coordinator")
    if not isinstance(coordinator, dict):
        raise TypeError("candidate mapping has no coordinator")
    coordinator_name = coordinator.get("agent_name")
    coordinator_version = coordinator.get("provider_version_id")
    if not isinstance(coordinator_name, str) or not coordinator_name.strip():
        raise ValueError("candidate coordinator has no agent name")
    if not isinstance(coordinator_version, str) or not _is_provider_version(
        coordinator_version.strip()
    ):
        raise ValueError("candidate coordinator has an invalid provider version id")
    return result, {
        "agent_name": coordinator_name.strip(),
        "provider_version_id": coordinator_version.strip(),
    }


def _is_provider_version(value: str) -> bool:
    return value.casefold() != "latest" and bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", value)
    )


def _entry_provider_version_id(
    entry: dict[str, Any], *, agent_name: str = ""
) -> str:
    """Extract the immutable provider version identifier from a live entry."""

    if agent_name and "name" in entry and entry["name"] != agent_name:
        return ""
    for key in (
        "version",
        "agentVersion",
        "agent_version",
        "versionId",
        "version_id",
        "id",
    ):
        value = entry.get(key)
        if not isinstance(value, str):
            continue
        normalized = value.strip()
        if key == "id" and "/" not in normalized:
            continue
        if "/" in normalized:
            path = "/" + normalized.strip("/")
            marker = f"/agents/{agent_name}/versions/" if agent_name else "/versions/"
            if marker not in path:
                continue
            normalized = path.rsplit(marker, 1)[-1].strip("/")
        if _is_provider_version(normalized):
            return normalized
    return ""


def _foundry_pinned_version(
    endpoint: str,
    agent_name: str,
    provider_version_id: str,
    api_version: str,
    token: str,
) -> tuple[dict[str, Any] | None, int, bool]:
    identifier = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}"
    if not re.fullmatch(identifier, agent_name) or not _is_provider_version(
        provider_version_id
    ):
        raise ValueError("Foundry candidate contains an invalid identifier")

    url = f"{endpoint}/agents/{urllib.parse.quote(agent_name, safe='')}/versions"
    query = urllib.parse.urlencode({"api-version": api_version})
    headers = {"Authorization": "Bearer " + token}
    response = _get_json(f"{url}?{query}", headers)
    if not isinstance(response, dict) or ("data" in response) == ("value" in response):
        raise ValueError("Foundry version list has an invalid envelope")
    entries = response["data"] if "data" in response else response["value"]
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) for entry in entries
    ):
        raise ValueError("Foundry version list has invalid entries")
    has_more = response.get("has_more", False)
    if not isinstance(has_more, bool) or any(
        response.get(key) is not None and not isinstance(response[key], str)
        for key in ("nextLink", "next_link", "@odata.nextLink")
    ):
        raise ValueError("Foundry version list has invalid pagination")
    partial = has_more or any(
        bool(response.get(key)) for key in ("nextLink", "next_link", "@odata.nextLink")
    )
    matching = [
        entry for entry in entries
        if _entry_provider_version_id(entry, agent_name=agent_name) == provider_version_id
    ]
    if len(matching) > 1:
        raise ValueError("Foundry returned an ambiguous provider version")
    pinned = matching[0] if matching else None
    if pinned is None and partial:
        try:
            pinned = _get_json(
                f"{url}/{urllib.parse.quote(provider_version_id, safe='')}?{query}",
                headers,
            )
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            pinned = None
        if pinned is not None and (
            not isinstance(pinned, dict)
            or _entry_provider_version_id(pinned, agent_name=agent_name) != provider_version_id
        ):
            raise ValueError("Foundry returned a different provider version")
    if pinned is not None and not isinstance(pinned.get("definition"), dict):
        raise ValueError("Foundry returned an invalid provider definition")
    return pinned, len(entries), partial


def run_live(env: dict[str, str] | None = None) -> dict[str, Any]:
    """Read deployed Foundry and MCP state and compare it to the manifest."""

    env = dict(os.environ if env is None else env)
    missing = [name for name in LIVE_REQUIRED_ENV if not env.get(name, "").strip()]
    if missing:
        return {
            "mode": "live",
            "status": "blocked",
            "reason": "live_parity_not_configured",
            "missing_configuration": missing,
            "specialists": [],
            "checks": [],
            "failures": [],
        }

    mediation_value = env.get("AZURE_MCP_REQUEST_MEDIATION", "false").strip().casefold()
    configuration_failures = _secure_service_urls(env) + _connection_configuration_failures(env)
    if mediation_value not in {"true", "false"}:
        configuration_failures.append(_failure("invalid_azure_mcp_mediation_setting"))
    mediation_enabled = mediation_value == "true"
    executive_prompt_sha = env.get("FOUNDRY_EXPECTED_EXECUTIVE_PROMPT_SHA256", "").strip()
    if executive_prompt_sha and not re.fullmatch(r"[0-9a-f]{64}", executive_prompt_sha):
        configuration_failures.append(_failure("invalid_executive_prompt_digest"))
    if configuration_failures:
        return {
            "mode": "live",
            "status": "fail",
            "reason": "live_configuration_invalid",
            "missing_configuration": [],
            "specialists": [],
            "checks": [_check("live_configuration", configuration_failures)],
            "failures": configuration_failures,
        }

    manifest = load_specialist_manifest()
    endpoint = env["FOUNDRY_PROJECT_ENDPOINT"].rstrip("/")
    api_version = env.get("FOUNDRY_API_VERSION", "v1")

    try:
        candidate_agents, candidate_coordinator = _candidate_mapping(
            env["FOUNDRY_CANDIDATE_MAPPING"]
        )
    except (OSError, ValueError, TypeError) as error:
        failure = _failure(
            "candidate_mapping_unreadable",
            service=FOUNDRY_SERVICE,
            status=0,
            error_type=type(error).__name__,
        )
        return {
            "mode": "live",
            "status": "fail",
            "reason": "candidate_mapping_invalid",
            "missing_configuration": [],
            "specialists": [],
            "checks": [_check("live_configuration", [failure])],
            "failures": [failure],
        }

    try:
        foundry_token = _access_token(
            env,
            scope=_oauth_scope(
                env.get("FOUNDRY_AUDIENCE", DEFAULT_FOUNDRY_AUDIENCE)
            ),
        )
    except (urllib.error.URLError, OSError, KeyError, ValueError) as error:
        failure = _live_failure(error, service=FOUNDRY_SERVICE)
        return {
            "mode": "live",
            "status": "fail",
            "reason": "live_auth_or_service_failure",
            "missing_configuration": [],
            "specialists": [],
            "checks": [_check("live_authentication", [failure])],
            "failures": [failure],
        }

    try:
        apim_token = _access_token(
            env,
            scope=_oauth_scope(env["MCP_APIM_AUDIENCE"]),
        )
    except (urllib.error.URLError, OSError, KeyError, ValueError) as error:
        failure = _live_failure(error, service="apim")
        return {
            "mode": "live",
            "status": "fail",
            "reason": "live_auth_or_service_failure",
            "missing_configuration": [],
            "specialists": [],
            "checks": [_check("live_authentication", [failure])],
            "failures": [failure],
        }

    catalogs: dict[str, tuple[str, ...]] = {}
    for server, variable in (
        (OPERATIONS_SERVER_LABEL, "OPERATIONS_MCP_SERVER_URL"),
        (AZURE_SERVER_LABEL, "AZURE_MCP_SERVER_URL"),
    ):
        if mediation_enabled and server == AZURE_SERVER_LABEL:
            catalogs[server] = ()
            continue
        try:
            catalogs[server] = _live_tool_catalog(env[variable], apim_token)
        except (urllib.error.URLError, OSError, KeyError, ValueError) as error:
            failure = _live_failure(error, service=server)
            return {
                "mode": "live",
                "status": "fail",
                "reason": "live_auth_or_service_failure",
                "missing_configuration": [],
                "specialists": [],
                "checks": [_check("live_catalogs", [failure])],
                "failures": [failure],
            }

    failures: list[dict[str, Any]] = []
    observed: list[dict[str, Any]] = []
    direct_denial_failures: list[dict[str, Any]] = []
    direct_denial_verified = False
    if mediation_enabled:
        direct_denial_verified, direct_denial_failures = (
            _verify_direct_azure_gateway_denial(env["AZURE_MCP_SERVER_URL"], apim_token)
        )
        failures.extend(direct_denial_failures)
    deployment_model = env.get("FOUNDRY_MODEL_DEPLOYMENT_NAME", "").strip()
    coordinator_name = candidate_coordinator["agent_name"]
    coordinator_version = candidate_coordinator["provider_version_id"]
    try:
        coordinator_pinned, coordinator_count, coordinator_partial = _foundry_pinned_version(
            endpoint, coordinator_name, coordinator_version, api_version, foundry_token
        )
        if coordinator_pinned is None:
            failures.append(
                _failure(
                    "pinned_version_missing",
                    specialist="operations_copilot",
                    server=FOUNDRY_SERVICE,
                    provider_version_id=coordinator_version,
                )
            )
        else:
            coordinator_definition = coordinator_pinned.get("definition") or {}
            failures.extend(_coordinator_tool_failures(coordinator_definition))
            if (
                deployment_model
                and coordinator_definition.get("model") != deployment_model
            ):
                failures.append(
                    _failure(
                        "deployed_model_mismatch",
                        specialist="operations_copilot",
                        server=FOUNDRY_SERVICE,
                    )
                )
            observed.append(
                {
                    "specialist": "operations_copilot",
                    "provider_version_id": coordinator_version,
                    "version_count": coordinator_count,
                    "version_count_is_partial": coordinator_partial,
                    "operations_grant_count": 0,
                    "azure_grant_count": 0,
                }
            )
    except (urllib.error.URLError, OSError, ValueError) as error:
        failure = _live_failure(error, service=FOUNDRY_SERVICE)
        failure["specialist"] = "operations_copilot"
        failures.append(failure)

    for specialist_id in sorted(set(manifest.specialist_ids) - set(candidate_agents)):
        failures.append(
            _failure(
                "pinned_version_absent",
                specialist=specialist_id,
                server=FOUNDRY_SERVICE,
                tools=[],
            )
        )

    for specialist in manifest.specialists:
        candidate = candidate_agents.get(specialist.id)
        if candidate is None:
            continue
        agent_name = candidate["agent_name"]
        provider_version_id = candidate["provider_version_id"]
        try:
            pinned, version_count, version_count_is_partial = _foundry_pinned_version(
                endpoint, agent_name, provider_version_id, api_version, foundry_token
            )
        except (urllib.error.URLError, OSError, ValueError) as error:
            failure = _live_failure(error, service=FOUNDRY_SERVICE)
            failure["specialist"] = specialist.id
            failures.append(failure)
            continue

        if pinned is None:
            failures.append(
                _failure(
                    "pinned_version_missing",
                    specialist=specialist.id,
                    server=FOUNDRY_SERVICE,
                    provider_version_id=provider_version_id,
                )
            )
            continue

        definition = pinned.get("definition") or {}
        if deployment_model and definition.get("model") != deployment_model:
            failures.append(
                _failure(
                    "deployed_model_mismatch",
                    specialist=specialist.id,
                    server=FOUNDRY_SERVICE,
                )
            )
        if specialist.id == "executive_summary" and executive_prompt_sha:
            instructions = definition.get("instructions")
            if (
                not isinstance(instructions, str)
                or hashlib.sha256(instructions.encode()).hexdigest() != executive_prompt_sha
            ):
                failures.append(
                    _failure(
                        "executive_prompt_mismatch",
                        specialist=specialist.id,
                        server=FOUNDRY_SERVICE,
                    )
                )

        granted, definition_failures = _agent_allowed_tools(
            definition,
            specialist_id=specialist.id,
            server_urls={
                OPERATIONS_SERVER_LABEL: env["OPERATIONS_MCP_SERVER_URL"],
                AZURE_SERVER_LABEL: env["AZURE_MCP_SERVER_URL"],
            },
            connections={
                OPERATIONS_SERVER_LABEL: env["FOUNDRY_OPERATIONS_MCP_CONNECTION_ID"],
                AZURE_SERVER_LABEL: env["FOUNDRY_AZURE_MCP_CONNECTION_ID"],
            },
            search_connection=env.get("FOUNDRY_AI_SEARCH_CONNECTION_ID", "").strip(),
            search_index=env.get("FOUNDRY_AI_SEARCH_INDEX_NAME", "").strip(),
        )
        failures.extend(definition_failures)
        failures.extend(
            compare_grants(
                specialist_id=specialist.id,
                server=OPERATIONS_SERVER_LABEL,
                expected=specialist.operations_mcp_tools,
                granted=granted[OPERATIONS_SERVER_LABEL],
                live_catalog=catalogs[OPERATIONS_SERVER_LABEL],
            )
        )
        failures.extend(
            compare_grants(
                specialist_id=specialist.id,
                server=AZURE_SERVER_LABEL,
                expected=() if mediation_enabled else specialist.azure_mcp_tools,
                granted=granted[AZURE_SERVER_LABEL],
                live_catalog=catalogs[AZURE_SERVER_LABEL],
            )
        )
        observed.append(
            {
                "specialist": specialist.id,
                "provider_version_id": provider_version_id,
                "version_count": version_count,
                "version_count_is_partial": version_count_is_partial,
                "operations_grant_count": len(granted[OPERATIONS_SERVER_LABEL]),
                "azure_grant_count": len(granted[AZURE_SERVER_LABEL]),
            }
        )

    return {
        "mode": "live",
        "status": "fail" if failures else "blocked",
        "reason": (
            "live_parity_mismatch"
            if failures
            else "request_mediation_api_path_unverified"
            if mediation_enabled
            else "specialist_caller_identity_unverified"
        ),
        "missing_configuration": [],
        "specialist_count": len(manifest.specialists),
        "specialists": list(manifest.specialist_ids),
        "operations_catalog_size": len(catalogs[OPERATIONS_SERVER_LABEL]),
        "azure_catalog_size": len(catalogs[AZURE_SERVER_LABEL]),
        "deployment_model_verified": bool(deployment_model),
        "specialist_caller_identity_verified": False,
        "direct_azure_gateway_denial_verified": direct_denial_verified,
        "checks": [
            _check("live_grants", failures),
            *(
                [_check("direct_azure_gateway_denial", direct_denial_failures)]
                if mediation_enabled else []
            ),
        ],
        "observed": observed,
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def exit_code(report: dict[str, Any]) -> int:
    """Map a report status onto a process exit code."""

    status = report.get("status")
    if status == "pass":
        return EXIT_PASS
    if status == "blocked":
        return EXIT_BLOCKED
    return EXIT_FAIL


def _combine(reports: list[dict[str, Any]]) -> dict[str, Any]:
    if len(reports) == 1:
        return reports[0]
    statuses = [report["status"] for report in reports]
    if "fail" in statuses:
        status = "fail"
    elif "blocked" in statuses:
        status = "blocked"
    else:
        status = "pass"
    return {
        "mode": "offline+live",
        "status": status,
        "reports": reports,
        "failures": [failure for report in reports for failure in report["failures"]],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate specialist manifest parity offline and, optionally, live.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run credential-free manifest/runtime/Terraform/package parity.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Additionally read deployed Foundry versions and MCP tool catalogs.",
    )
    parser.add_argument(
        "--candidate-mapping",
        help="Path to the candidate provider-version mapping to validate live.",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="Verify that this interpreter can import and initialize the validator.",
    )
    args = parser.parse_args(argv)
    if args.selftest:
        load_specialist_manifest()
        return EXIT_PASS
    if args.candidate_mapping:
        os.environ["FOUNDRY_CANDIDATE_MAPPING"] = args.candidate_mapping
    if not args.offline and not args.live:
        args.offline = True

    reports: list[dict[str, Any]] = []
    if args.offline:
        reports.append(run_offline())
    if args.live:
        reports.append(run_live())

    report = _combine(reports)
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
