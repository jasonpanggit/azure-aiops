#!/usr/bin/env bash
#
# Sources the service principal from web/.env.local and runs Terraform.
#
#   ./infra/scripts/deploy.sh plan
#   ./infra/scripts/deploy.sh apply
#   ./infra/scripts/deploy.sh output
#   AIOPS_DEPLOY_ARTIFACT_DIR=/secure/path ./infra/scripts/deploy.sh apply
#
# Terraform state is local, at one fixed absolute path outside every checkout
# (AIOPS_TF_STATE_PATH, or backend.local.hcl); see
# docs/runbooks/terraform-local-state.md. State and tfvars are never committed.
#
# Credentials are read from the selected protected setup file. The temporary
# Terraform variable file is owner-only and removed when this script exits.

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tf_dir="${repo_root}/infra/terraform"
env_file="${AIOPS_ENV_FILE:-${repo_root}/web/.env.local}"
command="${1:-plan}"
shift || true

# Homebrew and Docker Desktop are not always on a non-login shell's PATH.
export PATH="${PATH}:/opt/homebrew/bin:/usr/local/bin"

case "${command}" in
  plan|apply|destroy|import|init|validate|fmt|output|isolated-api-staging) ;;
  *)
    echo "deploy: unknown command '${command}'" >&2
    echo "usage: deploy.sh {init|validate|fmt|plan|apply|import|destroy|output|isolated-api-staging}" >&2
    exit 1
    ;;
esac

case "${command}" in
  plan|apply|destroy|import|init|validate|fmt|output)
    journal_helper="${repo_root}/infra/scripts/staging_journal.py"
    journal_lock="$(python3 -I "${journal_helper}" locate)"
    if [[ -n "${journal_lock}" ]]; then
      exec 9<"${journal_lock}"
      python3 -I "${journal_helper}" require-idle
    fi
    ;;
esac

if [[ ! -f "${env_file}" ]]; then
  echo "deploy: ${env_file} not found. Set AIOPS_ENV_FILE to override." >&2
  exit 1
fi

read_env() {
  # Tolerates `export FOO=bar`, quotes, and trailing whitespace. Uses awk
  # rather than sed because BSD sed (macOS) lacks the `\+` BRE extension.
  awk -v key="$1" '
    { line = $0
      sub(/^[ \t]*/, "", line)
      sub(/^export[ \t]+/, "", line)
      idx = index(line, "=")
      if (idx == 0) next
      name = substr(line, 1, idx - 1)
      gsub(/[ \t]+$/, "", name)
      if (name != key) next
      value = substr(line, idx + 1)
      sub(/^[ \t]+/, "", value)
      sub(/[ \t\r]+$/, "", value)
      if (value ~ /^".*"$/ || value ~ /^'"'"'.*'"'"'$/)
        value = substr(value, 2, length(value) - 2)
      found = value
    }
    END { if (found != "") print found }
  ' "${env_file}"
}

ARM_SUBSCRIPTION_ID="$(read_env AZURE_SUBSCRIPTION_ID)"
ARM_TENANT_ID="$(read_env AZURE_TENANT_ID)"
ARM_CLIENT_ID="$(read_env AZURE_CLIENT_ID)"
ARM_CLIENT_SECRET="$(read_env AZURE_CLIENT_SECRET)"
ENTRA_WEB_CLIENT_ID="$(read_env NEXT_PUBLIC_ENTRA_CLIENT_ID)"
ENTRA_WEB_TENANT_ID="$(read_env NEXT_PUBLIC_ENTRA_TENANT_ID)"
ENTRA_API_AUDIENCE="$(read_env AIOPS_ENTRA_API_AUDIENCE)"
ENTRA_API_USER_SCOPE="$(read_env NEXT_PUBLIC_ENTRA_API_SCOPE)"
DATA_AGENT_OBO_AUDIENCE="$(read_env AIOPS_DATA_AGENT_OBO_AUDIENCE)"
DATA_AGENT_OBO_USER_SCOPE="$(read_env NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE)"
DATA_AGENT_OBO_ATTACHMENT="$(read_env AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY)"
DATA_AGENT_DELEGATION_CHECK="$(read_env AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK)"
ENTRA_GRANTS_JSON="$(read_env AIOPS_ENTRA_GRANTS_JSON)"
# Optional: without it, the deployed API's CVE enrichment hits NVD's
# anonymous rate limit (5 req/30s) and CVE detail lookups fail.
NVD_API_KEY="$(read_env NVD_API_KEY)"
APIM_PUBLISHER_EMAIL="$(read_env AIOPS_APIM_PUBLISHER_EMAIL)"
APIM_NAME="$(read_env AIOPS_APIM_NAME)"
FOUNDRY_MODEL_CAPACITY="$(read_env AIOPS_FOUNDRY_MODEL_CAPACITY)"
AGENT_ORCHESTRATION_MODE="$(read_env AIOPS_AGENT_ORCHESTRATION_MODE)"
deployer_object_id="$(read_env AIOPS_DEPLOYER_OBJECT_ID)"
FABRIC_WORKSPACE_OWNER_OBJECT_ID="$(read_env AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID)"
FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID="$(read_env AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID)"

require_setup_value() {
  local name="$1" value="$2"
  if [[ -z "${value}" ]]; then
    echo "deploy: ${name} could not be read from ${env_file}" >&2
    exit 1
  fi
}

require_setup_value ARM_SUBSCRIPTION_ID "${ARM_SUBSCRIPTION_ID}"
require_setup_value ARM_TENANT_ID "${ARM_TENANT_ID}"
require_setup_value ARM_CLIENT_ID "${ARM_CLIENT_ID}"
require_setup_value ARM_CLIENT_SECRET "${ARM_CLIENT_SECRET}"
require_setup_value ENTRA_WEB_CLIENT_ID "${ENTRA_WEB_CLIENT_ID}"
require_setup_value ENTRA_API_AUDIENCE "${ENTRA_API_AUDIENCE}"
require_setup_value ENTRA_GRANTS_JSON "${ENTRA_GRANTS_JSON}"
case "${DATA_AGENT_OBO_ATTACHMENT}" in
  ""|false) DATA_AGENT_OBO_ATTACHMENT=false ;;
  true) ;;
  *)
    echo "deploy: AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY must be true or false in ${env_file}" >&2
    exit 1
    ;;
esac
case "${DATA_AGENT_DELEGATION_CHECK}" in
  ""|false) DATA_AGENT_DELEGATION_CHECK=false ;;
  true) ;;
  *)
    echo "deploy: AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK must be true or false in ${env_file}" >&2
    exit 1
    ;;
esac
if [[ -z "${ENTRA_WEB_TENANT_ID}" ]] || \
   [[ "$(printf '%s' "${ENTRA_WEB_TENANT_ID}" | tr '[:upper:]' '[:lower:]')" != \
      "$(printf '%s' "${ARM_TENANT_ID}" | tr '[:upper:]' '[:lower:]')" ]]; then
  echo "deploy: NEXT_PUBLIC_ENTRA_TENANT_ID must match AZURE_TENANT_ID in ${env_file}" >&2
  exit 1
fi

export ARM_SUBSCRIPTION_ID ARM_TENANT_ID ARM_CLIENT_ID ARM_CLIENT_SECRET
export TF_VAR_subscription_id="${ARM_SUBSCRIPTION_ID}"
export TF_VAR_tenant_id="${ARM_TENANT_ID}"
export TF_VAR_client_id="${ARM_CLIENT_ID}"
export TF_VAR_client_secret="${ARM_CLIENT_SECRET}"
export TF_VAR_entra_web_client_id="${ENTRA_WEB_CLIENT_ID}"
export TF_VAR_entra_api_audience="${ENTRA_API_AUDIENCE}"
export TF_VAR_entra_api_user_scope="${ENTRA_API_USER_SCOPE}"
export TF_VAR_entra_data_agent_obo_audience="${DATA_AGENT_OBO_AUDIENCE}"
export TF_VAR_entra_data_agent_obo_user_scope="${DATA_AGENT_OBO_USER_SCOPE}"
export TF_VAR_enable_fabric_data_agent_obo_identity_attachment="${DATA_AGENT_OBO_ATTACHMENT}"
export TF_VAR_enable_fabric_data_agent_delegation_check="${DATA_AGENT_DELEGATION_CHECK}"
export TF_VAR_entra_grants_json="${ENTRA_GRANTS_JSON}"
export TF_VAR_fabric_workspace_owner_object_id="${FABRIC_WORKSPACE_OWNER_OBJECT_ID}"
export TF_VAR_fabric_workspace_provisioning_group_object_id="${FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID}"

# The provider can resolve its own principal object ID when setup omits it.
# Do not discover it through a potentially unrelated ambient Azure CLI login.
unset TF_VAR_apim_publisher_email TF_VAR_apim_name TF_VAR_foundry_model_capacity \
  TF_VAR_agent_orchestration_mode TF_VAR_deployer_object_id TF_VAR_nvd_api_key

if [[ -n "${APIM_PUBLISHER_EMAIL}" ]]; then
  export TF_VAR_apim_publisher_email="${APIM_PUBLISHER_EMAIL}"
fi
if [[ -n "${APIM_NAME}" ]]; then
  export TF_VAR_apim_name="${APIM_NAME}"
fi
if [[ -n "${FOUNDRY_MODEL_CAPACITY}" ]]; then
  export TF_VAR_foundry_model_capacity="${FOUNDRY_MODEL_CAPACITY}"
fi
if [[ -n "${AGENT_ORCHESTRATION_MODE}" ]]; then
  export TF_VAR_agent_orchestration_mode="${AGENT_ORCHESTRATION_MODE}"
fi
if [[ -n "${deployer_object_id}" ]]; then
  export TF_VAR_deployer_object_id="${deployer_object_id}"
fi
if [[ -n "${NVD_API_KEY}" ]]; then
  export TF_VAR_nvd_api_key="${NVD_API_KEY}"
fi

api_authorization_release="${AIOPS_API_AUTHORIZATION_RELEASE:-0}"

# Match Terraform's apply argument boundary, not whether a path happens to
# exist while parsing. Options below are the flags that consume a separate word.
inspect_plan_apply_args() {
  local args=("$@")
  local i flag argument
  local end_options=0

  TERRAFORM_VARIABLE_ARGS=()
  saved_plan_index=-1
  for ((i = 0; i < ${#args[@]}; i++)); do
    argument="${args[i]}"
    if [[ "${end_options}" == "0" && "${argument}" == "--" ]]; then
      end_options=1
      continue
    fi
    if [[ "${end_options}" == "0" && "${argument}" == -?* ]]; then
      flag="${argument#-}"
      flag="${flag#-}"
      case "${flag}" in
        var|var-file|target|replace|invoke|parallelism|lock-timeout|state|state-out|backup|policies|generate-config-out|out)
          if [[ -z "${args[i + 1]:-}" ]]; then
            echo "deploy: ${argument} requires a value." >&2
            return 1
          fi
          if [[ "${flag}" == "var" || "${flag}" == "var-file" ]]; then
            TERRAFORM_VARIABLE_ARGS+=("${argument}" "${args[i + 1]}")
          fi
          i=$((i + 1))
          ;;
        var=*|var-file=*)
          TERRAFORM_VARIABLE_ARGS+=("${argument}")
          ;;
      esac
      continue
    fi
    if [[ "${command}" != "apply" || "$((i + 1))" -ne "${#args[@]}" || ! -f "${argument}" ]]; then
      echo "deploy: expected at most one existing saved plan, after all apply options." >&2
      return 1
    fi
    saved_plan_index="${i}"
  done
  if [[ "${end_options}" == "1" && "${saved_plan_index}" -lt 0 ]]; then
    echo "deploy: -- is only supported before a saved plan path." >&2
    return 1
  fi
}

terraform_console_string() {
  local expression="$1"
  shift
  local raw

  if ! raw="$(
    printf '%s\n' "${expression}" |
      terraform console -no-color "$@" 2>/dev/null
  )"; then
    return 1
  fi
  python3 - "${raw}" <<'PY'
import json
import sys

value = json.loads(sys.argv[1])
if not isinstance(value, str):
    raise SystemExit(1)
print(value)
PY
}

effective_candidate_configuration() {
  local candidate_status
  if ! candidate_status="$(
    terraform_console_string \
      'var.api_candidate_revision_suffix == "" && !var.api_isolated_staging ? "unset" : "configured"' \
      ${TERRAFORM_VARIABLE_ARGS[@]+"${TERRAFORM_VARIABLE_ARGS[@]}"}
  )"; then
    echo "deploy: Terraform could not prove the effective API candidate suffix." >&2
    return 1
  fi
  if [[ "${candidate_status}" != "unset" ]]; then
    echo "deploy: ordinary operations require an empty API candidate suffix and disabled isolated staging." >&2
    return 1
  fi
}

effective_copilot_configuration() {
  effective_candidate_configuration
  if ! requested_rollout_mode="$(
    terraform_console_string \
      "var.copilot_rollout_mode" \
      ${TERRAFORM_VARIABLE_ARGS[@]+"${TERRAFORM_VARIABLE_ARGS[@]}"}
  )"; then
    echo "deploy: Terraform could not prove the effective Copilot rollout mode." >&2
    return 1
  fi
  requested_rollout_mode="$(
    printf '%s' "${requested_rollout_mode}" | tr '[:upper:]' '[:lower:]'
  )"
  if [[ ! "${requested_rollout_mode}" =~ ^(compatibility|shadow|canary|default)$ ]]; then
    echo "deploy: Terraform returned an invalid effective Copilot rollout mode." >&2
    return 1
  fi
  if ! requested_api_image_digest="$(
    terraform_console_string \
      "var.api_image_digest" \
      ${TERRAFORM_VARIABLE_ARGS[@]+"${TERRAFORM_VARIABLE_ARGS[@]}"}
  )"; then
    echo "deploy: Terraform could not prove the effective API image digest." >&2
    return 1
  fi
}

reject_terraform_cli_args() {
  local name
  local names=(
    TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_console
  )

  case "${command}" in
    destroy) names+=(TF_CLI_ARGS_destroy) ;;
    import) names+=(TF_CLI_ARGS_import) ;;
    validate) names+=(TF_CLI_ARGS_validate) ;;
    *) names+=(TF_CLI_ARGS_plan TF_CLI_ARGS_apply TF_CLI_ARGS_show TF_CLI_ARGS_output) ;;
  esac
  # State commands can inject backend or legacy state options; reject them too.
  names+=(TF_CLI_ARGS_state TF_CLI_ARGS_state_list)
  for name in "${names[@]}"; do
    if [[ -n "${!name:-}" ]]; then
      echo "deploy: ${name} is not supported for this operation; pass arguments explicitly." >&2
      return 1
    fi
  done
}

# Terraform state lives at one fixed absolute path outside every checkout
# (AIOPS_TF_STATE_PATH or a backend.local.hcl file). The legacy -state options
# would silently act on a different file, and -lock=false removes the only
# protection against concurrent local writers.
reject_legacy_state_args() {
  local argument flag skip_value=0

  for argument in "$@"; do
    if [[ "${skip_value}" == "1" ]]; then
      skip_value=0
      continue
    fi
    # Everything after -- is a saved plan path, not an option.
    [[ "${argument}" == "--" ]] && return 0
    case "${argument}" in
      -state|-state=*|--state|--state=*|\
      -state-out|-state-out=*|--state-out|--state-out=*|\
      -backup|-backup=*|--backup|--backup=*)
        echo "deploy: ${argument%%=*} is not supported; state lives at the fixed local state path (AIOPS_TF_STATE_PATH)." >&2
        return 1
        ;;
      -lock=0|-lock=f|-lock=F|-lock=false|-lock=False|-lock=FALSE|\
      --lock=0|--lock=f|--lock=F|--lock=false|--lock=False|--lock=FALSE)
        if [[ "${command}" != "plan" && "${command}" != "output" ]]; then
          echo "deploy: ${argument} is not supported for ${command}; the state lock must stay enabled." >&2
          return 1
        fi
        ;;
    esac
    if [[ "${argument}" == -?* && "${argument}" != *=* ]]; then
      flag="${argument#-}"
      flag="${flag#-}"
      case "${flag}" in
        var|var-file|target|replace|invoke|parallelism|lock-timeout|policies|generate-config-out|out|config)
          skip_value=1 ;;
      esac
    fi
  done
}

# Resolves and validates the one fixed state path shared by every checkout on
# this machine. See docs/runbooks/terraform-local-state.md. The path comes from
# AIOPS_TF_STATE_PATH, or from the single `path = "..."` setting of
# AIOPS_TF_BACKEND_CONFIG (absolute file) or infra/terraform/backend.local.hcl.
# It must be absolute, outside this and every other checkout of the repository,
# in an owner-only (0700) directory; an existing state file must be owner-only
# (0600) and not a symlink.
state_path=""

resolve_state_path() {
  local config="${AIOPS_TF_BACKEND_CONFIG:-}" explicit="${AIOPS_TF_STATE_PATH:-}"

  if [[ -n "${explicit}" && -n "${config}" ]]; then
    echo "deploy: set only one of AIOPS_TF_STATE_PATH and AIOPS_TF_BACKEND_CONFIG." >&2
    return 1
  fi
  if [[ -z "${explicit}" && -z "${config}" && -f "${tf_dir}/backend.local.hcl" ]]; then
    config="${tf_dir}/backend.local.hcl"
  fi
  if [[ -z "${explicit}" && -z "${config}" ]]; then
    echo "deploy: no Terraform state path configured. Set AIOPS_TF_STATE_PATH to an absolute path outside every checkout," >&2
    echo "deploy: or copy infra/terraform/backend.local.hcl.example to backend.local.hcl; see docs/runbooks/terraform-local-state.md." >&2
    return 1
  fi
  state_path="$(validate_state_path "${explicit}" "${config}")" || return 1
}

# Prints the validated, symlink-resolved state path; errors go to stderr.
validate_state_path() {
  python3 -I - "$1" "$2" "${repo_root}" <<'PY'
import os
import re
import subprocess
import sys

explicit, config, repo_root = sys.argv[1:4]


def fail(message):
    print(f"deploy: {message}", file=sys.stderr)
    sys.exit(1)


def strip_comments(text):
    out, i, in_string = [], 0, False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            out.append(ch)
        elif text.startswith("/*", i):
            fail(f"block comments are not supported in {config}; use # comments.")
        elif ch == "#" or text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)


if config:
    if not os.path.isabs(config):
        fail("AIOPS_TF_BACKEND_CONFIG must be an absolute path.")
    if not os.path.isfile(config):
        fail(f"Terraform backend configuration {config} not found.")
    with open(config, encoding="utf-8") as handle:
        lines = [line.strip() for line in strip_comments(handle.read()).splitlines()]
    settings = {}
    for line in filter(None, lines):
        match = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"([^"\\]*)"', line)
        if not match or match.group(1) in settings:
            fail(f"{config} must contain only a single path = \"/absolute/path\" setting.")
        settings[match.group(1)] = match.group(2)
    if set(settings) != {"path"}:
        fail(f"{config} must contain only a single path = \"/absolute/path\" setting.")
    raw = settings["path"]
else:
    raw = explicit

if not raw or "\0" in raw or "\n" in raw:
    fail("the Terraform state path is empty or malformed.")
if not raw.startswith("/"):
    fail("the Terraform state path must be absolute; a relative path would resolve inside the checkout.")
if ".." in raw.split("/"):
    fail("the Terraform state path must not contain '..' components.")

directory, name = os.path.split(raw.rstrip("/"))
if not name:
    fail("the Terraform state path must name a file.")
if not os.path.isdir(directory):
    fail(f"state directory {directory} does not exist; create it with: install -d -m 700 {directory}")
resolved_dir = os.path.realpath(directory)
resolved = os.path.join(resolved_dir, name)

checkouts = {os.path.realpath(repo_root)}
try:
    listing = subprocess.run(
        ["git", "-C", repo_root, "worktree", "list", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout
    checkouts.update(
        os.path.realpath(line[len("worktree "):])
        for line in listing.splitlines()
        if line.startswith("worktree ")
    )
except (OSError, subprocess.CalledProcessError):
    pass
for checkout in checkouts:
    if resolved == checkout or resolved.startswith(checkout + os.sep):
        fail(f"the Terraform state path {resolved} is inside the checkout {checkout}; use a path outside every checkout.")

# Also refuse any other git checkout (for example an independent clone), where
# `git add` could pick the state up.
ancestor = resolved_dir
while True:
    if os.path.lexists(os.path.join(ancestor, ".git")):
        fail(f"the Terraform state path {resolved} is inside the git checkout {ancestor}; use a directory outside every git checkout.")
    parent = os.path.dirname(ancestor)
    if parent == ancestor:
        break
    ancestor = parent

dir_stat = os.stat(resolved_dir)
if dir_stat.st_uid != os.geteuid() or dir_stat.st_mode & 0o077:
    fail(f"state directory {resolved_dir} must be owned by you and owner-only (chmod 700).")
if os.path.lexists(resolved):
    if os.path.islink(resolved) or not os.path.isfile(resolved):
        fail(f"{resolved} must be a regular file, not a symlink.")
    file_stat = os.stat(resolved)
    if file_stat.st_uid != os.geteuid() or file_stat.st_mode & 0o077:
        fail(f"state file {resolved} must be owned by you and owner-only (chmod 600).")
print(resolved)
PY
}

# A state file left inside the checkout is a stale second copy that the implicit
# local backend would pick up instead of the fixed state.
reject_in_checkout_state() {
  if compgen -G "${tf_dir}/terraform.tfstate*" >/dev/null; then
    echo "deploy: Terraform state files exist inside the checkout (${tf_dir}/terraform.tfstate*)." >&2
    echo "deploy: move them out of the checkout (for example into the protected archive) before continuing; they are never the authoritative state." >&2
    return 1
  fi
}

# A non-default workspace moves state to terraform.tfstate.d/ inside the checkout.
reject_workspace_override() {
  local selected="${TF_WORKSPACE:-}" environment_file="${TF_DATA_DIR:-.terraform}/environment"

  if [[ -z "${selected}" && -f "${environment_file}" ]]; then
    selected="$(<"${environment_file}")"
  fi
  if [[ -n "${selected}" && "${selected}" != "default" ]]; then
    echo "deploy: Terraform workspace '${selected}' is not supported; state uses the default workspace at the fixed state path." >&2
    return 1
  fi
}

# Arguments of an explicit `init` that skip the backend need no state path.
init_skips_backend() {
  local argument
  for argument in "$@"; do
    case "${argument}" in
      -backend=false|--backend=false) return 0 ;;
    esac
  done
  return 1
}

reject_backend_config_args() {
  local argument backend_flags=0
  for argument in "$@"; do
    case "${argument}" in
      -backend-config|-backend-config=*|--backend-config|--backend-config=*)
        echo "deploy: ${argument%%=*} is not supported; set AIOPS_TF_STATE_PATH or backend.local.hcl instead." >&2
        return 1
        ;;
      -backend|--backend|-backend=*|--backend=*) backend_flags=$((backend_flags + 1)) ;;
    esac
  done
  # Terraform takes the last -backend value, so a repeated flag could undo -backend=false.
  if [[ "${backend_flags}" -gt 1 ]]; then
    echo "deploy: pass -backend at most once." >&2
    return 1
  fi
}

prepare_local_state() {
  resolve_state_path
  reject_in_checkout_state
  reject_workspace_override
}

# The checkout's recorded backend must be the local backend at the resolved path;
# otherwise Terraform would operate on a different (or in-checkout) state.
verify_recorded_backend() {
  local marker="${TF_DATA_DIR:-.terraform}/terraform.tfstate"

  if ! python3 -I - "${marker}" "${state_path}" <<'PY'
import json
import sys

marker, expected = sys.argv[1:3]
try:
    backend = json.load(open(marker, encoding="utf-8")).get("backend") or {}
except (OSError, ValueError, AttributeError):
    sys.exit(1)
config = backend.get("config") or {}
if backend.get("type") != "local" or config.get("path") != expected or config.get("workspace_dir"):
    sys.exit(1)
PY
  then
    echo "deploy: the initialized backend in ${marker} is not the local backend at ${state_path}." >&2
    echo "deploy: re-initialize it with: infra/scripts/deploy.sh init -reconfigure" >&2
    return 1
  fi
}

# Terraform writes the configured backend to <data dir>/terraform.tfstate. An
# existing but empty data directory, or one left by `init -backend=false`, is not
# an initialized backend.
terraform_initialized() {
  [[ -f "${TF_DATA_DIR:-.terraform}/terraform.tfstate" ]]
}

ensure_terraform_initialized() {
  if [[ "${command}" == "validate" ]]; then
    terraform_initialized || terraform init -backend=false -input=false
    return 0
  fi
  if ! terraform_initialized; then
    terraform init -input=false "-backend-config=path=${state_path}"
  fi
  verify_recorded_backend
}

# An empty result usually means a mistyped state path or a state that was never
# copied to the fixed path, and a plan/apply would then try to recreate existing
# resources. A genuine first-time state must be requested explicitly.
require_migrated_state() {
  local addresses=""

  # `terraform state list` fails (rather than listing nothing) when the file is absent.
  if [[ -e "${state_path}" ]] && ! addresses="$(terraform state list)"; then
    echo "deploy: could not list Terraform state; resolve the Terraform error above (for example re-run init) before continuing." >&2
    return 1
  fi
  if [[ -n "${AIOPS_TF_EXPECTED_STATE_ADDRESS:-}" ]] &&
    ! printf '%s\n' "${addresses}" | grep -Fxq -- "${AIOPS_TF_EXPECTED_STATE_ADDRESS}"; then
    echo "deploy: expected resource ${AIOPS_TF_EXPECTED_STATE_ADDRESS} is not in the Terraform state; wrong state path or stale state." >&2
    return 1
  fi
  if [[ -z "${addresses}" ]]; then
    if [[ "${AIOPS_TF_BOOTSTRAP_EMPTY_STATE:-}" == "1" ]]; then
      echo "deploy: WARNING: Terraform state is empty; continuing because AIOPS_TF_BOOTSTRAP_EMPTY_STATE=1." >&2
      return 0
    fi
    echo "deploy: Terraform state at ${state_path} is empty. Check the state path and that the existing state was copied there; set AIOPS_TF_BOOTSTRAP_EMPTY_STATE=1 only for a genuine first-time deployment." >&2
    return 1
  fi
}

# Hashed, timestamped copy of the state before any state-changing command. The
# newest AIOPS_TF_BACKUP_KEEP (default 20) copies are kept in backups/ next to
# the state file. Restore: docs/runbooks/terraform-local-state.md.
#
# It first takes an advisory lock for the rest of this deploy.sh run, so two
# deploy.sh writers on this machine cannot interleave between the backup and
# Terraform's own state lock. It does not stop direct `terraform` runs.
lock_state_for_writing() {
  local lock_file="$(dirname "${state_path}")/.deploy.lock"

  exec 8>"${lock_file}"
  if ! python3 -I -c 'import fcntl; fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)' 2>/dev/null; then
    echo "deploy: another deploy.sh state-changing command holds ${lock_file}; wait for it to finish." >&2
    return 1
  fi
}

backup_state() {
  lock_state_for_writing
  if [[ ! -f "${state_path}" ]]; then
    echo "deploy: no state file at ${state_path} yet; nothing to back up."
    return 0
  fi
  python3 -I - "${state_path}" "${AIOPS_TF_BACKUP_KEEP:-20}" <<'PY'
import datetime
import hashlib
import os
import re
import sys

state, keep = sys.argv[1], sys.argv[2]


def fail(message):
    print(f"deploy: {message}", file=sys.stderr)
    sys.exit(1)


if not keep.isdigit() or int(keep) < 1:
    fail("AIOPS_TF_BACKUP_KEEP must be a positive integer.")
keep = int(keep)
base = os.path.basename(state)
directory = os.path.join(os.path.dirname(state), "backups")
os.makedirs(directory, mode=0o700, exist_ok=True)
info = os.stat(directory)
if os.path.islink(directory) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
    fail(f"{directory} must be an owner-only (0700) directory.")

with open(state, "rb") as handle:
    data = handle.read()
digest = hashlib.sha256(data).hexdigest()
stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
target = os.path.join(directory, f"{base}.{stamp}.{digest}")
try:
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    descriptor = None
if descriptor is not None:
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
with open(target, "rb") as handle:
    if hashlib.sha256(handle.read()).hexdigest() != digest:
        fail(f"state backup {target} does not match the state hash; aborting.")

pattern = re.compile(re.escape(base) + r"\.\d{8}T\d{6}Z\.[0-9a-f]{64}")
others = sorted(
    name
    for name in os.listdir(directory)
    if pattern.fullmatch(name) and os.path.join(directory, name) != target
)
# The backup just taken is always the newest, whatever its timestamp ordering.
for name in others[: max(len(others) + 1 - keep, 0)]:
    os.unlink(os.path.join(directory, name))
if not os.path.isfile(target):
    fail(f"state backup {target} was removed during pruning; aborting.")
print(f"deploy: state backed up to {target}")
PY
}

# Terraform creates state, backup and plan files with the caller's umask; keep
# them owner-only so the state's plaintext secrets are not group/world readable.
terraform() {
  ( umask 077; command terraform "$@" )
}

cd "${tf_dir}"

case "${command}" in
  plan|apply|destroy|import|output) reject_legacy_state_args "$@" ;;
esac
if [[ "${command}" != "fmt" ]]; then
  reject_terraform_cli_args
fi
case "${command}" in
  plan|apply|destroy|import|output) prepare_local_state ;;
  init)
    reject_backend_config_args "$@"
    if ! init_skips_backend "$@"; then
      prepare_local_state
    fi
    ;;
esac

if [[ "${command}" == "plan" || "${command}" == "apply" ]]; then
  inspect_plan_apply_args "$@"
  ensure_terraform_initialized
  # The candidate/isolated-staging refusal comes first so it is the first Terraform
  # evaluation of an ordinary operation; the state gate follows before any change.
  effective_copilot_configuration
  require_migrated_state
  if [[ "${requested_rollout_mode}" == "canary" ]] ||
    [[ "${requested_rollout_mode}" == "default" ]]; then
    api_authorization_release=1
  fi
fi

collect_variable_args() {
  TERRAFORM_VARIABLE_ARGS=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -var|--var|-var-file|--var-file)
        if [[ $# -lt 2 ]]; then
          echo "deploy: $1 requires a value." >&2
          return 1
        fi
        TERRAFORM_VARIABLE_ARGS+=("$1" "$2")
        shift 2 ;;
      -var=*|--var=*|-var-file=*|--var-file=*)
        TERRAFORM_VARIABLE_ARGS+=("$1")
        shift ;;
      *) shift ;;
    esac
  done
}

validate_api_authorization_target() {
  local args=("$@")
  local target="" target_count=0 i

  for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[i]}" in
      -destroy|--destroy|-destroy=*|--destroy=*|\
      -replace|--replace|-replace=*|--replace=*|\
      -refresh-only|--refresh-only|-refresh-only=*|--refresh-only=*|\
      -refresh=*|--refresh=*)
        echo "deploy: ${args[i]} is not permitted for an API authorization release." >&2
        return 1
        ;;
      -target|--target)
        target="${args[i + 1]:-}"
        if [[ -z "${target}" ]]; then
          echo "deploy: ${args[i]} requires a resource address." >&2
          return 1
        fi
        target_count=$((target_count + 1))
        i=$((i + 1))
        ;;
      -target=*|--target=*)
        target="${args[i]#*=}"
        if [[ -z "${target}" ]]; then
          echo "deploy: ${args[i]%%=*} requires a resource address." >&2
          return 1
        fi
        target_count=$((target_count + 1))
        ;;
    esac
  done

  if [[ "${target_count}" -ne 1 || "${target}" != "azurerm_container_app.api" ]]; then
    echo "deploy: API authorization release requires exactly one Terraform target: azurerm_container_app.api." >&2
    return 1
  fi
}

api_compatibility_args() {
  local args=("$@")
  local i

  API_COMPATIBILITY_ARGS=()
  for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[i]}" in
      -var)
        if [[ "${args[i + 1]:-}" == copilot_rollout_mode=* ]]; then
          i=$((i + 1))
          continue
        fi
        API_COMPATIBILITY_ARGS+=("${args[i]}")
        if [[ -n "${args[i + 1]:-}" ]]; then
          API_COMPATIBILITY_ARGS+=("${args[i + 1]}")
          i=$((i + 1))
        fi
        ;;
      -var=copilot_rollout_mode=*)
        ;;
      *)
        API_COMPATIBILITY_ARGS+=("${args[i]}")
        ;;
    esac
  done
  API_COMPATIBILITY_ARGS+=("-var=copilot_rollout_mode=compatibility")
}

api_digest_args() {
  local digest="$1"
  shift
  local args=("$@")
  local i

  API_DIGEST_ARGS=()
  for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[i]}" in
      -var)
        if [[ "${args[i + 1]:-}" == api_image_digest=* ]]; then
          i=$((i + 1))
          continue
        fi
        API_DIGEST_ARGS+=("${args[i]}")
        if [[ -n "${args[i + 1]:-}" ]]; then
          API_DIGEST_ARGS+=("${args[i + 1]}")
          i=$((i + 1))
        fi
        ;;
      -var=api_image_digest=*)
        ;;
      *)
        API_DIGEST_ARGS+=("${args[i]}")
        ;;
    esac
  done
  API_DIGEST_ARGS+=("-var=api_image_digest=${digest}")
}

apply_api_compatibility_hold() {
  api_compatibility_args "$@"
  terraform apply -input=false "${API_COMPATIBILITY_ARGS[@]}"
}

restore_and_verify_api_compatibility() {
  local expected_image="$1"
  shift
  if ! apply_api_compatibility_hold "$@" ||
    ! validate_running_api_revision compatibility 0 "${expected_image}"; then
    echo "deploy: automatic compatibility hold could not be verified; keep promotion blocked and intervene immediately." >&2
    return 1
  fi
}

# CLI var files take precedence over auto-tfvars and earlier user flags. Keep
# the selected setup bindings in a private temporary file, not process args.
reviewed_plan_file=""
case "${command}" in
  plan|apply|destroy|import|isolated-api-staging)
    setup_vars_file="$(mktemp "${TMPDIR:-/tmp}/aiops-setup-vars.XXXXXXXX.tfvars.json")"
    cleanup_setup_files() {
      local cleanup_status=0
      rm -f -- "${setup_vars_file}" || cleanup_status=1
      if [[ -n "${reviewed_plan_file}" ]]; then
        rm -f -- "${reviewed_plan_file}" || cleanup_status=1
      fi
      if [[ "${cleanup_status}" -ne 0 ]]; then
        echo "deploy: temporary-file cleanup failed; Terraform may already have applied" >&2
        exit 1
      fi
    }
    trap cleanup_setup_files EXIT
    python3 -c '
import json
import os
import sys
names = ("subscription_id", "tenant_id", "client_id", "client_secret",
         "entra_web_client_id", "entra_api_audience", "entra_api_user_scope", "entra_grants_json",
         "entra_data_agent_obo_audience", "entra_data_agent_obo_user_scope",
         "fabric_workspace_owner_object_id", "fabric_workspace_provisioning_group_object_id")
optional = ("deployer_object_id", "apim_publisher_email", "apim_name",
            "foundry_model_capacity", "agent_orchestration_mode", "nvd_api_key")
values = {name: os.environ["TF_VAR_" + name] for name in names}
values["enable_fabric_data_agent_obo_identity_attachment"] = (
    os.environ["TF_VAR_enable_fabric_data_agent_obo_identity_attachment"] == "true"
)
values["enable_fabric_data_agent_delegation_check"] = (
    os.environ["TF_VAR_enable_fabric_data_agent_delegation_check"] == "true"
)
values["api_candidate_revision_suffix"] = ""
values["api_isolated_staging"] = False
values.update({name: os.environ["TF_VAR_" + name] for name in optional
               if "TF_VAR_" + name in os.environ})
json.dump(values, sys.stdout)
' >"${setup_vars_file}"
    ;;
esac

if [[ "${command}" == "isolated-api-staging" ]]; then
  python3 -EsB "${repo_root}/infra/scripts/isolated_api_staging.py" \
    "$@" "-var-file=${setup_vars_file}"
  exit
fi

# Pointing Container Apps at a tag that was never pushed produces a revision
# stuck in ActivationFailed with MANIFEST_UNKNOWN, so verify the images exist
# before Terraform rewrites the container image.
verify_images_exist() {
  local args=("$@")
  local deploy_images="" image_tag="" i

  if [[ "${api_authorization_release}" == "1" ]]; then
    if [[ ! "${requested_api_image_digest:-}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
      echo "deploy: API authorization release requires an immutable api_image_digest." >&2
      exit 1
    fi
    return 0
  fi

  for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[i]}" in
      -var) case "${args[i + 1]:-}" in
              deploy_images=*) deploy_images="${args[i + 1]#deploy_images=}" ;;
              image_tag=*) image_tag="${args[i + 1]#image_tag=}" ;;
            esac ;;
      -var=deploy_images=*) deploy_images="${args[i]#-var=deploy_images=}" ;;
      -var=image_tag=*) image_tag="${args[i]#-var=image_tag=}" ;;
    esac
  done

  # CLI flags win, but terraform.tfvars is the normal source of truth (it is
  # written by build-and-push.sh). Without this fallback a plain `apply` did
  # no verification at all, so a stale or half-pushed tag sailed through.
  local tfvars="${tf_dir}/terraform.tfvars"
  if [[ -f "${tfvars}" ]]; then
    [[ -n "${deploy_images}" ]] || deploy_images="$(
      awk -F'=' '/^[ \t]*deploy_images[ \t]*=/ {gsub(/[ \t"]/,"",$2); print $2}' "${tfvars}" | tail -1)"
    [[ -n "${image_tag}" ]] || image_tag="$(
      awk -F'=' '/^[ \t]*image_tag[ \t]*=/ {gsub(/[ \t"]/,"",$2); print $2}' "${tfvars}" | tail -1)"
  fi

  [[ "${deploy_images}" == "true" && -n "${image_tag}" ]] || return 0
  command -v az >/dev/null 2>&1 || return 0

  local registry
  registry="$(cd "${tf_dir}" && terraform output -raw container_registry 2>/dev/null || true)"
  [[ -n "${registry}" ]] || return 0

  local repo missing=()
  for repo in aiops-api aiops-web mcp-server azure-mcp; do
    if ! az acr repository show \
      --name "${registry%%.*}" \
      --image "${repo}:${image_tag}" >/dev/null 2>&1; then
      missing+=("${repo}:${image_tag}")
    fi
  done

  if [[ "${#missing[@]}" -gt 0 ]]; then
    echo "deploy: image(s) not found in ${registry}: ${missing[*]}" >&2
    echo "deploy: build them first with" >&2
    echo "  ./infra/scripts/build-and-push.sh ${image_tag}" >&2
    exit 1
  fi
}

if [[ "${api_authorization_release}" == "1" ]]; then
  case "${command}" in
    plan|apply)
      if [[ "${saved_plan_index}" -ge 0 ]]; then
        echo "deploy: API authorization releases cannot replay a saved plan; use the two-apply workflow." >&2
        exit 1
      fi
      validate_api_authorization_target "$@"
      ;;
  esac
fi

artifact_dir="${AIOPS_DEPLOY_ARTIFACT_DIR:-${repo_root}/.deploy-artifacts}"
capture_apim_snapshot() {
  [[ "${AIOPS_CAPTURE_APIM_SNAPSHOT:-true}" == "true" ]] || return 0
  command -v az >/dev/null 2>&1 || return 0
  local rg apim api snapshot_dir
  rg="$(terraform output -raw resource_group_name 2>/dev/null || true)"
  apim="${APIM_NAME:-$(terraform output -raw apim_name 2>/dev/null || true)}"
  api="${AIOPS_APIM_API_NAME:-$(terraform output -raw apim_api_name 2>/dev/null || true)}"
  [[ -n "${rg}" && -n "${apim}" && -n "${api}" ]] || return 0
  az apim show --resource-group "${rg}" --name "${apim}" >/dev/null 2>&1 || return 0
  snapshot_dir="${artifact_dir}/apim/$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "${snapshot_dir}"
  umask 077
  printf '%s\n' "resource_group=${rg}" "apim_name=${apim}" \
    "api_name=${api}" "captured_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    >"${snapshot_dir}/metadata.txt"
  az apim api show --resource-group "${rg}" --service-name "${apim}" \
    --api-id "${api}" --output json >"${snapshot_dir}/api.json" 2>/dev/null || true
  az apim api policy show --resource-group "${rg}" --service-name "${apim}" \
    --api-id "${api}" --format rawxml >"${snapshot_dir}/api-policy.xml" 2>/dev/null || true
  az apim api operation policy show --resource-group "${rg}" --service-name "${apim}" \
    --api-id "${api}" --operation-id mcp --format rawxml \
    >"${snapshot_dir}/operation-policy.xml" 2>/dev/null || true
  printf '%s\n' "${snapshot_dir}"
}

# Terraform can report success while the Container Apps revision still serves
# the previous image (a failed revision rollout does not fail the apply), so
# confirm what is actually running matches the tag that was just deployed.
report_running_images() {
  command -v az >/dev/null 2>&1 || return 0
  local tfvars="${tf_dir}/terraform.tfvars" expected rg name_
  local -a pinned=()
  [[ -f "${tfvars}" ]] || return 0
  expected="$(awk -F'=' '/^[ \t]*image_tag[ \t]*=/ {gsub(/[ \t"]/,"",$2); print $2}' "${tfvars}" | tail -1)"
  # An app may be pinned to a digest instead of the tag.
  for name_ in api web mcp_server azure_mcp; do
    name_="$(awk -F'=' -v key="${name_}_image_digest" '$1 ~ "^[ \t]*" key "[ \t]*$" {sub(/#.*/,"",$2); gsub(/[ \t"]/,"",$2); print $2}' "${tfvars}" | tail -1)"
    [[ -z "${name_}" ]] || pinned+=("@${name_}")
  done
  [[ -n "${expected}" ]] || return 0
  rg="$(terraform output -raw resource_group_name 2>/dev/null || true)"
  [[ -n "${rg}" ]] || return 0

  echo
  echo "deploy: waiting for revisions to serve ${expected}..."

  # A Container Apps rollout takes roughly a minute to activate, so poll
  # rather than reading once -- checking immediately after apply would report
  # drift on every single successful deploy.
  local attempt drift=1 report="" suffix matched
  for attempt in $(seq 1 20); do
    drift=0
    report=""
    while IFS=$'\t' read -r name image; do
      [[ -n "${name}" ]] || continue
      matched=0
      for suffix in ":${expected}" ${pinned[@]+"${pinned[@]}"}; do
        [[ "${image}" != *"${suffix}" ]] || matched=1
      done
      if [[ "${matched}" -eq 1 ]]; then
        report+="  ok    ${name} -> ${image##*/}"$'\n'
      else
        report+="  DRIFT ${name} -> ${image##*/}"$'\n'
        drift=1
      fi
    done < <(az containerapp list -g "${rg}" \
      --query "[].[name,properties.template.containers[0].image]" -o tsv 2>/dev/null)

    [[ "${drift}" -eq 0 ]] && break
    sleep 15
  done

  printf '%s' "${report}"

  if [[ "${drift}" -eq 1 ]]; then
    echo "deploy: a revision is not serving ${expected} after 5m; check status with" >&2
    echo "  az containerapp revision list -g ${rg} -n <app> -o table" >&2
    return 1
  fi
  echo "deploy: all apps serving ${expected}."
}

validate_running_api_revision() {
  command -v az >/dev/null 2>&1 || return 1
  local expected_mode="$1" expected_percentage="$2" expected="${3:-}"
  local rg app attempt actual_revision="" actual_image="" actual_mode=""
  local actual_percentage=""
  local actual_resource_id
  if [[ -z "${expected}" ]]; then
    expected="$(terraform output -raw api_image 2>/dev/null || true)"
  fi
  rg="$(terraform output -raw resource_group_name 2>/dev/null || true)"
  app="$(terraform output -raw api_app_name 2>/dev/null || true)"
  if [[ ! "${expected}" =~ @sha256:[0-9a-f]{64}$ ]] ||
    [[ -z "${rg}" || -z "${app}" ]]; then
    echo "deploy: external API digest validation lacks immutable expected image or target." >&2
    return 1
  fi

  actual_resource_id="$(
    az containerapp show --subscription "${ARM_SUBSCRIPTION_ID}" \
      --resource-group "${rg}" --name "${app}" --query id --output tsv \
      2>/dev/null || true
  )"
  if [[ -z "${actual_resource_id}" ]]; then
    echo "deploy: external API digest validation could not resolve the API container app." >&2
    return 1
  fi

  for attempt in $(seq 1 20); do
    actual_revision=""
    actual_image=""
    actual_mode=""
    actual_percentage=""
    IFS=$'\t' read -r actual_revision actual_image actual_mode actual_percentage < <(
      az containerapp revision list --subscription "${ARM_SUBSCRIPTION_ID}" \
        --resource-group "${rg}" --name "${app}" --output json 2>/dev/null |
        python3 -c '
import json
import sys

revisions = json.load(sys.stdin)
active_revisions = [
    revision
    for revision in revisions
    if revision.get("properties", {}).get("active")
    and revision.get("properties", {}).get("healthState") == "Healthy"
]
if len(active_revisions) > 1:
    # Retained rollback targets stay active and healthy at zero traffic.
    serving = [
        revision
        for revision in active_revisions
        if revision["properties"].get("trafficWeight") != 0
    ]
    if len(serving) == 1 and serving[0]["properties"].get("trafficWeight") == 100:
        active_revisions = serving
active = active_revisions[0] if len(active_revisions) == 1 else {}
container = (
    active.get("properties", {})
    .get("template", {})
    .get("containers", [{}])[0]
)
environment = {
    item.get("name"): item.get("value", "")
    for item in container.get("env", [])
}
print(
    active.get("name", ""),
    container.get("image", ""),
    environment.get("AIOPS_COPILOT_ROLLOUT_MODE", ""),
    environment.get("AIOPS_COPILOT_CANARY_PERCENTAGE", ""),
    sep="\t",
)
' 2>/dev/null || true
    ) || true
    if [[ -n "${actual_revision}" ]] &&
      [[ "${actual_image}" == "${expected}" ]] &&
      [[ "${actual_mode}" == "${expected_mode}" ]] &&
      [[ "${actual_percentage}" == "${expected_percentage}" ]]; then
      break
    fi
    sleep 15
  done
  if [[ -z "${actual_revision}" ]] ||
    [[ "${actual_image}" != "${expected}" ]] ||
    [[ "${actual_mode}" != "${expected_mode}" ]] ||
    [[ "${actual_percentage}" != "${expected_percentage}" ]]; then
    echo "deploy: platform admission denied; active healthy API revision does not match ${expected}, mode ${expected_mode}, percentage ${expected_percentage}." >&2
    return 1
  fi
  echo "deploy: platform admission confirmed active immutable API revision ${actual_revision}, image ${expected}, mode ${expected_mode}, percentage ${expected_percentage}."
}

apply_api_authorization_release() {
  local args=("$@")
  local rollout_json requested_mode requested_percentage applied_api_image
  local captured_api_image captured_api_digest applied_api_digest
  local requested_rollout_valid=0
  local bound_args=()

  echo "deploy: staging immutable API digest in compatibility mode (zero canonical canary)..."
  if ! apply_api_compatibility_hold "${args[@]}"; then
    echo "deploy: compatibility staging failed; restoring the compatibility hold." >&2
    if ! restore_and_verify_api_compatibility "" "${args[@]}"; then
      return 1
    fi
    return 1
  fi
  captured_api_image="$(terraform output -raw api_image 2>/dev/null || true)"
  captured_api_digest="${captured_api_image##*@}"
  if [[ "${captured_api_image}" != *"@${captured_api_digest}" ]] ||
    [[ ! "${captured_api_digest}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    echo "deploy: compatibility staging did not expose an immutable API digest; holding compatibility." >&2
    if ! restore_and_verify_api_compatibility "" "${args[@]}"; then
      return 1
    fi
    return 1
  fi
  api_digest_args "${captured_api_digest}" "${args[@]}"
  bound_args=("${API_DIGEST_ARGS[@]}")
  if ! validate_running_api_revision compatibility 0 "${captured_api_image}"; then
    echo "deploy: staged digest validation failed; holding compatibility." >&2
    if ! restore_and_verify_api_compatibility \
      "${captured_api_image}" "${bound_args[@]}"; then
      return 1
    fi
    return 1
  fi

  echo "deploy: staged digest ${captured_api_digest} admitted; applying the requested API rollout..."
  if ! terraform apply -input=false "${bound_args[@]}"; then
    echo "deploy: authorized rollout apply failed; restoring compatibility hold." >&2
    if ! restore_and_verify_api_compatibility \
      "${captured_api_image}" "${bound_args[@]}"; then
      return 1
    fi
    return 1
  fi

  applied_api_image="$(terraform output -raw api_image 2>/dev/null || true)"
  rollout_json="$(terraform output -json copilot_provider_environment 2>/dev/null || true)"
  requested_mode="$(
    python3 -c 'import json,sys; print(json.load(sys.stdin).get("AIOPS_COPILOT_ROLLOUT_MODE", ""))' \
      <<<"${rollout_json}" 2>/dev/null || true
  )"
  requested_percentage="$(
    python3 -c 'import json,sys; print(json.load(sys.stdin).get("AIOPS_COPILOT_CANARY_PERCENTAGE", ""))' \
      <<<"${rollout_json}" 2>/dev/null || true
  )"
  applied_api_digest="$(
    python3 -c 'import json,sys; print(json.load(sys.stdin).get("AIOPS_API_IMAGE_DIGEST", ""))' \
      <<<"${rollout_json}" 2>/dev/null || true
  )"
  if [[ "${requested_mode}" == "canary" ]] &&
    [[ "${requested_percentage}" =~ ^([1-9]|10)$ ]]; then
    requested_rollout_valid=1
  elif [[ "${requested_mode}" == "default" ]] &&
    [[ "${requested_percentage}" == "100" ]]; then
    requested_rollout_valid=1
  fi
  if [[ "${requested_rollout_valid}" != "1" ]] ||
    [[ "${applied_api_image}" != "${captured_api_image}" ]] ||
    [[ "${applied_api_digest}" != "${captured_api_digest}" ]] ||
    ! validate_running_api_revision \
      "${requested_mode}" "${requested_percentage}" "${captured_api_image}"; then
    echo "deploy: authorized rollout validation failed; restoring compatibility hold." >&2
    if ! restore_and_verify_api_compatibility \
      "${captured_api_image}" "${bound_args[@]}"; then
      return 1
    fi
    return 1
  fi
}

publish_governed_remediation_catalog() {
  # The setup orchestrator creates the Fabric config from apply-time IDs.
  if [[ "${AIOPS_DEFER_CATALOG_PUBLICATION:-false}" == "true" ]]; then
    echo "deploy: catalog publication explicitly deferred; run setup-platform.py --stage fabric --apply."
    return 0
  fi
  if [[ "${AIOPS_SKIP_FABRIC_PUBLISH:-false}" == "true" || "${AIOPS_SKIP_FABRIC_PUBLISH:-false}" == "1" ]]; then
    echo "deploy: skipping governed remediation catalog publication (AIOPS_SKIP_FABRIC_PUBLISH=true)"
    return 0
  fi
  local fabric_state
  fabric_state="$(terraform output -json | python3 -c '
import json, sys
outputs = json.load(sys.stdin)
names = ("fabric_workspace_id", "fabric_lakehouse_id")
if any(name not in outputs or "value" not in outputs[name] for name in names):
    raise SystemExit("deploy: missing Fabric Terraform outputs; cannot verify publication target")
values = [outputs[name]["value"] for name in names]
if all(value is None for value in values):
    print("disabled")
elif all(isinstance(value, str) and value for value in values):
    print("enabled")
else:
    raise SystemExit("deploy: incomplete Fabric Terraform outputs; cannot publish")
')"
  if [[ "${fabric_state}" == "disabled" ]]; then
    echo "deploy: Fabric disabled; no catalog publication is required."
    return 0
  fi
  local python="${AIOPS_PYTHON:-${repo_root}/.venv/bin/python}"
  local fabric_config="${AIOPS_FABRIC_CONFIG:-${repo_root}/.azure/setup/fabric.config.yaml}"

  if [[ ! -x "${python}" ]]; then
    echo "deploy: Python runtime not found at ${python}; cannot publish governed remediation catalog" >&2
    exit 1
  fi
  if [[ ! -f "${fabric_config}" ]]; then
    echo "deploy: Fabric config not found at ${fabric_config}" >&2
    exit 1
  fi
  terraform output -json | "${python}" "${repo_root}/infra/scripts/setup-platform.py" \
    --verify-fabric-config --env-file "${env_file}" --fabric-config "${fabric_config}"

  # The verified file is authoritative for this setup process.
  unset AIOPS_FABRIC_CONFIG_JSON
  export AZURE_CLIENT_SECRET="${ARM_CLIENT_SECRET}"
  export FABRIC_CLIENT_SECRET="${ARM_CLIENT_SECRET}"
  echo
  echo "deploy: publishing governed remediation catalog..."
  PYTHONPATH="${repo_root}/src${PYTHONPATH:+:${PYTHONPATH}}" \
    "${python}" -m onboarding.cli fabric \
      "Publish governed remediation catalog" \
      --config "${fabric_config}"
}

# An explicit `init` carries its own arguments, and `fmt` needs no backend, so
# neither is preceded by an automatic init.
if [[ "${command}" != "init" && "${command}" != "fmt" ]]; then
  ensure_terraform_initialized
fi
case "${command}" in
  plan)
    terraform plan -input=false "$@" \
      "-var-file=${setup_vars_file}"
    ;;
  apply)
    apply_args=("$@")
    if [[ "${saved_plan_index}" -ge 0 ]]; then
      reviewed_plan_file="$(mktemp "${TMPDIR:-/tmp}/aiops-reviewed-plan.XXXXXXXX")"
      cp -- "${apply_args[saved_plan_index]}" "${reviewed_plan_file}"
      # A cloud bookmark names a remote plan; copying it does not bind its bytes.
      if ! python3 -I -c '
import sys
with open(sys.argv[1], "rb") as plan:
    raise SystemExit(plan.read(4) != b"PK\x03\x04")
' "${reviewed_plan_file}"; then
        echo "deploy: saved plan must be a local Terraform plan archive." >&2
        exit 1
      fi
      apply_args[saved_plan_index]="${reviewed_plan_file}"
      terraform show -json "${reviewed_plan_file}" | \
        AZURE_SUBSCRIPTION_ID="${ARM_SUBSCRIPTION_ID}" \
        AZURE_TENANT_ID="${ARM_TENANT_ID}" \
        AZURE_CLIENT_ID="${ARM_CLIENT_ID}" \
        AZURE_CLIENT_SECRET="${ARM_CLIENT_SECRET}" \
        NEXT_PUBLIC_ENTRA_CLIENT_ID="${ENTRA_WEB_CLIENT_ID}" \
        NEXT_PUBLIC_ENTRA_API_SCOPE="${ENTRA_API_USER_SCOPE}" \
        AIOPS_ENTRA_API_AUDIENCE="${ENTRA_API_AUDIENCE}" \
        AIOPS_DATA_AGENT_OBO_AUDIENCE="${DATA_AGENT_OBO_AUDIENCE}" \
        NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE="${DATA_AGENT_OBO_USER_SCOPE}" \
        AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="${DATA_AGENT_OBO_ATTACHMENT}" \
        AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK="${DATA_AGENT_DELEGATION_CHECK}" \
        AIOPS_ENTRA_GRANTS_JSON="${ENTRA_GRANTS_JSON}" \
        AIOPS_DEPLOYER_OBJECT_ID="${deployer_object_id}" \
        AIOPS_APIM_PUBLISHER_EMAIL="${APIM_PUBLISHER_EMAIL}" \
        AIOPS_APIM_NAME="${APIM_NAME}" \
        AIOPS_FOUNDRY_MODEL_CAPACITY="${FOUNDRY_MODEL_CAPACITY}" \
        AIOPS_AGENT_ORCHESTRATION_MODE="${AGENT_ORCHESTRATION_MODE}" \
        AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID="${FABRIC_WORKSPACE_OWNER_OBJECT_ID}" \
        AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID="${FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID}" \
        NVD_API_KEY="${NVD_API_KEY}" \
        python3 "${repo_root}/infra/scripts/deployment_plan_guard.py"
    fi
    backup_state
    verify_images_exist "$@"
    if [[ "${api_authorization_release}" != "1" ]]; then
      capture_apim_snapshot
    fi
    if [[ "${api_authorization_release}" == "1" ]]; then
      apply_api_authorization_release "$@" "-var-file=${setup_vars_file}"
    else
      if [[ -n "${reviewed_plan_file}" ]]; then
        terraform apply -input=false "${apply_args[@]}"
      else
        terraform apply -input=false "$@" \
          "-var-file=${setup_vars_file}"
      fi
      publish_governed_remediation_catalog
      if [[ "${AIOPS_DEFER_CATALOG_PUBLICATION:-false}" != "true" ]]; then
        report_running_images
      else
        echo "deploy: bootstrap revision verification deferred until the image release."
      fi
    fi
    ;;
  destroy)
    collect_variable_args "$@"
    effective_candidate_configuration
    require_migrated_state
    backup_state
    terraform destroy -input=false "$@" \
      "-var-file=${setup_vars_file}"
    ;;
  import)
    # Adopts a resource that already exists in Azure/Fabric into state, so a
    # subsequent apply updates it instead of recreating it.
    import_options=()
    while [[ $# -gt 0 ]]; do
      case "$1" in
        -var|-var-file|-config|-lock-timeout|-parallelism|-state|-state-out|-backup)
          if [[ $# -lt 2 ]]; then
            echo "deploy: $1 requires a value" >&2
            exit 2
          fi
          import_options+=("$1" "$2")
          shift 2 ;;
        -*)
          import_options+=("$1")
          shift ;;
        *) break ;;
      esac
    done
    collect_variable_args ${import_options[@]+"${import_options[@]}"}
    effective_candidate_configuration
    backup_state
    terraform import -input=false ${import_options[@]+"${import_options[@]}"} \
      "-var-file=${setup_vars_file}" "$@"
    ;;
  output)
    # No -var needed: outputs are read from state.
    terraform output "$@"
    ;;
  init)
    if init_skips_backend "$@"; then
      terraform init "$@"
    else
      terraform init -input=false "-backend-config=path=${state_path}" "$@"
      verify_recorded_backend
    fi
    ;;
  validate|fmt)
    terraform "${command}" "$@"
    ;;
  *)
    echo "deploy: unknown command '${command}'" >&2
    echo "usage: deploy.sh {init|validate|fmt|plan|apply|import|destroy|output|isolated-api-staging}" >&2
    exit 1
    ;;
esac
