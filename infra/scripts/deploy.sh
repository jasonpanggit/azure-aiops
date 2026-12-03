#!/usr/bin/env bash
#
# Sources the service principal from web/.env.local and runs Terraform.
#
#   ./infra/scripts/deploy.sh plan
#   ./infra/scripts/deploy.sh apply
#   ./infra/scripts/deploy.sh output
#   AIOPS_DEPLOY_ARTIFACT_DIR=/secure/path ./infra/scripts/deploy.sh apply
#
# Credentials are read from the selected protected setup file. The temporary
# Terraform variable file is owner-only and removed when this script exits.

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tf_dir="${repo_root}/infra/terraform"
env_file="${AIOPS_ENV_FILE:-${repo_root}/web/.env.local}"

# Homebrew and Docker Desktop are not always on a non-login shell's PATH.
export PATH="${PATH}:/opt/homebrew/bin:/usr/local/bin"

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

command="${1:-plan}"
shift || true

# CLI var files take precedence over auto-tfvars and earlier user flags. Keep
# the selected setup bindings in a private temporary file, not process args.
attachment_plan_file=""
case "${command}" in
  plan|apply|destroy|import)
    setup_vars_file="$(mktemp "${TMPDIR:-/tmp}/aiops-setup-vars.XXXXXXXX.tfvars.json")"
    cleanup_setup_files() {
      local cleanup_status=0
      rm -f -- "${setup_vars_file}" || cleanup_status=1
      if [[ -n "${attachment_plan_file}" ]]; then
        rm -f -- "${attachment_plan_file}" || cleanup_status=1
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
values.update({name: os.environ["TF_VAR_" + name] for name in optional
               if "TF_VAR_" + name in os.environ})
json.dump(values, sys.stdout)
' >"${setup_vars_file}"
    ;;
esac

# Pointing Container Apps at a tag that was never pushed produces a revision
# stuck in ActivationFailed with MANIFEST_UNKNOWN, so verify the images exist
# before Terraform rewrites the container image.
verify_images_exist() {
  local args=("$@")
  local deploy_images="" image_tag="" i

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

cd "${tf_dir}"

artifact_dir="${AIOPS_DEPLOY_ARTIFACT_DIR:-${TMPDIR:-/tmp}/aiops-deploy}"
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
  local tfvars="${tf_dir}/terraform.tfvars" expected rg
  [[ -f "${tfvars}" ]] || return 0
  expected="$(awk -F'=' '/^[ \t]*image_tag[ \t]*=/ {gsub(/[ \t"]/,"",$2); print $2}' "${tfvars}" | tail -1)"
  [[ -n "${expected}" ]] || return 0
  rg="$(terraform output -raw resource_group_name 2>/dev/null || true)"
  [[ -n "${rg}" ]] || return 0

  echo
  echo "deploy: waiting for revisions to serve ${expected}..."

  # A Container Apps rollout takes roughly a minute to activate, so poll
  # rather than reading once -- checking immediately after apply would report
  # drift on every single successful deploy.
  local attempt drift=1 report=""
  for attempt in $(seq 1 20); do
    drift=0
    report=""
    while IFS=$'\t' read -r name image; do
      [[ -n "${name}" ]] || continue
      if [[ "${image}" == *":${expected}" ]]; then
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

publish_governed_remediation_catalog() {
  # The setup orchestrator creates the Fabric config from apply-time IDs.
  if [[ "${AIOPS_DEFER_CATALOG_PUBLICATION:-false}" == "true" ]]; then
    echo "deploy: catalog publication explicitly deferred; run setup-platform.py --stage fabric --apply."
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

if [[ ! -d .terraform ]]; then
  terraform init -input=false
fi

case "${command}" in
  plan)
    terraform plan -input=false "$@" \
      "-var-file=${setup_vars_file}"
    ;;
  apply)
    saved_plan=""
    saved_plan_index=-1
    saved_plan_count=0
    apply_args=("$@")
    argument_value=0
    for ((argument_index = 0; argument_index < ${#apply_args[@]}; argument_index++)); do
      argument="${apply_args[argument_index]}"
      if [[ "${argument_value}" -eq 1 ]]; then
        argument_value=0
        continue
      fi
      case "${argument}" in
        -var|-var-file|-target|-replace|-parallelism|-lock-timeout|-state|-state-out|-backup|-input)
          argument_value=1 ;;
        -*) ;;
        *)
          if [[ -f "${argument}" ]]; then
            saved_plan="${argument}"
            saved_plan_index="${argument_index}"
            saved_plan_count=$((saved_plan_count + 1))
          fi
          ;;
      esac
    done
    if [[ "${DATA_AGENT_OBO_ATTACHMENT}" == "true" && "${saved_plan_count}" -eq 1 ]]; then
      attachment_plan_file="$(mktemp "${TMPDIR:-/tmp}/aiops-reviewed-plan.XXXXXXXX")"
      cp -- "${saved_plan}" "${attachment_plan_file}"
      saved_plan="${attachment_plan_file}"
      apply_args[saved_plan_index]="${saved_plan}"
    fi
    if [[ -n "${saved_plan}" ]]; then
      terraform show -json "${saved_plan}" | \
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
    verify_images_exist "$@"
    capture_apim_snapshot
    if [[ -n "${saved_plan}" ]]; then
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
    ;;
  destroy)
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
    terraform import -input=false "${import_options[@]}" \
      "-var-file=${setup_vars_file}" "$@"
    ;;
  output)
    # No -var needed: outputs are read from state.
    terraform output "$@"
    ;;
  init|validate|fmt)
    terraform "${command}" "$@"
    ;;
  *)
    echo "deploy: unknown command '${command}'" >&2
    echo "usage: deploy.sh {init|validate|fmt|plan|apply|import|destroy|output}" >&2
    exit 1
    ;;
esac
