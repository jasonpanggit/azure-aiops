# Deploying AIOps to Azure

For a fresh SPN-based deployment, use the canonical
[`SETUP.md`](../SETUP.md). It includes deployment versus connection permissions,
an offline preview/opt-in setup orchestrator, and the manual Entra, Fabric tenant,
and Direct Lake model gates that Terraform cannot complete.

Terraform for the Operations Workbench: API and web Container Apps, governed MCP
relay and Azure MCP apps, the discovery scheduler, an Azure AI Foundry project
whose prompt agent narrates Copilot answers, and optional Microsoft Fabric.

For real subscription discovery, Fabric ontology activation, provider health,
and hub/spoke validation, follow
[`docs/PRODUCTION_RUNTIME_ACTIVATION.md`](../docs/PRODUCTION_RUNTIME_ACTIVATION.md).

Azure platform resources land in one resource group. Fabric workspaces/items are
managed through the Fabric API; configured `onboarded_subscriptions` also receive
subscription-scoped managed-identity role assignments outside that group.

## What gets created

| Resource | Purpose |
| --- | --- |
| Resource group | Owns every resource below. |
| Container registry (Basic) | Holds API, web, MCP relay and Azure MCP images. Admin account disabled; pulls use managed identity. |
| User-assigned identity | Shared app identity; includes `AcrPull`, `Key Vault Secrets Officer` and configured Foundry roles. MCP identities have separate grants. |
| Log Analytics + Application Insights | Container Apps logs and app telemetry. |
| Key Vault | Reserved for secret storage. RBAC authorization; secret writes are deferred when subscription policy blocks public access. |
| AI Foundry account (`AIServices`) | Project-based Foundry with a custom subdomain, needed for Entra auth and the agent data plane. |
| Foundry project | Hosts the prompt agent. |
| Model deployment | `gpt-5.4-mini`, `GlobalStandard`, 50K TPM. |
| Prompt agent | `operations-copilot`. Created post-apply via the data plane. |
| Container Apps environment + 2 apps | The API (port 8080) and the web workbench (port 3000). |
| Fabric capacity, workspace, lakehouse | **Only when `enable_fabric = true`.** |

## Prerequisites

The API startup installs `AIOPS_FABRIC_CONFIG_JSON`, when explicitly supplied,
at `AIOPS_FABRIC_CONFIG` before loading providers. The JSON is validated with
the Fabric configuration loader and must select the API's `AZURE_CLIENT_ID`
managed identity and match its workspace/Lakehouse environment bindings.
Invalid configuration stops startup; file-only deployments are unchanged.

The ontology validation API reads the existing `Phase13ApiStateRead` OneLake
role under the API managed identity. Its `Read` paths must include
`/Files/aiops/ontology/state`, `/Files/aiops/validation/connection-registry`
and `/Files/aiops/validation/fixture-control`; retain the workspace `Viewer`
role and unrelated OneLake roles. Reconcile these through the existing
ETag-protected REST role helper, not a workspace Contributor upgrade.
Validation fixture membership is established by the active control record
and fixture metadata, not an ID prefix: the head-change fixture preserves
its real source connection ID in the isolated validation registry.

- Terraform >= 1.9, Azure CLI, Python/uv; Docker with buildx for local builds
  only (ACR task builds are the default).
- A service principal with **Owner** on the target subscription — needed to
  create role assignments. Credentials are read from `web/.env.local`
  (`AZURE_SUBSCRIPTION_ID`, `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`,
  `AZURE_CLIENT_SECRET`). That file is gitignored; `deploy.sh` also uses a
  temporary mode-0600 Terraform variable file, which it removes on exit.
  Terraform state and saved plans can contain sensitive values.

## Deploying

The registry is created empty, so the container apps have nothing to pull on a
first apply. Deployment is therefore three steps.

```bash
# 1. Provision the platform. Apps start on a placeholder image.
# For a fresh Fabric install, first complete SETUP.md prerequisites, including
# enable_fabric_semantic_model=false until the manual model bootstrap/import.
# These empty-snapshot flags are only for a verified new API.
AIOPS_DEFER_CATALOG_PUBLICATION=true ./infra/scripts/deploy.sh apply \
  -var='api_live_environment=[]' -var='allow_empty_api_environment=true'
# Only for enable_fabric=true:
uv run --no-sync python infra/scripts/setup-platform.py --stage fabric --apply

# Before later plans, import the placeholder API environment as described below.
# 2. Build and push all four images (linux/amd64, as Container Apps requires).
./infra/scripts/build-and-push.sh v1

# 3. Point the apps at the real images.
./infra/scripts/deploy.sh apply -var deploy_images=true -var image_tag=v1

./infra/scripts/deploy.sh output
```

Subsequent releases are steps 2 and 3 with a new tag.

`deploy.sh` also accepts `plan`, `destroy`, `validate`, `fmt`, and `output`,
and forwards any extra arguments to Terraform.

### Importing the existing API environment

An existing API's environment is adopted from Azure rather than reconstructed
from local defaults. Before planning or applying changes to that app, refresh
the ignored, permission-restricted Terraform input. Authenticate Azure CLI to
the setup tenant and subscription first:

```bash
python3 infra/scripts/import_api_live_environment.py \
  --subscription-id "$(az account show --query id -o tsv)" \
  --from-terraform-state
```

The state-based option reads the existing Terraform outputs for the resource
group, API name, and subscription binding, then verifies the live resource ID
against the selected subscription. Alternatively, pass both `--resource-group`
and `--app-name` explicitly. The importer preserves the live environment order
and secret references. It rejects the retired gateway assertion rather than
importing it.

The default output is `infra/terraform/api-live-env.auto.tfvars.json`. Files are
created with owner-only permissions and existing files are never overwritten.
To preserve an existing snapshot, supply `--output` with a different ignored
path. A file outside Terraform's auto-loaded paths must also be passed
explicitly as a `-var-file` when planning or applying; verify the selected setup
does not override it. Snapshot files contain live environment values: do not
commit or share them. The Terraform variable is marked sensitive, and plan
review should verify environment changes by name/count without printing values.
Re-run the importer after intentional out-of-band
environment changes. This imports the current API environment as the Terraform
baseline; edits to imported values must be made deliberately rather than by
changing the previous generated Terraform defaults. The validation-registry
roots remain separately declared in Terraform for the approved validation
deployment. The previously configured `AIOPS_PATCH_EXECUTION` value is not
present in the live API and is deliberately not introduced by this import.
This input is required for existing API plans. For another deployment, import
that app's own environment; never reuse an old tenant's snapshot. A verified
new API can use the explicit empty-snapshot flags above. A separate release
after initial provisioning requires importing its placeholder API environment.
API authentication, approved specialist pins and rollout settings must match
the selected setup and Terraform configuration; mismatches stop the plan.
Reconcile only intended entries in the protected snapshot before an approved
change, and retain all other entries and secret references.
Setup generates `.azure/setup/fabric.config.yaml` separately from the local
runtime config. A direct apply verifies that SPN config against the selected
setup and Terraform outputs before publishing the Fabric catalog; select
another protected config with `AIOPS_FABRIC_CONFIG` if required.

The selected setup env file controls tenant, subscription, SPN and frontend
authentication, plus the Fabric workspace owner and provisioning group object
IDs when Fabric is enabled. Existing deployments must supply their intended
current principals; changing them can replace role assignments. Terraform
derives runtime Fabric bindings from the selected resources; direct Terraform
calls bypass the deployment-script guards. Builds
require an Azure CLI context and registry in the setup subscription. Default
ACR builds archive `HEAD`, so uncommitted changes are not included. Use a new
web image tag when its prior build inputs cannot be verified.

## The Copilot's LLM

`POST /api/v1/copilot/ask` retrieves from the governed knowledge layer, filters
the result to the caller's scope, and only then asks the Foundry prompt agent to
narrate what was retrieved. The agent never queries anything itself, and the
retrieved records are passed in the user turn rather than appended to the
system prompt, so knowledge-layer content cannot override the agent's
instructions.

The agent is wired in through two environment variables set on the API app:

- `FOUNDRY_PROJECT_ENDPOINT`
- `FOUNDRY_AGENT_NAME`

`AIOPS_AGENT_ORCHESTRATION_MODE=maf` is the default. Operations Copilot invokes
Foundry agents through Microsoft Agent Framework and selects specialists from the
user's question before falling back to the current page. To roll back, set
`AIOPS_AGENT_ORCHESTRATION_MODE=deterministic` in the protected setup and
existing API snapshot, review the plan, and re-apply the deployment.

Narration is optional by construction. If the agent is unreachable or
unconfigured, the endpoint still returns the retrieved records with a warning
rather than failing — a narration outage must not take down a surface that
already has evidenced answers.

Foundry prompt agents have no ARM resource type, so the agent is created after
apply by `create-foundry-agent.sh` through the data-plane REST API. Re-running
it is safe: it adds a version rather than failing. To change the agent's
instructions, edit `local.agent_instructions` in `foundry.tf` and re-apply — the
hash of the instructions is a replace trigger.

## Fabric

`enable_fabric` defaults to **false**, because a Fabric capacity bills
continuously from the moment it is created, whether or not anything uses it.
The rest of the platform deploys and runs without it.

```bash
./infra/scripts/deploy.sh apply -var enable_fabric=true
```

Two things to know before enabling it:

- The workspace and lakehouse need the tenant setting *"Service principals can
  use Fabric APIs"* to be enabled for the deploying principal. Without it,
  those two resources fail even though the capacity is created.
- Pause the capacity when idle to stop it billing.

### Digital Twin Builder semantic canvas

The lakehouse tables written by `fabric sync` are the application's
system-of-record ontology. Fabric's native visual canvas is a separate
Digital Twin Builder item that can be generated from those live tables:

```bash
# Read the live lakehouse with the deployment SPN.
export AZURE_TENANT_ID=...
export AZURE_CLIENT_ID=...
export AZURE_CLIENT_SECRET=...
python3 infra/scripts/generate_digital_twin_builder.py \
  --workspace-id <workspace-id> \
  --lakehouse-id <lakehouse-id> \
  --output /tmp/digital-twin-builder-definition.json

# Create or update the canvas with an interactively authenticated user.
az login
python3 infra/scripts/push_digital_twin_builder.py \
  --workspace-id <workspace-id> \
  --definition /tmp/digital-twin-builder-definition.json \
  --display-name "Operational Context Graph"
```

Enable the Fabric tenant setting **Digital Twin Builder (preview)** first.
The generator discovers entity and relationship types from the lakehouse, so
new subscription rows do not require regeneration. Re-run it only when the
ontology's types change. Fabric's Digital Twin Builder create/update API
currently supports user identity only; service principals and managed
identities cannot push the canvas.

## Notable configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `enable_fabric` | `false` | See above. |
| `deploy_images` | `false` | Set true only after the first push. |
| `image_tag` | `v1` | Deliberately not `latest`: a mutable tag makes the running revision unidentifiable. |
| `foundry_model_capacity` | `50` | Thousands of TPM. The provider default of 1 throttles almost immediately. |
| `api_external_ingress` | `true` | The browser currently calls the API directly. Set false once calls are proxied through the web tier. |
| `create_foundry_agent` | `true` | Requires bash and curl on the machine running Terraform. |

## Security notes

- The API bearer token is generated and injected as a Container Apps secret.
  Retrieve it with
  acquire an Entra access token for the configured Operations API audience.
- The subscription policy currently forces Key Vault public access off, so the
  bootstrap secret is not written there from the local machine. Add a private
  endpoint or an approved network path before storing it in Key Vault.
- Foundry key authentication is disabled (`local_auth_enabled = false`); the
  apps authenticate with their managed identity.
- The apps hold `Azure AI User`, not `Azure AI Project Manager`: they can invoke
  the agent but cannot create or modify one.
- The web tier currently authenticates to the API with a single shared token
  granting `admin`. Front the API with Entra
  (`AIOPS_API_AUTH=gateway`) and carry end-user identity through before
  exposing this beyond a demo.
