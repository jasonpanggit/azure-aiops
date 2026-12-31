#!/usr/bin/env bash
#
# Builds the API and web images, pushes them to the registry created by
# Terraform, and records the tag as the single source of truth in
# terraform.tfvars.
#
#   ./infra/scripts/build-and-push.sh                 # auto tag, build + push
#   ./infra/scripts/build-and-push.sh my-fix          # explicit tag
#   ./infra/scripts/build-and-push.sh my-fix --deploy # build, push, apply
#   ./infra/scripts/build-and-push.sh my-fix --api-authorization-release
#   ./infra/scripts/build-and-push.sh my-fix --only web      # any of api,web,mcp-server,azure-mcp
#
# --only builds just those images, records their digests (not image_tag) and
# prints the matching targeted deploy command. It cannot be combined with --deploy.
#
# The registry name is read from Terraform state, so this must run after a
# successful apply.
#
# Both images are always built under the same tag and both are verified to
# exist in the registry afterwards. A tag where only one image landed is a
# hard error -- that is what previously let the api and web apps drift onto
# different builds of the same commit.

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tf_dir="${repo_root}/infra/terraform"
tfvars="${tf_dir}/terraform.tfvars"
env_file="${AIOPS_ENV_FILE:-${repo_root}/web/.env.local}"

export PATH="${PATH}:/opt/homebrew/bin:/usr/local/bin"

read_env() {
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

# The setup file, not an ambient shell from another deployment, owns the web
# build configuration.
if [[ ! -f "${env_file}" ]]; then
  echo "build-and-push: ${env_file} not found. Set AIOPS_ENV_FILE to the setup file." >&2
  exit 1
fi
for name in NEXT_PUBLIC_ENTRA_CLIENT_ID NEXT_PUBLIC_ENTRA_TENANT_ID NEXT_PUBLIC_ENTRA_API_SCOPE NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE; do
  printf -v "${name}" '%s' "$(read_env "${name}")"
  export "${name}"
done
setup_tenant="$(read_env AZURE_TENANT_ID)"
setup_subscription="$(read_env AZURE_SUBSCRIPTION_ID)"
if [[ -z "${setup_subscription}" ]]; then
  echo "build-and-push: AZURE_SUBSCRIPTION_ID is required in ${env_file}" >&2
  exit 1
fi
if [[ -z "${setup_tenant}" ]] || \
   [[ "$(printf '%s' "${NEXT_PUBLIC_ENTRA_TENANT_ID}" | tr '[:upper:]' '[:lower:]')" != \
      "$(printf '%s' "${setup_tenant}" | tr '[:upper:]' '[:lower:]')" ]]; then
  echo "build-and-push: NEXT_PUBLIC_ENTRA_TENANT_ID must match AZURE_TENANT_ID in ${env_file}" >&2
  exit 1
fi
deploy_after=0
authorization_release=0
tag=""
only=""
only_given=0
only_value_expected=0
for arg in "$@"; do
  if [[ "${only_value_expected}" -eq 1 ]]; then only="${arg}"; only_value_expected=0; continue; fi
  case "${arg}" in
    --only|--only=*)
      if [[ "${only_given}" -eq 1 ]]; then echo "build-and-push: give --only once, as a comma-separated list." >&2; exit 2; fi
      only_given=1
      if [[ "${arg}" == "--only" ]]; then only_value_expected=1; else only="${arg#--only=}"; fi
      ;;
    --deploy) deploy_after=1 ;;
    --api-authorization-release) authorization_release=1 ;;
    --default-promotion) echo "build-and-push: --default-promotion was retired with the Copilot authorization gate." >&2; exit 2 ;;
    -*) echo "build-and-push: unknown flag ${arg}" >&2; exit 2 ;;
    *) if [[ -z "${tag}" ]]; then tag="${arg}"; else
         echo "build-and-push: unexpected argument ${arg}" >&2; exit 2
       fi ;;
  esac
done

source_manifest="${AIOPS_BUILD_SOURCE_MANIFEST:-}"

all_images=(aiops-api aiops-web mcp-server azure-mcp)
selected_images=("${all_images[@]}")
if [[ "${only_given}" -eq 1 ]]; then
  if [[ -z "${only}" ]]; then
    echo "build-and-push: --only needs a list of api, web, mcp-server or azure-mcp." >&2
    exit 2
  fi
  if [[ "${deploy_after}" -eq 1 || "${authorization_release}" -eq 1 || -n "${source_manifest}" ]]; then
    echo "build-and-push: --only cannot be combined with --deploy, an API authorization release or a reviewed source build." >&2
    exit 2
  fi
  # A tag that is an image name is almost always a list split by a space.
  case "${tag}" in
    api|web|mcp-server|azure-mcp)
      echo "build-and-push: ${tag} is an image name, not a tag; separate --only images with commas." >&2
      exit 2
      ;;
  esac
  # Only terraform.tfvars carries the digests of a partial build to the deploy.
  if [[ ! -f "${tfvars}" ]]; then
    echo "build-and-push: ${tfvars} not found; --only needs it to record the built images." >&2
    exit 2
  fi
  wanted=" "
  for name in $(printf '%s' "${only}" | tr ',' ' '); do
    case "${name}" in
      api|web) wanted+="aiops-${name} " ;;
      mcp-server|azure-mcp) wanted+="${name} " ;;
      *) echo "build-and-push: unknown image ${name}; use api, web, mcp-server or azure-mcp." >&2; exit 2 ;;
    esac
  done
  selected_images=()
  for name in "${all_images[@]}"; do
    if [[ "${wanted}" == *" ${name} "* ]]; then selected_images+=("${name}"); fi
  done
  if [[ "${#selected_images[@]}" -eq 0 ]]; then
    echo "build-and-push: --only needs a list of api, web, mcp-server or azure-mcp." >&2
    exit 2
  fi
fi
candidate_temp=""
candidate_context=""
candidate_digest=""
python="${AIOPS_PYTHON:-python3}"
source_helper="${repo_root}/infra/scripts/build_source_context.py"
if [[ -n "${source_manifest}" ]]; then
  if [[ "${authorization_release}" -eq 1 ]]; then
    echo "build-and-push: a reviewed source build cannot be an API authorization release." >&2
    exit 1
  fi
  if [[ "${deploy_after}" -eq 1 || "${AIOPS_FORCE_REBUILD:-0}" == "1" ]]; then
    echo "build-and-push: a reviewed source build cannot use --deploy or AIOPS_FORCE_REBUILD." >&2
    exit 1
  fi
  candidate_temp="$(mktemp -d)"
  chmod 700 "${candidate_temp}"
  trap '[[ -z "${candidate_temp}" ]] || rm -rf "${candidate_temp}"' EXIT
  candidate_context="${candidate_temp}/context"
  mkdir "${candidate_context}"
  candidate_digest="$("${python}" "${source_helper}" prepare \
    --root "${repo_root}" --stage "${candidate_context}" --manifest "${source_manifest}")"
  echo "build-and-push: reviewed source context sha256:${candidate_digest}"
  sh "${candidate_context}/web/validate-entra-build.sh"
else
  sh "${repo_root}/web/validate-entra-build.sh"
fi

# A generated tag is preferred over a hand-typed one: it is always unique, so
# Container Apps sees a new image reference and rolls a fresh revision instead
# of silently reusing a cached layer under a reused tag.
if [[ -z "${tag}" ]]; then
  tag="${IMAGE_TAG:-}"
fi
if [[ -n "${source_manifest}" ]] && \
   [[ ! "${tag}" =~ ^[a-zA-Z0-9_][a-zA-Z0-9._-]{0,127}$ ]]; then
  echo "build-and-push: invalid image tag for reviewed source build." >&2
  exit 1
fi
if [[ -z "${tag}" ]]; then
  slug="$(cd "${repo_root}" && git rev-parse --abbrev-ref HEAD 2>/dev/null || echo build)"
  slug="$(printf '%s' "${slug}" | tr -c 'a-zA-Z0-9._-' '-' | cut -c1-40)"
  tag="${slug}-$(date -u +%Y%m%d-%H%M%S)"
fi
if [[ ! "${tag}" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]]; then
  echo "build-and-push: invalid image tag ${tag}" >&2
  exit 2
fi

registry="$(cd "${tf_dir}" && terraform output -raw container_registry 2>/dev/null || true)"
if [[ -z "${registry}" ]]; then
  echo "build-and-push: could not read container_registry from Terraform state." >&2
  echo "Run ./infra/scripts/deploy.sh apply first." >&2
  exit 1
fi

registry_name="${registry%%.*}"
active_subscription="$(az account show --query id -o tsv)"
active_tenant="$(az account show --query tenantId -o tsv)"
if [[ "$(printf '%s' "${active_subscription}" | tr '[:upper:]' '[:lower:]')" != \
      "$(printf '%s' "${setup_subscription}" | tr '[:upper:]' '[:lower:]')" ]] || \
   [[ "$(printf '%s' "${active_tenant}" | tr '[:upper:]' '[:lower:]')" != \
      "$(printf '%s' "${setup_tenant}" | tr '[:upper:]' '[:lower:]')" ]]; then
  echo "build-and-push: Azure CLI tenant/subscription does not match ${env_file}" >&2
  exit 1
fi
registry_id="$(az acr show --name "${registry_name}" --query id -o tsv)"
if [[ "$(printf '%s' "${registry_id}" | cut -d/ -f3 | tr '[:upper:]' '[:lower:]')" != \
      "$(printf '%s' "${setup_subscription}" | tr '[:upper:]' '[:lower:]')" ]]; then
  echo "build-and-push: Terraform registry is not in the setup subscription" >&2
  exit 1
fi

# API tags are immutable release identities. Never resume or overwrite a prior
# API build, because recording that tag would bind its old digest to this
# invocation's source revision.
if [[ "${authorization_release}" -eq 1 ]] && az acr repository show \
  --name "${registry_name}" \
  --image "aiops-api:${tag}" >/dev/null 2>&1; then
  echo "build-and-push: refusing to reuse existing API tag aiops-api:${tag}." >&2
  exit 1
fi

# Container Apps runs linux/amd64. On an Apple Silicon machine a local build
# must cross-build; without Rosetta that falls back to QEMU emulation, which
# is slow and makes `npm ci` in the web image die with "Exit handler never
# called!" (emulated Node exhausts the Docker VM). ACR tasks build natively
# on amd64, so that is the default.
#
#   AIOPS_BUILD_MODE=acr    (default) build in Azure Container Registry
#   AIOPS_BUILD_MODE=local  build locally with docker buildx and push
#
# For local mode see infra/scripts/README-local-builds.md -- it needs Rosetta
# enabled and a Docker VM with >=12 GB RAM to beat ACR.
platform="linux/amd64"
build_mode="${AIOPS_BUILD_MODE:-acr}"
case "${build_mode}" in
  acr) default_parallelism=2 ;;
  local) default_parallelism=1 ;;
  *) echo "build-and-push: invalid AIOPS_BUILD_MODE ${build_mode}." >&2; exit 2 ;;
esac
build_parallelism="${AIOPS_BUILD_PARALLELISM:-${default_parallelism}}"
case "${build_parallelism}" in
  1|2|3|4) ;;
  *) echo "build-and-push: AIOPS_BUILD_PARALLELISM must be 1, 2, 3 or 4." >&2; exit 2 ;;
esac
acr_context=""
build_pids=()
# A reviewed source build may include uncommitted inputs, so its identity is the
# content digest of the staged context (a valid 64-hex build revision), not HEAD.
if [[ -n "${source_manifest}" ]]; then
  source_revision="${candidate_digest}"
else
  source_revision="$(git -C "${repo_root}" rev-parse HEAD)"
fi
default_base_digest=""
canary_base_image=""
if [[ -n "${source_manifest}" && "${build_mode}" != "acr" && "${build_mode}" != "local" ]]; then
  echo "build-and-push: AIOPS_BUILD_MODE must be acr or local for a candidate build." >&2
  exit 1
fi

json_contains() {
  "${python}" -c '
import json, sys
values = json.load(sys.stdin)
if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
    raise ValueError("registry listing is not a list of strings")
print("yes" if sys.argv[1] in values else "no")
' "$1"
}

check_fresh_tags() {
  local repositories tags image present
  repositories="$(az acr repository list --name "${registry_name}" --output json --only-show-errors)" || {
    echo "build-and-push: cannot verify registry repositories; refusing candidate build." >&2
    return 1
  }
  for image in "$@"; do
    present="$(printf '%s' "${repositories}" | json_contains "${image}")" || {
      echo "build-and-push: invalid registry repository listing." >&2
      return 1
    }
    if [[ "${present}" == "yes" ]]; then
      tags="$(az acr repository show-tags --name "${registry_name}" \
        --repository "${image}" --output json --only-show-errors)" || {
        echo "build-and-push: cannot verify tags for ${image}; refusing candidate build." >&2
        return 1
      }
      present="$(printf '%s' "${tags}" | json_contains "${tag}")" || {
        echo "build-and-push: invalid tag listing for ${image}." >&2
        return 1
      }
      if [[ "${present}" == "yes" ]]; then
        echo "build-and-push: ${image}:${tag} already exists; choose a fresh tag." >&2
        return 1
      fi
    fi
  done
}

verify_candidate_context() {
  local actual
  actual="$("${python}" "${source_helper}" fingerprint --stage "${candidate_context}")"
  if [[ "${actual}" != "${candidate_digest}" ]]; then
    echo "build-and-push: reviewed source context changed; refusing build." >&2
    return 1
  fi
}

prepare_acr_context() {
  [[ "${build_mode}" == "acr" ]] || return 0
  if [[ -n "${source_manifest}" ]]; then
    acr_context="${candidate_context}"
    return 0
  fi
  # Azure CLI archives the source tree before ACR sees .dockerignore. A live
  # Git fsmonitor socket is not a tar-compatible file and can abort that
  # upload. Build from an immutable archive of HEAD instead: this also keeps
  # ignored credentials, local evidence, and unrelated working-tree files out
  # of the remote build context.
  acr_context="${repo_root}/.acr-build-context.$$"
  rm -rf "${acr_context}"
  mkdir -p "${acr_context}"
  git -C "${repo_root}" archive HEAD -- . ':(exclude)historical-recovery' |
    tar -x -C "${acr_context}"
  trap 'for pid in ${build_pids[@]+"${build_pids[@]}"}; do wait "${pid}" || :; done; [[ -z "${acr_context}" ]] || rm -rf "${acr_context}"' EXIT
}

build_application_images() {
  local images=("${selected_images[@]}")
  local offset index end pid failed image dockerfile context
  echo "build-and-push: application build concurrency=${build_parallelism}"
  for ((offset=0; offset<${#images[@]}; offset+=build_parallelism)); do
    build_pids=()
    end=$((offset + build_parallelism))
    for ((index=offset; index<end && index<${#images[@]}; index++)); do
      image="${images[index]}"
      context="${repo_root}"
      case "${image}" in
        aiops-api) dockerfile=Dockerfile ;;
        aiops-web) dockerfile=web/Dockerfile; context="${repo_root}/web" ;;
        mcp-server) dockerfile=Dockerfile.mcp ;;
        azure-mcp) dockerfile=Dockerfile.azure-mcp ;;
      esac
      build_image "${image}" "${repo_root}/${dockerfile}" "${context}" &
      build_pids+=("$!")
    done
    failed=0
    for pid in "${build_pids[@]}"; do
      if ! wait "${pid}"; then
        failed=1
      fi
    done
    build_pids=()
    if [[ "${failed}" -ne 0 ]]; then
      echo "build-and-push: build batch failed; NOT recording or deploying this release." >&2
      return 1
    fi
  done
}

build_image() {
  local image="$1" dockerfile="$2" context="$3"
  local -a build_args=()

  # Recheck API immutability at the build boundary to close races after the
  # early fail-fast check. Force rebuild never permits overwriting an API tag.
  if [[ -n "${source_manifest}" ]]; then
    verify_candidate_context
    check_fresh_tags "${image}"
  elif az acr repository show \
    --name "${registry_name}" \
    --image "${image}:${tag}" >/dev/null 2>&1; then
    if [[ "${image}" == "aiops-api" ]]; then
      echo "build-and-push: refusing to reuse existing API tag aiops-api:${tag}." >&2
      return 1
    fi
    if [[ "${image}" == "aiops-web" ]]; then
      echo "build-and-push: existing web image ${image}:${tag} cannot be verified against ${env_file}; use a new tag." >&2
      return 1
    fi
    if [[ "${AIOPS_FORCE_REBUILD:-0}" != "1" ]]; then
      if [[ "${only_given}" -eq 1 ]]; then
        echo "build-and-push: ${image}:${tag} already exists and would be recorded unbuilt; use a new tag." >&2
        return 1
      fi
      echo "build-and-push: reusing ${registry}/${image}:${tag}"
      return 0
    fi
  fi

  if [[ "${image}" == "aiops-api" ]]; then
    if [[ -z "${source_manifest}" && "${build_mode}" == "local" ]] &&
      [[ -n "$(git -C "${repo_root}" status --porcelain --untracked-files=all)" ]]; then
      echo "build-and-push: local API builds require a clean worktree so baked source revision is exact." >&2
      return 1
    else
      build_args=(
        --build-arg "AIOPS_SOURCE_REVISION=${source_revision}"
      )
    fi
  elif [[ "${image}" == "aiops-web" ]]; then
    : "${NEXT_PUBLIC_ENTRA_CLIENT_ID:?Set NEXT_PUBLIC_ENTRA_CLIENT_ID}"
    : "${NEXT_PUBLIC_ENTRA_TENANT_ID:?Set NEXT_PUBLIC_ENTRA_TENANT_ID}"
    : "${NEXT_PUBLIC_ENTRA_API_SCOPE:?Set NEXT_PUBLIC_ENTRA_API_SCOPE}"
    build_args=(
      --build-arg "NEXT_PUBLIC_ENTRA_CLIENT_ID=${NEXT_PUBLIC_ENTRA_CLIENT_ID}"
      --build-arg "NEXT_PUBLIC_ENTRA_TENANT_ID=${NEXT_PUBLIC_ENTRA_TENANT_ID}"
      --build-arg "NEXT_PUBLIC_ENTRA_API_SCOPE=${NEXT_PUBLIC_ENTRA_API_SCOPE}"
      --build-arg "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE=${NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE}"
    )
  fi

  echo "build-and-push: building ${registry}/${image}:${tag} (${build_mode})"
  if [[ "${build_mode}" == "acr" ]]; then
    local build_context dockerfile_arg
    if [[ "${context}" == "${repo_root}" ]]; then
      build_context="${acr_context}"
      dockerfile_arg="${dockerfile#"${repo_root}/"}"
    elif [[ "${context}" == "${repo_root}/"* ]]; then
      build_context="${acr_context}/${context#"${repo_root}/"}"
      dockerfile_arg="${dockerfile#"${context}/"}"
    else
      echo "build-and-push: ACR context must be inside ${repo_root}" >&2
      return 1
    fi
    (
      cd "${build_context}"
      az acr build \
        --registry "${registry_name}" \
        --image "${image}:${tag}" \
        --platform "${platform}" \
        --file "${dockerfile_arg}" \
        ${build_args[@]+"${build_args[@]}"} \
        .
    )
  else
    # --cache-from/--cache-to against the registry means an incremental local
    # build reuses layers from the last push instead of rebuilding the whole
    # dependency stage every time.
    if [[ -n "${source_manifest}" ]]; then
      dockerfile="${candidate_context}${dockerfile#"${repo_root}"}"
      context="${candidate_context}${context#"${repo_root}"}"
    fi
    local -a cache_args=()
    if [[ -z "${source_manifest}" ]]; then
      cache_args=(
        --cache-from "type=registry,ref=${registry}/${image}:buildcache"
        --cache-to "type=registry,ref=${registry}/${image}:buildcache,mode=max"
      )
    fi
    docker buildx build \
      --platform "${platform}" \
      --file "${dockerfile}" \
      --tag "${registry}/${image}:${tag}" \
      ${cache_args[@]+"${cache_args[@]}"} \
      ${build_args[@]+"${build_args[@]}"} \
      --push \
      "${context}"
  fi
  if [[ -n "${source_manifest}" ]]; then
    verify_candidate_context
  fi
}

# Pointing Container Apps at a half-pushed tag produces a revision stuck in
# ActivationFailed with MANIFEST_UNKNOWN, so confirm all images landed.
verify_pushed() {
  local image missing=()
  for image in "$@"; do
    if ! az acr repository show \
      --name "${registry_name}" \
      --image "${image}:${tag}" >/dev/null 2>&1; then
      missing+=("${image}:${tag}")
    fi
  done
  if [[ "${#missing[@]}" -gt 0 ]]; then
    echo "build-and-push: image(s) missing from ${registry} after build: ${missing[*]}" >&2
    echo "build-and-push: NOT updating terraform.tfvars -- the tag is incomplete." >&2
    exit 1
  fi
}

# terraform.tfvars is the source of truth Terraform reads on a plain apply.
# Writing it here is what stops the deployed revision from drifting behind
# the newest pushed tag.
resolve_digest() {
  local image="$1" metadata resolved_tag resolved_digest
  metadata="$(
    az acr repository show \
      --name "${registry_name}" \
      --image "${image}:${tag}" \
      --query "{name:name,digest:digest}" \
      --output json
  )"
  resolved_digest="$(
    python3 -c 'import json,sys; print(json.load(sys.stdin).get("digest", ""))' \
      <<<"${metadata}"
  )"
  resolved_tag="$(
    python3 -c 'import json,sys; print(json.load(sys.stdin).get("name", ""))' \
      <<<"${metadata}"
  )"
  if [[ "${resolved_tag}" != "${tag}" ]]; then
    echo "build-and-push: resolved ${image} manifest does not correspond to ${image}:${tag}." >&2
    exit 1
  fi
  if [[ ! "${resolved_digest}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    echo "build-and-push: resolved ${image} manifest digest is malformed." >&2
    exit 1
  fi
  printf '%s\n' "${resolved_digest}"
}

# A partial build cannot move the shared image_tag, because the images it did
# not build have no such tag. It records each built image by digest instead.
record_selected_release() {
  local image digest pairs=""
  for image in "${selected_images[@]}"; do
    digest="$(resolve_digest "${image}")"
    case "${image}" in
      aiops-api) pairs+="api_image_digest=${digest} deployment_source_revision=${source_revision} copilot_default_base_image_digest= " ;;
      aiops-web) pairs+="web_image_digest=${digest} " ;;
      mcp-server) pairs+="mcp_server_image_digest=${digest} " ;;
      azure-mcp) pairs+="azure_mcp_image_digest=${digest} " ;;
    esac
  done
  local tmp="${tfvars}.tmp.$$"
  # The "# --only" mark lets the next full build release an MCP pin made here.
  if ! awk -v pairs="${pairs}" '
    function line(name,   mark) {
      mark = (name == "mcp_server_image_digest" || name == "azure_mcp_image_digest") ? " # --only" : ""
      return name " = \"" want[name] "\"" mark
    }
    BEGIN {
      count = split(pairs, list, " ")
      for (i = 1; i <= count; i++) { split(list[i], pair, "="); names[i] = pair[1]; want[pair[1]] = pair[2] }
    }
    /^[ \t]*[A-Za-z0-9_]+[ \t]*=/ {
      name = $0; sub(/^[ \t]*/, "", name); sub(/[ \t]*=.*/, "", name)
      if (name in want) { print line(name); seen[name] = 1; next }
    }
    { print }
    END { for (i = 1; i <= count; i++) if (!(names[i] in seen)) print line(names[i]) }
  ' "${tfvars}" >"${tmp}"; then
    rm -f "${tmp}"
    return 1
  fi
  mv "${tmp}" "${tfvars}"
  echo "build-and-push: atomically recorded digests for ${selected_images[*]}"
}

record_authorization_release() {
  local api_digest="$1" base_digest="${2:-}"
  if [[ ! -f "${tfvars}" ]]; then
    echo "build-and-push: ${tfvars} not found; cannot record immutable release." >&2
    if [[ "${deploy_after}" -eq 1 ]]; then
      exit 1
    fi
    return 0
  fi
  local tmp="${tfvars}.tmp.$$"
  if ! awk -v digest="${api_digest}" -v revision="${source_revision}" -v base_digest="${base_digest}" '
    /^[ \t]*api_image_digest[ \t]*=/ { print "api_image_digest = \"" digest "\""; seen_digest = 1; next }
    /^[ \t]*deployment_source_revision[ \t]*=/ { print "deployment_source_revision = \"" revision "\""; seen_revision = 1; next }
    /^[ \t]*copilot_default_base_image_digest[ \t]*=/ { print "copilot_default_base_image_digest = \"" base_digest "\""; seen_base = 1; next }
    { print }
    END { if (!seen_digest) print "api_image_digest = \"" digest "\"" }
    END { if (!seen_revision) print "deployment_source_revision = \"" revision "\"" }
    END { if (!seen_base) print "copilot_default_base_image_digest = \"" base_digest "\"" }
  ' "${tfvars}" >"${tmp}"; then
    rm -f "${tmp}"
    return 1
  fi
  mv "${tmp}" "${tfvars}"
  echo "build-and-push: atomically recorded API digest=${api_digest}, deployment_source_revision=${source_revision}, and default base digest=${base_digest:-none}"
}

record_application_release() {
  local api_digest="$1" web_digest="$2"
  if [[ ! -f "${tfvars}" ]]; then
    echo "build-and-push: ${tfvars} not found; cannot record application release." >&2
    if [[ "${deploy_after}" -eq 1 ]]; then
      exit 1
    fi
    return 0
  fi
  local tmp="${tfvars}.tmp.$$"
  if ! awk -v tag="${tag}" -v digest="${api_digest}" -v web="${web_digest}" -v revision="${source_revision}" '
    /^[ \t]*web_image_digest[ \t]*=/ { print "web_image_digest = \"" web "\""; next }
    /^[ \t]*mcp_server_image_digest[ \t]*=.*# --only[ \t]*$/ { print "mcp_server_image_digest = \"\""; next }
    /^[ \t]*azure_mcp_image_digest[ \t]*=.*# --only[ \t]*$/ { print "azure_mcp_image_digest = \"\""; next }
    /^[ \t]*image_tag[ \t]*=/ { print "image_tag     = \"" tag "\""; seen = 1; next }
    /^[ \t]*api_image_digest[ \t]*=/ { print "api_image_digest = \"" digest "\""; seen_digest = 1; next }
    /^[ \t]*deployment_source_revision[ \t]*=/ { print "deployment_source_revision = \"" revision "\""; seen_revision = 1; next }
    /^[ \t]*copilot_default_base_image_digest[ \t]*=/ { print "copilot_default_base_image_digest = \"\""; seen_base = 1; next }
    { print }
    END { if (!seen) print "image_tag     = \"" tag "\"" }
    END { if (!seen_digest) print "api_image_digest = \"" digest "\"" }
    END { if (!seen_revision) print "deployment_source_revision = \"" revision "\"" }
    END { if (!seen_base) print "copilot_default_base_image_digest = \"\"" }
  ' "${tfvars}" >"${tmp}"; then
    rm -f "${tmp}"
    return 1
  fi
  mv "${tmp}" "${tfvars}"
  echo "build-and-push: atomically recorded image_tag=${tag}, API digest=${api_digest}, and deployment_source_revision=${source_revision}"
}

if [[ -n "${source_manifest}" ]]; then
  check_fresh_tags aiops-api aiops-web mcp-server azure-mcp
fi

if [[ "${build_mode}" == "local" ]]; then
  echo "build-and-push: authenticating to ${registry}"
  az acr login --name "${registry_name}"
fi

prepare_acr_context

if [[ "${authorization_release}" -eq 1 ]]; then
  api_dockerfile="${repo_root}/Dockerfile"
  build_image aiops-api "${api_dockerfile}" "${repo_root}"
  verify_pushed aiops-api
  api_digest="$(resolve_digest aiops-api)"
  record_authorization_release "${api_digest}" "${default_base_digest}"
  echo
  echo "build-and-push: pushed API authorization release '${tag}'."
elif [[ "${only_given}" -eq 1 ]]; then
  build_application_images
  verify_pushed "${selected_images[@]}"
  record_selected_release
  echo
  echo "build-and-push: pushed ${selected_images[*]} with tag '${tag}'."
else
  build_application_images
  verify_pushed aiops-api aiops-web mcp-server azure-mcp
  if [[ -z "${source_manifest}" ]]; then
    api_digest="$(resolve_digest aiops-api)"
    web_digest="$(resolve_digest aiops-web)"
    record_application_release "${api_digest}" "${web_digest}"
  fi
  echo
  echo "build-and-push: pushed application images with tag '${tag}'."
fi

if [[ -n "${source_manifest}" ]]; then
  echo "build-and-push: terraform.tfvars was not changed; validate the candidate before deployment."
elif [[ "${only_given}" -eq 1 ]]; then
  targets=""
  for image in "${selected_images[@]}"; do
    case "${image}" in
      aiops-api) targets+=" -target=azurerm_container_app.api" ;;
      aiops-web) targets+=" -target=azurerm_container_app.web" ;;
      mcp-server) targets+=" -target=azurerm_container_app.mcp_server" ;;
      azure-mcp) targets+=" -target=azurerm_container_app.azure_mcp" ;;
    esac
  done
  echo "Deploy them with:"
  echo "  ./infra/scripts/deploy.sh apply${targets}"
  echo "(an *.auto.tfvars that sets the same digest overrides the one recorded in terraform.tfvars)"
  if [[ " ${selected_images[*]} " == *" aiops-api "* ]]; then
    echo "(jobs that share the API image move only on a full ./infra/scripts/deploy.sh apply)"
  fi
elif [[ "${deploy_after}" -eq 1 ]]; then
  echo "build-and-push: deploying..."
  if [[ "${authorization_release}" -eq 1 ]]; then
    export AIOPS_API_AUTHORIZATION_RELEASE=1
    exec "${repo_root}/infra/scripts/deploy.sh" apply \
      -target=azurerm_container_app.api \
      -auto-approve
  fi
  exec "${repo_root}/infra/scripts/deploy.sh" apply -auto-approve
else
  echo "Deploy them with:"
  if [[ "${authorization_release}" -eq 1 ]]; then
    echo "  AIOPS_API_AUTHORIZATION_RELEASE=1 ./infra/scripts/deploy.sh apply -target=azurerm_container_app.api"
    echo "(terraform.tfvars carries only the immutable API digest and source revision)"
  else
    echo "  ./infra/scripts/deploy.sh apply"
    echo "(terraform.tfvars carries deploy_images, the new image_tag, immutable API digest, and source revision)"
  fi
fi
