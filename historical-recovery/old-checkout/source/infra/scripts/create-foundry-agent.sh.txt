#!/usr/bin/env bash
#
# Creates (or updates) the Foundry prompt agent that narrates Copilot answers.
#
# Prompt agents exist only on the Foundry data plane — there is no ARM resource
# type for them — so they cannot be declared in Terraform. This script is
# invoked by a local-exec provisioner and is idempotent: creating an agent that
# already exists adds a new version rather than failing.
#
# Required environment (supplied by Terraform):
#   FOUNDRY_PROJECT_ENDPOINT  https://<sub>.services.ai.azure.com/api/projects/<project>
#   FOUNDRY_AGENT_NAME        agent name
#   FOUNDRY_AGENT_MODEL       model deployment name
#   FOUNDRY_AGENT_PROMPT      system instructions
#   AZURE_TENANT_ID
#   AZURE_CLIENT_ID / AZURE_CLIENT_SECRET (default service-principal auth)
#
# Optional:
#   FOUNDRY_AUTH_MODE            "service_principal" (default), or "azure_cli"
#                                for a single create-only agent
#   FOUNDRY_SPECIALISTS_JSON     map of specialists (name/version/model/prompt/tools)
#   FOUNDRY_AGENT_TOOLS_JSON_B64 base64 JSON array of MCP tool definitions for
#                                this single agent (only set on the recursive
#                                per-specialist invocation)
#   FOUNDRY_AGENT_SPECIALIST_ID  manifest specialist ID for this invocation
#   FOUNDRY_REQUIRE_NEW_AGENT    "1" to create a single new agent only; a
#                                name conflict fails without adding a version
#   FOUNDRY_AGENT_VERSION_RECORD tab-separated file the per-agent invocation
#                                appends
#                                "<id>\t<name>\t<actual provider version id>\t<candidate stamp>"
#                                to
#   FOUNDRY_PROMOTION_RECORD     JSON file holding the VALIDATED promotion
#                                mapping Terraform reads on a LATER plan, plus
#                                the previous promoted mapping as the rollback
#                                target (default: no record written)
#   FOUNDRY_CANDIDATE_RECORD     JSON file holding the candidate mapping this
#                                run published (default:
#                                "<promotion record>.candidate")
#   FOUNDRY_SELECTIVE_EXECUTIVE_PROVIDER_VERSION  exact provider version of
#                                an already-created isolated executive. Reuse
#                                all other entries from the validated promotion
#                                record and publish no agent versions.
#   FOUNDRY_SPECIALIST_MANIFEST_DIGEST  digest of the manifest being rolled out
#   FOUNDRY_SPECIALIST_RELEASE   reviewed release stamp for the candidate set
#   FOUNDRY_MODEL_DEPLOYMENT_NAME  real Azure model deployment name, handed to
#                                the live gate so the deployed model can be
#                                checked against it
#   FOUNDRY_PARITY_VALIDATOR     path to scripts/validate_specialist_parity.py
#   FOUNDRY_PARITY_PYTHON        interpreter used to run the validator. Defaults
#                                to the repo's own .venv interpreter when it is
#                                executable, because a bare python3 on a
#                                deployment host may predate 3.11 (no tomllib)
#                                or lack the validator's imports -- which would
#                                otherwise surface only AFTER versions were
#                                already published.
#   FOUNDRY_REQUIRE_LIVE_PARITY  "1" to treat a BLOCKED live gate as fatal
#                                (default "0": the version set is created but
#                                promotion is held). Selective mode always
#                                treats a blocked gate as fatal.
#
# Rollout order is validate -> create -> validate live -> promote:
#
#   0. The parity validator is probed for availability and offline parity must
#      pass BEFORE anything is published. A validator that cannot run is
#      reported as `validator_unavailable` -- never as a parity mismatch -- and
#      holds promotion. If the same candidate set was already published for
#      this manifest digest and release, it is NOT republished.
#   1. Every specialist gets a NEW, immutable agent version, and the ACTUAL
#      immutable provider version ID returned by Foundry is captured for each.
#      A response without a usable provider version ID fails the run closed.
#      Nothing here ever deletes or rewrites a published version, so the
#      previously promoted version -- and with it the legacy planners and the
#      deterministic orchestration mode -- stays selectable for rollback.
#   2. The live parity gate runs against those EXACT captured provider version
#      IDs (never "the latest version"). It is read-only and reports
#      pass / fail / BLOCKED (not configured).
#   3. Only then is the validated promotion record written, carrying the actual
#      provider IDs and retaining the previously promoted mapping as the
#      rollback target. A parity failure switches nothing; a blocked or
#      unavailable gate leaves the previously validated mapping in place and
#      records the new set as a candidate only.
#
# Terraform reads the promotion record on a LATER plan (see
# var.foundry_specialist_promotion_artifact), so a version created by this
# invocation can never activate in the same unvalidated apply.

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/../.." && pwd)"

require_nonempty() {
  if [[ -z "$2" ]]; then
    echo "create-foundry-agent: $1 is required" >&2
    exit 1
  fi
}

require_nonempty FOUNDRY_PROJECT_ENDPOINT "${FOUNDRY_PROJECT_ENDPOINT:-}"
require_nonempty FOUNDRY_AGENT_NAME "${FOUNDRY_AGENT_NAME:-}"
require_nonempty FOUNDRY_AGENT_MODEL "${FOUNDRY_AGENT_MODEL:-}"
require_nonempty FOUNDRY_AGENT_PROMPT "${FOUNDRY_AGENT_PROMPT:-}"
require_nonempty AZURE_TENANT_ID "${AZURE_TENANT_ID:-}"

case "${FOUNDRY_REQUIRE_NEW_AGENT:-0}" in
  0) ;;
  1)
    if [[ -n "${FOUNDRY_SPECIALISTS_JSON:-}" ]]; then
      echo "create-foundry-agent: create-only mode accepts a single agent, not a specialist catalog" >&2
      exit 1
    fi
    ;;
  *)
    echo "create-foundry-agent: FOUNDRY_REQUIRE_NEW_AGENT must be 0 or 1" >&2
    exit 1
    ;;
esac

if [[ -n "${FOUNDRY_SELECTIVE_EXECUTIVE_PROVIDER_VERSION:-}" ]] && \
   [[ -z "${FOUNDRY_SPECIALISTS_JSON:-}" || "${FOUNDRY_REQUIRE_NEW_AGENT:-0}" != "0" ]]; then
  echo "create-foundry-agent: selective executive mode requires a specialist catalog" >&2
  exit 1
fi

case "${FOUNDRY_AUTH_MODE:-service_principal}" in
  service_principal)
    require_nonempty AZURE_CLIENT_ID "${AZURE_CLIENT_ID:-}"
    require_nonempty AZURE_CLIENT_SECRET "${AZURE_CLIENT_SECRET:-}"
    ;;
  azure_cli)
    if [[ "${FOUNDRY_REQUIRE_NEW_AGENT:-0}" != "1" ]]; then
      echo "create-foundry-agent: Azure CLI authentication requires create-only mode" >&2
      exit 1
    fi
    cli_tenant="$(az account show --query tenantId --output tsv --only-show-errors)"
    if [[ "$(printf '%s' "${cli_tenant}" | tr '[:upper:]' '[:lower:]')" != \
          "$(printf '%s' "${AZURE_TENANT_ID}" | tr '[:upper:]' '[:lower:]')" ]]; then
      echo "create-foundry-agent: Azure CLI tenant does not match the selected setup" >&2
      exit 1
    fi
    ;;
  *)
    echo "create-foundry-agent: FOUNDRY_AUTH_MODE must be service_principal or azure_cli" >&2
    exit 1
    ;;
esac

if [[ "${FOUNDRY_AGENT_SPECIALIST_ID:-}" == "executive_summary" ]]; then
  FOUNDRY_AGENT_TOOLS_JSON_B64="${FOUNDRY_AGENT_TOOLS_JSON_B64:-}" \
  python3 -c '
import base64
import json
import os

try:
    encoded = os.environ["FOUNDRY_AGENT_TOOLS_JSON_B64"]
    tools = json.loads(base64.b64decode(encoded, validate=True)) if encoded else []
except (ValueError, json.JSONDecodeError) as exc:
    raise SystemExit("executive_summary tool payload is invalid") from exc
if tools != []:
    raise SystemExit("executive_summary requires an empty tool list")
'
fi

# The ontology curator is a security boundary, not a general specialist.  A
# hand-edited Terraform payload must not be able to add a writer/general-query
# tool or silently change its reviewed model before the request reaches
# Foundry.
if [[ "${FOUNDRY_AGENT_SPECIALIST_ID:-}" == "ontology_curator" ]]; then
  if [[ "${FOUNDRY_AGENT_MODEL}" != "${FOUNDRY_EXPECTED_CURATOR_MODEL:-gpt-5.4-mini}" ]]; then
    echo "create-foundry-agent: ontology_curator model mismatch" >&2
    exit 1
  fi
  FOUNDRY_AGENT_TOOLS_JSON_B64="${FOUNDRY_AGENT_TOOLS_JSON_B64:-}" \
  FOUNDRY_EXPECTED_CURATOR_TOOL_NAMES="${FOUNDRY_EXPECTED_CURATOR_TOOL_NAMES:-}" \
  python3 -c '
import base64
import json
import os

expected = [item for item in os.environ["FOUNDRY_EXPECTED_CURATOR_TOOL_NAMES"].split(",") if item]
if len(expected) != 4 or len(set(expected)) != 4:
    raise SystemExit("ontology_curator requires exactly four distinct expected tools")
try:
    definitions = json.loads(
        base64.b64decode(os.environ["FOUNDRY_AGENT_TOOLS_JSON_B64"], validate=True)
    )
except (ValueError, json.JSONDecodeError) as exc:
    raise SystemExit("ontology_curator tool payload is invalid") from exc
if not isinstance(definitions, list) or len(definitions) != 1:
    raise SystemExit("ontology_curator requires exactly one MCP tool definition")
definition = definitions[0]
if not isinstance(definition, dict) or definition.get("type") != "mcp":
    raise SystemExit("ontology_curator accepts only the Operations MCP tool type")
if definition.get("allowed_tools") != expected:
    raise SystemExit("ontology_curator tool allowlist mismatch")
' || exit 1
fi

# A deployment may provide a catalog of independently released specialists.
# Reuse this idempotent single-agent path for each entry so old callers that
# provide only FOUNDRY_AGENT_NAME remain fully compatible.
if [[ -n "${FOUNDRY_SPECIALISTS_JSON:-}" ]]; then
  FOUNDRY_SPECIALISTS_JSON="${FOUNDRY_SPECIALISTS_JSON}" python3 -c '
import json
import os

specialists = json.loads(os.environ["FOUNDRY_SPECIALISTS_JSON"])
if not isinstance(specialists, dict):
    raise SystemExit("create-foundry-agent: specialist catalog must be an object")
if "executive_summary" in specialists:
    executive = specialists["executive_summary"]
    if not isinstance(executive, dict) or executive.get("tools", []) != []:
        raise SystemExit("create-foundry-agent: executive_summary requires an empty tool list")
'
  manifest_digest="${FOUNDRY_SPECIALIST_MANIFEST_DIGEST:-}"
  release_stamp="${FOUNDRY_SPECIALIST_RELEASE:-}"
  promotion_record="${FOUNDRY_PROMOTION_RECORD:-}"
  candidate_record="${FOUNDRY_CANDIDATE_RECORD:-}"
  if [[ -z "${candidate_record}" && -n "${promotion_record}" ]]; then
    candidate_record="${promotion_record}.candidate"
  fi
  if [[ -z "${candidate_record}" ]]; then
    candidate_record="$(mktemp)"
  fi

  selective_executive_version="${FOUNDRY_SELECTIVE_EXECUTIVE_PROVIDER_VERSION:-}"
  if [[ -n "${selective_executive_version}" ]]; then
    require_nonempty FOUNDRY_PROMOTION_RECORD "${promotion_record}"
    require_nonempty FOUNDRY_SPECIALIST_MANIFEST_DIGEST "${manifest_digest}"
    require_nonempty FOUNDRY_MODEL_DEPLOYMENT_NAME "${FOUNDRY_MODEL_DEPLOYMENT_NAME:-}"
    if [[ ! -f "${promotion_record}" ]]; then
      echo "create-foundry-agent: selective executive mode requires an existing validated promotion record" >&2
      exit 1
    fi
  fi

  if [[ -n "${promotion_record}" && -f "${promotion_record}" ]]; then
    if ! PROMOTION_RECORD="${promotion_record}" python3 -c '
import json, os

with open(os.environ["PROMOTION_RECORD"], encoding="utf-8") as handle:
    payload = json.load(handle)
if not isinstance(payload, dict):
    raise TypeError("promotion artifact must contain a JSON object")
' >/dev/null 2>&1; then
      echo "create-foundry-agent: existing promotion artifact is unreadable; refusing to publish or overwrite it" >&2
      exit 1
    fi
  fi

  specialist_count=$(FOUNDRY_SPECIALISTS_JSON="$FOUNDRY_SPECIALISTS_JSON" python3 -c '
import json, os
print(len(json.loads(os.environ["FOUNDRY_SPECIALISTS_JSON"])))
')

  # ---------------------------------------------------------------------------
  # Step 0: the validator itself.
  #
  # A bare `python3` on a deployment host may predate 3.11 (no tomllib) or
  # lack the validator's imports. Discovering that AFTER twelve agent versions
  # are published is exactly the failure this default prevents.
  # ---------------------------------------------------------------------------
  if [[ -n "${FOUNDRY_PARITY_PYTHON:-}" ]]; then
    parity_python="${FOUNDRY_PARITY_PYTHON}"
  elif [[ -x "${repo_root}/.venv/bin/python" ]]; then
    parity_python="${repo_root}/.venv/bin/python"
  else
    parity_python="python3"
  fi
  parity_validator="${FOUNDRY_PARITY_VALIDATOR:-${repo_root}/scripts/validate_specialist_parity.py}"

  parity_available=0
  if [[ -f "${parity_validator}" ]]; then
    if "${parity_python}" "${parity_validator}" --selftest >/dev/null 2>&1; then
      parity_available=1
    fi
  fi

  # No validator means no verdict -- not a mismatch. Hold, and do not
  # republish a candidate set that is already published for this exact
  # manifest digest and release: an unverifiable gate must not turn every
  # apply into a fresh round of agent versions.
  if (( parity_available == 0 )); then
    if [[ -n "${selective_executive_version}" ]]; then
      echo "create-foundry-agent: selective executive mode requires the parity validator; nothing published" >&2
      exit 1
    fi
    already_published=0
    if [[ -f "${candidate_record}" ]]; then
      CANDIDATE_RECORD="${candidate_record}" \
      EXPECTED_DIGEST="${manifest_digest}" \
      EXPECTED_RELEASE="${release_stamp}" \
      EXPECTED_COUNT="${specialist_count}" \
      python3 -c '
import json, os, sys

try:
    record = json.loads(open(os.environ["CANDIDATE_RECORD"], encoding="utf-8").read())
except (OSError, ValueError):
    sys.exit(1)
agents = record.get("agents") or {}
coordinator = record.get("coordinator") or {}
ok = (
    record.get("manifest_digest", "") == os.environ["EXPECTED_DIGEST"]
    and record.get("release", "") == os.environ["EXPECTED_RELEASE"]
    and len(agents) == int(os.environ["EXPECTED_COUNT"])
    and all(entry.get("provider_version_id") for entry in agents.values())
    and coordinator.get("provider_version_id")
)
sys.exit(0 if ok else 1)
' && already_published=1 || already_published=0
    fi

    if (( already_published == 1 )); then
      echo "create-foundry-agent: parity validator_unavailable; candidate set for this manifest digest is already published, not republishing" >&2
      echo "create-foundry-agent: rollout held (parity validator_unavailable, live parity skipped)"
      exit 0
    fi

    echo "create-foundry-agent: parity validator_unavailable (interpreter or import failure); parity was NOT evaluated and promotion is held" >&2
  fi

  # ---------------------------------------------------------------------------
  # Step 1: offline parity, before anything is published. Offline parity needs
  # no credentials and no network, so there is no reason to publish first.
  # ---------------------------------------------------------------------------
  parity_offline="unavailable"
  if (( parity_available == 1 )); then
    if "${parity_python}" "${parity_validator}" --offline >/dev/null; then
      parity_offline="pass"
    else
      echo "create-foundry-agent: offline specialist parity did not pass; nothing published, promotion held" >&2
      echo "create-foundry-agent: re-run the validator with --offline for the controlled report" >&2
      exit 1
    fi
  fi

  # ---------------------------------------------------------------------------
  # Step 2: either assemble a selective candidate from the validated baseline,
  # or publish candidate versions and capture their actual provider IDs.
  # ---------------------------------------------------------------------------
  selective_prompt_sha=""
  selective_candidate_sha=""
  selective_baseline_sha=""
  selective_already_promoted="0"
  if [[ -n "${selective_executive_version}" ]]; then
    selective_metadata="$(
      PROMOTION_RECORD="${promotion_record}" \
      CANDIDATE_RECORD="${candidate_record}" \
      MANIFEST_PATH="${repo_root}/src/operations/specialists.v1.json" \
      MANIFEST_DIGEST="${manifest_digest}" \
      RELEASE_STAMP="${release_stamp}" \
      SELECTIVE_EXECUTIVE_VERSION="${selective_executive_version}" \
      ROLLBACK_ROTATION="${FOUNDRY_ROLLBACK_ROTATION:-}" \
      python3 - <<'PY'
import hashlib
import json
import os
import pathlib
import re

def fail(message):
    raise SystemExit(f"create-foundry-agent: selective executive {message}")

promotion_path = pathlib.Path(os.environ["PROMOTION_RECORD"])
candidate_path = pathlib.Path(os.environ["CANDIDATE_RECORD"])
if candidate_path.resolve() == promotion_path.resolve() or (
    candidate_path.exists() and os.path.samefile(candidate_path, promotion_path)
):
    fail("candidate record must differ from the promotion record")
try:
    baseline_bytes = promotion_path.read_bytes()
    baseline = json.loads(baseline_bytes)
    manifest_bytes = pathlib.Path(os.environ["MANIFEST_PATH"]).read_bytes()
    manifest = json.loads(manifest_bytes)
    catalog = json.loads(os.environ["FOUNDRY_SPECIALISTS_JSON"])
except (OSError, ValueError) as exc:
    fail(f"input is unreadable ({type(exc).__name__})")
if hashlib.sha256(manifest_bytes).hexdigest() != os.environ["MANIFEST_DIGEST"]:
    fail("manifest digest does not match the reviewed manifest")
if not isinstance(baseline, dict) or baseline.get("status") != "validated":
    fail("baseline promotion record is not validated")
agents = baseline.get("agents")
coordinator = baseline.get("coordinator")
if not isinstance(catalog, dict) or not isinstance(agents, dict) or not isinstance(coordinator, dict):
    fail("baseline or catalog is malformed")
manifest_ids = {item["id"] for item in manifest["specialists"]}
if set(catalog) != manifest_ids or set(agents) != manifest_ids:
    fail("baseline and catalog must contain exactly the manifest specialists")

def provider_version(value):
    return (
        isinstance(value, str)
        and value.casefold() != "latest"
        and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", value))
    )

if (
    coordinator.get("agent_name") != os.environ["FOUNDRY_AGENT_NAME"]
    or not provider_version(coordinator.get("provider_version_id"))
):
    fail("baseline coordinator does not match the reviewed coordinator")
stamps = {item.get("version") for item in catalog.values() if isinstance(item, dict)}
for specialist_id, spec in catalog.items():
    entry = agents[specialist_id]
    if not isinstance(spec, dict) or not isinstance(entry, dict):
        fail("baseline specialist entry is malformed")
    if not provider_version(entry.get("provider_version_id")) or entry["provider_version_id"] in stamps:
        fail("baseline contains an invalid provider version")
    if not isinstance(entry.get("agent_name"), str) or not entry["agent_name"]:
        fail("baseline contains an invalid agent name")
    if specialist_id != "executive_summary" and entry["agent_name"] != spec.get("name"):
        fail("baseline does not match the reviewed specialist names")

executive = catalog.get("executive_summary")
version = os.environ["SELECTIVE_EXECUTIVE_VERSION"]
if (
    not isinstance(executive, dict)
    or not isinstance(executive.get("name"), str)
    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", executive["name"])
    or not isinstance(executive.get("prompt"), str)
    or not executive["prompt"]
    or executive.get("tools") != []
    or executive.get("model") != os.environ["FOUNDRY_MODEL_DEPLOYMENT_NAME"]
    or not provider_version(version)
    or version in stamps
):
    fail("candidate definition or provider version is invalid")
other_names = {
    entry["agent_name"].casefold()
    for specialist_id, entry in agents.items()
    if specialist_id != "executive_summary"
}
other_names.add(coordinator["agent_name"].casefold())
if executive["name"].casefold() in other_names:
    fail("candidate name must be isolated from the baseline agents")

previous_executive = agents["executive_summary"]
same_executive_name = (
    executive["name"].casefold() == previous_executive["agent_name"].casefold()
)
already_promoted = (
    executive["name"] == previous_executive["agent_name"]
    and version == previous_executive["provider_version_id"]
)
if same_executive_name and not already_promoted:
    fail("candidate name must be isolated from the baseline agents")

promoted_candidate = baseline.get("candidate")
if already_promoted:
    if (
        baseline.get("promotion") != "promoted"
        or baseline.get("reason") != "live_parity_verified"
        or baseline.get("parity") != {"offline": "pass", "live": "pass"}
        or baseline.get("manifest_digest") != os.environ["MANIFEST_DIGEST"]
        or baseline.get("release") != os.environ["RELEASE_STAMP"]
        or not isinstance(promoted_candidate, dict)
        or promoted_candidate.get("promotion") != "promoted"
        or promoted_candidate.get("reason") != "live_parity_verified"
        or promoted_candidate.get("manifest_digest") != os.environ["MANIFEST_DIGEST"]
        or promoted_candidate.get("release") != os.environ["RELEASE_STAMP"]
        or promoted_candidate.get("agents") != agents
        or promoted_candidate.get("coordinator") != coordinator
        or not isinstance(promoted_candidate.get("baseline_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", promoted_candidate["baseline_sha256"])
        or not isinstance(promoted_candidate.get("record_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", promoted_candidate["record_sha256"])
    ):
        fail("already-selected executive lacks matching selective promotion provenance")
    rotation = os.environ["ROLLBACK_ROTATION"]
    if rotation and rotation != baseline.get("rollback_rotation", ""):
        fail("rollback rotation requires a new promotion")

agents = dict(agents)
agents["executive_summary"] = {
    "agent_name": executive["name"],
    "provider_version_id": version,
    "candidate_version": executive.get("version", ""),
}
candidate = {
    "status": "candidate",
    "promotion": "held",
    "reason": "not_yet_validated",
    "manifest_digest": os.environ["MANIFEST_DIGEST"],
    "release": os.environ["RELEASE_STAMP"],
    "agent_count": len(agents),
    "agents": agents,
    "coordinator": coordinator,
    "baseline_sha256": (
        promoted_candidate["baseline_sha256"]
        if already_promoted else hashlib.sha256(baseline_bytes).hexdigest()
    ),
    "executive_prompt_sha256": hashlib.sha256(executive["prompt"].encode()).hexdigest(),
}
serialized = json.dumps(candidate, indent=2, sort_keys=True)
try:
    if candidate_path.exists():
        candidate_bytes = candidate_path.read_bytes()
        if json.loads(candidate_bytes) != candidate:
            fail("candidate record already exists with different content")
        if already_promoted and (
            promoted_candidate.get("executive_prompt_sha256") != candidate["executive_prompt_sha256"]
            or promoted_candidate["record_sha256"] != hashlib.sha256(candidate_bytes).hexdigest()
        ):
            fail("candidate record does not match the selective promotion receipt")
    else:
        if already_promoted:
            fail("already-selected executive requires its original candidate record")
        with candidate_path.open("x", encoding="utf-8") as handle:
            handle.write(serialized)
        candidate_bytes = serialized.encode()
except (OSError, ValueError) as exc:
    fail(f"candidate record cannot be written ({type(exc).__name__})")
print(
    candidate["executive_prompt_sha256"],
    hashlib.sha256(baseline_bytes).hexdigest(),
    hashlib.sha256(candidate_bytes).hexdigest(),
    int(already_promoted),
)
PY
    )"
    read -r selective_prompt_sha selective_baseline_sha selective_candidate_sha selective_already_promoted \
      <<<"${selective_metadata}"
  else
    version_record="$(mktemp)"
    trap 'rm -f "${version_record}"' EXIT

    # The shared coordinator is pinned alongside the page specialists.
    FOUNDRY_AGENT_SPECIALIST_ID="operations_copilot" \
    FOUNDRY_AGENT_VERSION="${release_stamp:+${release_stamp}.}coordinator" \
    FOUNDRY_AGENT_VERSION_RECORD="${version_record}" \
    FOUNDRY_SPECIALISTS_JSON="" \
    "$0"

    while IFS=$'\t' read -r specialist_id specialist_name specialist_version specialist_model specialist_prompt_b64 specialist_tools_b64; do
      [[ -z "${specialist_name}" ]] && continue
      specialist_prompt=$(printf '%s' "${specialist_prompt_b64}" | python3 -c \
        'import base64,sys; print(base64.b64decode(sys.stdin.read()).decode())')
      FOUNDRY_AGENT_SPECIALIST_ID="${specialist_id}" \
      FOUNDRY_AGENT_NAME="${specialist_name}" \
      FOUNDRY_AGENT_VERSION="${specialist_version}" \
      FOUNDRY_AGENT_MODEL="${specialist_model:-$FOUNDRY_AGENT_MODEL}" \
      FOUNDRY_AGENT_PROMPT="${specialist_prompt:-$FOUNDRY_AGENT_PROMPT}" \
      FOUNDRY_AGENT_TOOLS_JSON_B64="${specialist_tools_b64}" \
      FOUNDRY_AGENT_VERSION_RECORD="${version_record}" \
      FOUNDRY_SPECIALISTS_JSON="" \
      "$0"
    done < <(FOUNDRY_SPECIALISTS_JSON="$FOUNDRY_SPECIALISTS_JSON" python3 -c '
import base64, json, os
d = json.loads(os.environ["FOUNDRY_SPECIALISTS_JSON"])
for specialist_id, v in d.items():
    name = v["name"]
    version = v.get("version", "")
    model = v.get("model", "")
    prompt_b64 = base64.b64encode(v.get("prompt", "").encode()).decode()
    tools_b64 = base64.b64encode(json.dumps(v.get("tools", [])).encode()).decode()
    print(f"{specialist_id}\t{name}\t{version}\t{model}\t{prompt_b64}\t{tools_b64}")
')

    # Record the actual published provider IDs before the live gate.
    CANDIDATE_RECORD="${candidate_record}" \
    VERSION_RECORD="${version_record}" \
    MANIFEST_DIGEST="${manifest_digest}" \
    RELEASE_STAMP="${release_stamp}" \
    python3 -c '
import json, os, pathlib

agents = {}
coordinator = {}
for line in pathlib.Path(os.environ["VERSION_RECORD"]).read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    specialist_id, name, provider_version_id, candidate_version = (
        line.split("\t") + ["", "", "", ""]
    )[:4]
    entry = {
        "agent_name": name,
        "provider_version_id": provider_version_id,
        "candidate_version": candidate_version,
    }
    if specialist_id == "operations_copilot":
        coordinator = entry
    else:
        agents[specialist_id or name] = entry

pathlib.Path(os.environ["CANDIDATE_RECORD"]).write_text(
    json.dumps(
        {
            "status": "candidate",
            "promotion": "held",
            "reason": "not_yet_validated",
            "manifest_digest": os.environ["MANIFEST_DIGEST"],
            "release": os.environ["RELEASE_STAMP"],
            "agent_count": len(agents),
            "agents": agents,
            "coordinator": coordinator,
        },
        indent=2,
        sort_keys=True,
    ),
    encoding="utf-8",
)
'
  fi

  # ---------------------------------------------------------------------------
  # Step 3: the live gate, pinned to the exact provider version IDs above.
  # Read-only, and it runs only after every immutable version already exists --
  # so a hold leaves the new definitions published but unpromoted, never
  # half-switched.
  # ---------------------------------------------------------------------------
  parity_live="skipped"
  if (( parity_available == 1 )); then
    set +e
    FOUNDRY_CANDIDATE_MAPPING="${candidate_record}" \
    FOUNDRY_EXPECTED_EXECUTIVE_PROMPT_SHA256="${selective_prompt_sha}" \
      "${parity_python}" "${parity_validator}" --live \
      --candidate-mapping "${candidate_record}" >/dev/null
    live_status=$?
    set -e
    case "${live_status}" in
      0) parity_live="pass" ;;
      3) parity_live="blocked" ;;
      *) parity_live="fail" ;;
    esac
  fi

  if [[ "${parity_live}" == "fail" ]]; then
    echo "create-foundry-agent: live specialist parity failed; promotion held" >&2
    exit 1
  fi

  if [[ "${parity_live}" == "blocked" ]] && \
     [[ "${FOUNDRY_REQUIRE_LIVE_PARITY:-0}" == "1" || -n "${selective_executive_version}" ]]; then
    echo "create-foundry-agent: live specialist parity is BLOCKED and required; promotion held" >&2
    exit 1
  fi

  # ---------------------------------------------------------------------------
  # Step 4: the promotion decision. Writing a "validated" record is the only
  # promotion signal, and Terraform consumes it on a LATER plan. The
  # previously promoted mapping is retained verbatim as the rollback target.
  # ---------------------------------------------------------------------------
  promotion="promoted"
  reason="live_parity_verified"
  if (( parity_available == 0 )); then
    promotion="held"
    reason="validator_unavailable"
  elif [[ "${parity_offline}" != "pass" ]]; then
    promotion="held"
    reason="offline_parity_not_verified"
  elif [[ "${parity_live}" != "pass" ]]; then
    promotion="held"
    reason="live_parity_blocked"
  fi

  if [[ -n "${promotion_record}" ]] && \
     [[ -z "${selective_executive_version}" || "${promotion}" == "promoted" ]]; then
    PROMOTION_STATUS="${promotion}" \
    PROMOTION_REASON="${reason}" \
    PARITY_OFFLINE="${parity_offline}" \
    PARITY_LIVE="${parity_live}" \
    CANDIDATE_RECORD="${candidate_record}" \
    MANIFEST_DIGEST="${manifest_digest}" \
    RELEASE_STAMP="${release_stamp}" \
    ROLLBACK_ROTATION="${FOUNDRY_ROLLBACK_ROTATION:-}" \
    SELECTIVE_BASELINE_SHA="${selective_baseline_sha}" \
    SELECTIVE_CANDIDATE_SHA="${selective_candidate_sha}" \
    SELECTIVE_ALREADY_PROMOTED="${selective_already_promoted}" \
    RECORD_PATH="${promotion_record}" \
    python3 -c '
import hashlib, json, os, pathlib, sys, tempfile

promotion_record_path = pathlib.Path(os.environ["RECORD_PATH"])
previous = {}
try:
    previous_bytes = promotion_record_path.read_bytes()
except FileNotFoundError:
    if os.environ["SELECTIVE_BASELINE_SHA"]:
        raise SystemExit("create-foundry-agent: selective executive baseline disappeared during validation")
else:
    if os.environ["SELECTIVE_BASELINE_SHA"] and hashlib.sha256(previous_bytes).hexdigest() != os.environ["SELECTIVE_BASELINE_SHA"]:
        raise SystemExit("create-foundry-agent: selective executive baseline changed during validation")
    previous = json.loads(previous_bytes)

candidate_bytes = pathlib.Path(os.environ["CANDIDATE_RECORD"]).read_bytes()
if os.environ["SELECTIVE_CANDIDATE_SHA"] and hashlib.sha256(candidate_bytes).hexdigest() != os.environ["SELECTIVE_CANDIDATE_SHA"]:
    raise SystemExit("create-foundry-agent: selective executive candidate changed during validation")
candidate = json.loads(candidate_bytes)
candidate_agents = candidate.get("agents") or {}
candidate_coordinator = candidate.get("coordinator") or {}
previous_agents = previous.get("agents") or {}
previous_coordinator = previous.get("coordinator") or {}
promotion = os.environ["PROMOTION_STATUS"]
reason = os.environ["PROMOTION_REASON"]
requested_rotation = os.environ.get("ROLLBACK_ROTATION", "")
previous_rotation = previous.get("rollback_rotation", "")
rotate_rollback = bool(requested_rotation) and requested_rotation != previous_rotation

if os.environ["SELECTIVE_ALREADY_PROMOTED"] == "1":
    if rotate_rollback:
        raise SystemExit("create-foundry-agent: rollback rotation requires a new promotion")
    sys.exit(0)

if promotion == "promoted":
    # The gate passed against these exact provider IDs: they become the
    # activated mapping and the previous one becomes the rollback target.
    agents = candidate_agents
    coordinator = candidate_coordinator
    if rotate_rollback or not previous.get("rollback_target"):
        rollback = previous_agents
        rollback_coordinator = previous_coordinator
        rollback_manifest_digest = previous.get("manifest_digest", "")
        rollback_status = previous.get("status", "")
    else:
        rollback = previous.get("rollback_target") or {}
        rollback_coordinator = previous.get("rollback_coordinator") or {}
        rollback_manifest_digest = previous.get("rollback_manifest_digest", "")
        rollback_status = previous.get("rollback_status", "")
    manifest_digest = os.environ["MANIFEST_DIGEST"]
    release = os.environ["RELEASE_STAMP"]
    rollback_rotation = requested_rotation if rotate_rollback else previous_rotation
else:
    # A held rollout never moves candidates into the activated position and
    # never destroys the mapping the running revision depends on.
    agents = previous_agents
    coordinator = previous_coordinator
    rollback = previous.get("rollback_target") or {}
    rollback_coordinator = previous.get("rollback_coordinator") or {}
    rollback_manifest_digest = previous.get("rollback_manifest_digest", "")
    rollback_status = previous.get("rollback_status", "")
    manifest_digest = previous.get("manifest_digest", "")
    release = previous.get("release", "")
    rollback_rotation = previous_rotation

record = {
    "status": "validated" if agents and coordinator else "held",
    "promotion": promotion,
    "reason": reason,
    "manifest_digest": manifest_digest,
    "release": release,
    "parity": {
        "offline": os.environ["PARITY_OFFLINE"],
        "live": os.environ["PARITY_LIVE"],
    },
    "agents": agents,
    "coordinator": coordinator,
    "agent_count": len(agents),
    "previous_version": previous_agents,
    "rollback_target": rollback,
    "rollback_coordinator": rollback_coordinator,
    "rollback_manifest_digest": rollback_manifest_digest,
    "rollback_status": rollback_status,
    "rollback_rotation": rollback_rotation,
    "candidate": {
        "promotion": promotion,
        "reason": reason,
        "manifest_digest": candidate.get("manifest_digest", ""),
        "release": candidate.get("release", ""),
        "agents": candidate_agents,
        "coordinator": candidate_coordinator,
    },
}
if os.environ["SELECTIVE_CANDIDATE_SHA"]:
    record["candidate"].update({
        "baseline_sha256": candidate["baseline_sha256"],
        "executive_prompt_sha256": candidate["executive_prompt_sha256"],
        "record_sha256": os.environ["SELECTIVE_CANDIDATE_SHA"],
    })
temporary_path = None
try:
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=promotion_record_path.parent,
        prefix=f".{promotion_record_path.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        temporary_path = pathlib.Path(handle.name)
        json.dump(record, handle, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary_path, promotion_record_path)
finally:
    if temporary_path is not None and temporary_path.exists():
        temporary_path.unlink()
'
  fi

  if [[ "${selective_already_promoted}" == "1" ]]; then
    echo "create-foundry-agent: existing selective promotion revalidated; promotion and rollback unchanged"
  else
    echo "create-foundry-agent: rollout ${promotion} (${reason}; offline parity ${parity_offline}, live parity ${parity_live})"
  fi
  exit 0
fi

API_VERSION="${FOUNDRY_API_VERSION:-v1}"
endpoint="${FOUNDRY_PROJECT_ENDPOINT%/}"

# Each invocation gets its own response file: a shared /tmp path would race
# under the per-specialist fan-out and could attribute one agent's provider
# version ID to another.
response_file="$(mktemp)"
trap 'rm -f "${response_file}"' EXIT

# The agent data plane uses its own audience, not the ARM one.
if [[ "${FOUNDRY_AUTH_MODE:-service_principal}" == "azure_cli" ]]; then
  token="$(az account get-access-token --resource 'https://ai.azure.com' \
    --query accessToken --output tsv --only-show-errors)"
else
  token=$(printf '%s' "${AZURE_CLIENT_SECRET}" | curl -sS --fail-with-body \
    -X POST "https://login.microsoftonline.com/${AZURE_TENANT_ID}/oauth2/v2.0/token" \
    -H 'Content-Type: application/x-www-form-urlencoded' \
    --data-urlencode 'grant_type=client_credentials' \
    --data-urlencode "client_id=${AZURE_CLIENT_ID}" \
    --data-urlencode 'client_secret@-' \
    --data-urlencode 'scope=https://ai.azure.com/.default' \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
fi
require_nonempty "Foundry access token" "${token}"

create_body=$(
  FOUNDRY_AGENT_NAME="$FOUNDRY_AGENT_NAME" \
  FOUNDRY_AGENT_MODEL="$FOUNDRY_AGENT_MODEL" \
  FOUNDRY_AGENT_PROMPT="$FOUNDRY_AGENT_PROMPT" \
  FOUNDRY_AGENT_TOOLS_JSON_B64="${FOUNDRY_AGENT_TOOLS_JSON_B64:-}" \
  python3 - <<'PY'
import base64, json, os

definition = {
    "kind": "prompt",
    "model": os.environ["FOUNDRY_AGENT_MODEL"],
    "instructions": os.environ["FOUNDRY_AGENT_PROMPT"],
}
tools_b64 = os.environ.get("FOUNDRY_AGENT_TOOLS_JSON_B64", "")
tools = json.loads(base64.b64decode(tools_b64, validate=True)) if tools_b64 else []
if not isinstance(tools, list):
    raise ValueError("FOUNDRY_AGENT_TOOLS_JSON_B64 must contain a JSON array")
definition["tools"] = tools

# Built with json.dumps rather than a heredoc so the instructions — which are
# multi-line and contain quotes — are escaped correctly.
print(json.dumps({
    "name": os.environ["FOUNDRY_AGENT_NAME"],
    "description": "Narrates grounded answers for the AIOps Operations Copilot.",
    "definition": definition,
}))
PY
)

# The versions endpoint takes only "definition" -- the agent identity (name)
# already exists, so name/description are not accepted there.
version_body=$(
  FOUNDRY_AGENT_MODEL="$FOUNDRY_AGENT_MODEL" \
  FOUNDRY_AGENT_PROMPT="$FOUNDRY_AGENT_PROMPT" \
  FOUNDRY_AGENT_TOOLS_JSON_B64="${FOUNDRY_AGENT_TOOLS_JSON_B64:-}" \
  python3 - <<'PY'
import base64, json, os

definition = {
    "kind": "prompt",
    "model": os.environ["FOUNDRY_AGENT_MODEL"],
    "instructions": os.environ["FOUNDRY_AGENT_PROMPT"],
}
tools_b64 = os.environ.get("FOUNDRY_AGENT_TOOLS_JSON_B64", "")
tools = json.loads(base64.b64decode(tools_b64, validate=True)) if tools_b64 else []
if not isinstance(tools, list):
    raise ValueError("FOUNDRY_AGENT_TOOLS_JSON_B64 must contain a JSON array")
definition["tools"] = tools

print(json.dumps({"definition": definition}))
PY
)

echo "create-foundry-agent: upserting '${FOUNDRY_AGENT_NAME}' on ${endpoint}"

# Foundry can return 404/409 briefly while a freshly created project
# propagates, so retry rather than failing the apply on a timing artefact.
#
# A 409 on the create call means the agent name already exists (true for
# every re-run after the first apply). That is not a timing artefact --
# switch to adding a new version on the existing agent instead of retrying
# the same create call, which would otherwise conflict forever.
attempt=1
max_attempts=8
mode="create"
while true; do
  if [[ "${mode}" == "create" ]]; then
    url="${endpoint}/agents?api-version=${API_VERSION}"
    body="${create_body}"
  else
    url="${endpoint}/agents/${FOUNDRY_AGENT_NAME}/versions?api-version=${API_VERSION}"
    body="${version_body}"
  fi

  http_status=$(printf 'Authorization: Bearer %s\n' "${token}" | curl -sS -o "${response_file}" -w '%{http_code}' \
    -X POST "${url}" \
    -H @- \
    -H 'Content-Type: application/json' \
    -d "${body}") || http_status=000

  if [[ "${http_status}" == 2* ]]; then
    # Additive and immutable: the create path publishes the first version, the
    # version path publishes the next one. Neither replaces a published
    # definition, so the prior version stays selectable for rollback.
    #
    # The ACTUAL immutable provider version ID is whatever the service
    # returned for this version -- never the synthetic
    # "<release>.<contract version>" stamp we asked for. The runtime selects a
    # version by that provider ID, so recording our own label instead would
    # promote something that was never validated. A response that carries no
    # usable provider version ID fails the run closed.
    set +e
    provider_version_id=$(
      RESPONSE_FILE="${response_file}" EXPECTED_AGENT_NAME="${FOUNDRY_AGENT_NAME}" python3 -c '
import json, os, re, sys

try:
    payload = json.loads(open(os.environ["RESPONSE_FILE"], encoding="utf-8").read())
except (OSError, ValueError):
    sys.exit(2)
if not isinstance(payload, dict):
    sys.exit(2)
expected = os.environ["EXPECTED_AGENT_NAME"]
if payload.get("name") != expected:
    sys.exit(3)

if "versions" in payload:
    versions = payload["versions"]
    latest = versions.get("latest") if isinstance(versions, dict) else None
    if not isinstance(latest, dict) or latest.get("name") != expected:
        sys.exit(3)
    payload = latest

# Ordered by specificity: the version resource own identifier first, the
# fully-qualified version resource id last. A bare id is an opaque object id,
# not evidence of an immutable provider version.
for key in ("version", "agentVersion", "agent_version", "versionId", "version_id", "id"):
    value = payload.get(key)
    if isinstance(value, str):
        normalized = value.strip()
        if key == "id" and "/" not in normalized:
            continue
        if "/" in normalized:
            path = "/" + normalized.strip("/")
            marker = f"/agents/{expected}/versions/"
            if marker not in path:
                continue
            normalized = path.rsplit(marker, 1)[-1].strip("/")
        if normalized.casefold() != "latest" and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", normalized
        ):
            print(normalized)
            sys.exit(0)
sys.exit(3)
'
    )
    capture_status=$?
    set -e

    if (( capture_status != 0 )) || [[ -z "${provider_version_id}" ]]; then
      echo "create-foundry-agent: '${FOUNDRY_AGENT_NAME}' was published but the response carried no usable immutable provider version id; failing closed" >&2
      exit 1
    fi

    if [[ -n "${FOUNDRY_AGENT_VERSION_RECORD:-}" ]]; then
      printf '%s\t%s\t%s\t%s\n' \
        "${FOUNDRY_AGENT_SPECIALIST_ID:-}" \
        "${FOUNDRY_AGENT_NAME}" \
        "${provider_version_id}" \
        "${FOUNDRY_AGENT_VERSION:-}" \
        >>"${FOUNDRY_AGENT_VERSION_RECORD}"
    fi
    echo "create-foundry-agent: done (HTTP ${http_status}, ${mode})"
    exit 0
  fi

  if [[ "${mode}" == "create" && "${http_status}" == "409" ]]; then
    if [[ "${FOUNDRY_REQUIRE_NEW_AGENT:-0}" == "1" ]]; then
      echo "create-foundry-agent: agent already exists; create-only mode will not add a version" >&2
      exit 1
    fi
    echo "create-foundry-agent: agent already exists, adding a new version instead"
    mode="version"
    continue
  fi

  if [[ "${FOUNDRY_REQUIRE_NEW_AGENT:-0}" == "1" && "${http_status}" == 4* && "${http_status}" != "404" && "${http_status}" != "429" ]]; then
    echo "create-foundry-agent: create-only request failed (HTTP ${http_status})" >&2
    exit 1
  fi

  if (( attempt >= max_attempts )); then
    echo "create-foundry-agent: failed after ${attempt} attempts (HTTP ${http_status})" >&2
    cat "${response_file}" >&2 || true
    echo >&2
    echo "The platform is otherwise deployed. Create the agent by hand in the" >&2
    echo "Foundry portal, or re-run: terraform apply -replace=terraform_data.foundry_agent[0]" >&2
    exit 1
  fi

  delay=$(( attempt * 10 ))
  echo "create-foundry-agent: HTTP ${http_status}, retrying in ${delay}s (${attempt}/${max_attempts})"
  sleep "${delay}"
  attempt=$(( attempt + 1 ))
done
