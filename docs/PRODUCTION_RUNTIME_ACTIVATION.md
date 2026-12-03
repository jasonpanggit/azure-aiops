# Production Runtime Activation

The deployed API treats the latest published Fabric Ontology and OneLake tables
as the authoritative operational snapshot. `SubscriptionConnection` credentials
remain isolated per connection and are used only for connection-scoped Azure
Resource Graph discovery. Production mode never loads fixture or mock data.

## Required deployment configuration

| Setting | Purpose |
| --- | --- |
| `AIOPS_RUNTIME_MODE=production` | Disables direct fixture/local snapshot providers. |
| `AIOPS_LOCAL_SEED=0` | Prevents local fixture seeding. |
| `AIOPS_HOME` | OneLake root (`abfss://<workspace>@onelake.dfs.fabric.microsoft.com/<lakehouse>/Files/aiops`) holding the connection registry, risk exceptions, cached CVE enrichment, and isolated discovery generations. |
| `AIOPS_API_AUTH=entra` | Validates browser access tokens directly against Entra JWKS. |
| `AIOPS_ENTRA_TENANT_ID` | Entra tenant allowed to issue API tokens. |
| `AIOPS_ENTRA_AUDIENCE` | Exact API audience expected in the token `aud` claim. |
| `AIOPS_API_GATEWAY_GRANTS` | Explicit subject-to-role/scope authorization map. |
| `AIOPS_CONNECTION_KEY_VAULT` | Key Vault used for submitted SPN secrets. |
| `AIOPS_ENABLE_FABRIC=true` | Enables Fabric-backed runtime providers. |
| `FABRIC_WORKSPACE_ID` | Immutable Fabric workspace ID. |
| `FABRIC_LAKEHOUSE_ID` | Immutable operational-context Lakehouse ID. |
| `FABRIC_ONTOLOGY_NAME` | Published ontology item name. |
| `AZURE_CLIENT_ID` | User-assigned managed identity selected by Azure Identity. |
| `FOUNDRY_PROJECT_ENDPOINT` | Operations Copilot Foundry project endpoint. |
| `FOUNDRY_AGENT_NAME` | Existing governed prompt-agent name. |
| `AIOPS_AGENT_ORCHESTRATION_MODE=maf` | Default Operations Copilot orchestration mode. Selects specialists by user intent first and invokes Foundry agents through Microsoft Agent Framework. Set to `deterministic` only for the legacy page-anchored rollback path. |
| `FOUNDRY_<SPECIALIST>_AGENT_NAME` | Optional per-specialist Foundry agent names, e.g. `FOUNDRY_NETWORK_AGENT_NAME`, `FOUNDRY_GOVERNANCE_AGENT_NAME`, and `FOUNDRY_REMEDIATION_AGENT_NAME`. |
| `AIOPS_PROVIDER_REFRESH_SECONDS` | Safe provider refresh interval; default `30`. |
| `AIOPS_PROVIDER_STALE_HOURS` | Freshness threshold; default `24`. |
| `AIOPS_INVENTORY_READER_STAGE` | `default-off` retains the existing reader. `shadow` serves it while asynchronously comparing a verified source with the SQL product. `canary` selects the product only for an allowlisted subscription scope after a matching comparison; mismatch or unavailable SQL returns an error, not a local fallback. `default-on` selects the SQL product directly and fails closed. |
| `AIOPS_INVENTORY_CANARY_SCOPES` | Required for `canary`: a JSON array of subscription IDs. A nonempty scope selects the canary only when every requested subscription is allowlisted; unrestricted scopes or scopes containing an unlisted subscription do not select it. Unsupported dimensions within a selected canary fail closed. |
| `AIOPS_AKV_BOOTSTRAP_ENABLED` | Enables the startup sync of explicitly mapped container secrets into Key Vault. |
| `AIOPS_AKV_BOOTSTRAP_SECRETS` | JSON map of Key Vault names to secret-backed environment variables. |

The SQL reader takes the query version and evidence timestamp from the product's
source-generation manifest, not from an individual result page. A missing,
invalid, oversized or timestamp-less source manifest makes that read unavailable.
Shadow and canary compare the serving local snapshot with the verified source
and SQL product; a different local generation or projection blocks canary.
The product manifest identifies the source generation but does not bind a
separate hash of the source manifest.
Inventory SQL adapter metrics record count, page, lookup, scan and containment
query duration, outcome and returned rows with fixed dimensions. Returned rows
are client-side materialization counts, not database rows examined.
Inventory publication metrics record projection, stage, verification, pointer
and overall publication duration and outcome, plus declared and verified table
counts. A pointer outcome of `not_completed` can include an uncertain response;
it does not prove that the pointer remained unchanged. Metric recording failures
are logged without exporter error details and do not alter publication.
Canary comparison currently reloads and compares the bounded source for each
selected request; its production latency and concurrency have not been qualified.

Shadow comparisons are capped at one concurrent comparison per API process,
50,000 scoped rows, and 128 MiB of verified source artifacts. Skipped,
incomplete, or mismatched comparisons are recorded as blocked; they do not
qualify a cutover. Canary uses the same bounded comparison and serves the
generation it verified. These controls do not establish live deployment,
capacity, domain-preservation, or rollback evidence.

For future rollback validation, select the API URL from the deployed Terraform
output and the token resource from the same setup's API registration. Set
`AIOPS_AGENT_ORCHESTRATION_MODE=deterministic` in the protected setup file,
and reconcile the same entry in an existing API's protected imported
environment snapshot before applying and recording the baseline. Then change
both approved entries to `maf`, review the plan, apply, and compare. The
snapshot guard refuses a mismatch; changing the setup file alone does not
change an existing API:

```bash
API_URL="$(terraform -chdir=infra/terraform output -raw api_url)"
API_RESOURCE="api://<setup-api-client-id>"
./infra/scripts/deploy.sh apply
python3 scripts/evaluate_agents.py --api "$API_URL" --resource "$API_RESOURCE" \
  --out .planning/eval/deterministic.json
# Reconcile AIOPS_AGENT_ORCHESTRATION_MODE to maf in setup and the snapshot.
./infra/scripts/deploy.sh apply
python3 scripts/evaluate_agents.py \
  --api "$API_URL" --resource "$API_RESOURCE" \
  --out .planning/eval/maf.json \
  --baseline .planning/eval/deterministic.json
```

Keep MAF enabled while routing, narration, groundedness, and tool correctness
remain at or above the deterministic baseline. To roll back, set
`AIOPS_AGENT_ORCHESTRATION_MODE=deterministic` in both approved inputs,
review the plan, and re-apply.

The Container App identity requires:

- Key Vault secret read/write access for connection credential references.
- `Contributor` on the Fabric workspace and access to its capacity/Lakehouse;
  this also grants the OneLake read/write that `AIOPS_HOME` needs.
- `Azure AI User`/Foundry Agent Consumer access to the Foundry project.
- Network reachability to private Key Vault, OneLake, Fabric, and Foundry
  endpoints.

For an explicitly version-pinned Foundry agent, the API calls the agent consumer
Responses endpoint with `x-agent-version-override` and accepts the response only
when its agent reference confirms the configured name and immutable version.
This does not require changing the consumer endpoint's default version.

### Startup secret synchronization

The API image runs `api.akv_bootstrap` before Uvicorn starts. When enabled, it
uses the API Container App's user-assigned managed identity (`AZURE_CLIENT_ID`)
and writes only the allowlisted `AIOPS_AKV_BOOTSTRAP_SECRETS` mappings.

The default deployment maps nothing (`{}`), because no secret-backed
environment variable is required now that all durable state lives in OneLake
and is reached with the managed identity. Add entries here only when a new
secret-backed variable is introduced.

Values are read from Container Apps secret-backed environment variables, are
never logged, and are not rewritten when unchanged. A missing secret is
created; other Key Vault read/write failures fail container startup rather than
leaving a misleadingly healthy deployment. The app identity therefore needs
Key Vault Secrets Officer access and private-endpoint network reachability.

The production web image must be built with
`NEXT_PUBLIC_ENTRA_CLIENT_ID`, `NEXT_PUBLIC_ENTRA_TENANT_ID`, and
`NEXT_PUBLIC_ENTRA_API_SCOPE`. `infra/scripts/build-and-push.sh` requires and
passes all three values. The deployed web app never receives or serves a static
admin token; `/api/dev-token` is available only outside `NODE_ENV=production`.

Container Apps liveness uses `/health`; readiness uses `/ready`. A process stays
alive when an upstream refresh fails, but `/ready` returns `503` until every
required configured provider has a safe snapshot.

## Onboard, discover, publish, and activate

Create protected connector and Fabric configuration files from
`config.example.yaml` and `fabric.config.example.yaml`. Use Key Vault references,
not inline SPN secrets.

```bash
uv run aiops-inventory subscriptions add hub-prod \
  --config /secure/config.yaml \
  --tenant-id "$HUB_TENANT_ID" \
  --subscription-id "$HUB_SUBSCRIPTION_ID" \
  --client-id "$HUB_CLIENT_ID" \
  --secret-ref "keyvault://<your-vault-name>/secrets/hub-discovery-spn" \
  --business-service "Shared Platform" \
  --application "Hub Network" \
  --environment prod \
  --project-owner "Platform Operations"

uv run aiops-inventory subscriptions add spoke-prod \
  --config /secure/config.yaml \
  --tenant-id "$SPOKE_TENANT_ID" \
  --subscription-id "$SPOKE_SUBSCRIPTION_ID" \
  --client-id "$SPOKE_CLIENT_ID" \
  --secret-ref "keyvault://<your-vault-name>/secrets/spoke-discovery-spn" \
  --business-service Payments \
  --application "Payments API" \
  --environment prod \
  --project-owner "Payments Operations"

uv run aiops-inventory activate \
  --config /secure/config.yaml \
  --fabric-config /secure/fabric.config.yaml \
  --connection-id hub-prod \
  --connection-id spoke-prod
```

`activate` performs the supported production sequence:

1. Validate SPN authentication, subscription reachability, ARG, network,
   patch/update, Advisor, and resource-change access for each connection.
2. Run discovery in each connection's isolated dataset root.
3. Build a deduplicated combined snapshot while retaining connection,
   subscription, business-service, application, environment, and owner lineage.
4. Publish Bronze/Silver/ontology Delta tables to OneLake and publish the Fabric
   Ontology definition.
5. Construct the semantic engine and return the activated ontology version.

The API checks the Fabric semantic version every refresh interval. To activate
immediately:

```bash
curl -fsS -X POST \
  -H "Authorization: Bearer $API_TOKEN" \
  "$API_URL/api/v1/runtime/refresh"
```

Refresh is atomic. A failed refresh retains the last good provider and reports
`degraded`; it never replaces current data with an empty snapshot.

## Health and failure states

`GET /health` and `GET /ready` report:

- provider configured/loaded state;
- `ontology_version`;
- last successful discovery and ontology publication timestamps;
- provider and aggregate freshness;
- degraded reason;
- retry attempts and next retry time.

States are:

- `ready`: current provider loaded.
- `partial`: provider loaded with an explicitly incomplete optional projection.
- `stale`: loaded snapshot exceeds the freshness threshold.
- `degraded`: last good provider retained after refresh/runtime failure.
- `unavailable`: no safe provider has ever loaded.
- `disabled`: optional provider is not configured.

Provider failures return `503 provider_unavailable`; routes never turn a provider
failure into a successful empty payload. The Copilot can return governed
retrieval without narration when Foundry is degraded, and records that degraded
state in provider health.

### Entra app registration prerequisites

`EntraJwtAuthenticator` validates access tokens against the Entra **v2.0**
issuer (`https://login.microsoftonline.com/{tenant}/v2.0`). The app
registration used as the API audience must request v2.0 access tokens, or
Entra issues v1.0 tokens (`https://sts.windows.net/{tenant}/` issuer) that
this validator rejects with `Entra access token is invalid` even though the
token itself is otherwise valid. Set this explicitly — it is not the app
registration default:

```bash
OBJECT_ID="$(az ad app show --id "$ENTRA_WEB_CLIENT_ID" --query id -o tsv)"
az rest --method PATCH \
  --url "https://graph.microsoft.com/v1.0/applications/${OBJECT_ID}" \
  --headers "Content-Type=application/json" \
  --body '{"api":{"requestedAccessTokenVersion":2}}'
```

Verify with `az ad app show --id "$ENTRA_WEB_CLIENT_ID" --query api.requestedAccessTokenVersion`
(expect `2`). Also confirm `identifierUris` includes the exact
`AIOPS_ENTRA_AUDIENCE` value and `api.oauth2PermissionScopes` has an enabled
delegated scope (e.g. `access_as_user`) matching `NEXT_PUBLIC_ENTRA_API_SCOPE`.
After changing `requestedAccessTokenVersion`, users must sign out/in again —
already-cached v1.0 tokens remain invalid until MSAL acquires a fresh token.
In these commands, `ENTRA_WEB_CLIENT_ID` is a legacy variable name: set it to
the application client ID used by `AIOPS_ENTRA_AUDIENCE`, which need not be the
web client's own application ID.

For delegated Data Agent OBO or `AIOPS_BIND_DELEGATED_USER_RECORDS`, configure
`AIOPS_ENTRA_REQUIRED_USER_SCOPE` with that complete API scope URI. The API
requires the exact scope value in the signed token's `scp` claim when deriving
a delegated user; unrelated scopes do not qualify. Ordinary authentication
does not require this setting. With record binding enabled, an eligible direct
user is denied rather than silently using legacy records if the scope or
object-ID authorization is invalid; missing scope configuration is reported as
unavailable. An unrecognized binding flag also fails closed as unavailable
instead of switching to legacy records. With a valid flag setting, static,
gateway, and restricted-query requests retain their legacy record behavior
and cannot access bound records.
A snapshot declaration may narrow an otherwise unrestricted authorized query
without losing the user binding; the narrowed scope still governs the
investigation and does not permit a restricted Data Agent query.

Fenced bound request admission also reserves the legacy principal-and-request-key
namespace before dispatch. This prevents a later binding-disabled revision
from rerunning a request admitted by fenced code; receipts remain readable only
by their original owner and exact scope. A failed bound admission may leave an
unconfirmed fence without a completed receipt. Older revisions can report that
fence as unavailable rather than expose it. Existing unbound threads and
receipts are not automatically adopted or migrated when binding is enabled;
disabling it likewise does not make bound records readable.

Some earlier API revisions do not implement request-key admission at all and
silently discard the field. A writer on such a revision can bypass the fence,
even when its traffic weight is zero if revision-specific ingress remains
reachable. Verify each reachable writer and rollback revision; block admission
to incompatible writers before relying on request-key recovery. Waiting for
the key window to expire does not make an incompatible writer enforce keys.

An older binding-enabled writer without the fence reserves only its
owner-specific path. Different owners, or a later unbound writer, can therefore
readmit the same principal and request key even after the older writer stops:
draining overlapping revisions alone does not cover its historical receipts.
The same risk applies when rolling back from fenced code to an older
binding-enabled writer.

For these handovers, stop new request admissions through every ingress path,
drain in-flight requests, and keep admissions stopped until more than the
15-minute admission window plus the 60-second future-key allowance has elapsed
since the last possible admission, with an additional verified inter-revision
clock-skew margin. The boundary is inclusive: exactly 16 minutes is not enough.
Recalculate this interval if the request-store constants change. If the pause
or the last possible admission cannot be established, do not proceed with the
handover. This prevents readmission; it does not migrate historical receipts
or make them readable to another owner.

`infra/scripts/deploy.sh` supplies Terraform's `entra_api_user_scope` from the
selected setup file's `NEXT_PUBLIC_ENTRA_API_SCOPE`. When the default-off
`enable_fabric_data_agent_obo_identity` is enabled, Terraform validates the
scope against the API audience. Only the separately opted-in attachment binds
it to the API. A deployment enabling record binding without that attachment
must configure the same API environment setting explicitly. This is the
**incoming API scope**, not the downstream
Fabric permission or consent; setting it neither enables Data Agent
enrichment nor grants access. Do not enable bound-record rollout until the
existing mixed-version and record-continuity checks are complete.

For saved plans, the deployment guard accepts Terraform's exact `"true"` and
`"false"` string representations for the provisioning and attachment opt-ins
as well as JSON booleans. The separate delegation-diagnostic flag remains a
JSON boolean controlled by the selected setup file.

The optional identity is only the confidential-client credential; provisioning
it does not attach it or configure federation or consent. Attachment is a
separate, default-off `enable_fabric_data_agent_obo_identity_attachment`
Terraform input. For `deploy.sh`, explicitly set
`AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY=true` in the selected protected setup
file after reviewing all active revisions and rollback paths; the wrapper
ignores an ambient Terraform value for this switch. Attachment exposes the
identity to every active revision by default, not just a newly created one.
The diagnostic also requires this attachment opt-in.

For a saved plan, `deploy.sh` checks that the inputs match the selected setup.
When attachment is enabled, it inspects and applies the same owner-only
temporary copy of the plan, then removes the copy; a forced termination can
leave that copy for manual cleanup. Unsaved applies follow the normal Terraform
workflow. Set `AIOPS_DEFER_CATALOG_PUBLICATION=true` to defer the wrapper's
usual Fabric catalog publication when the deployment is intended only to
change the API.

Review the complete plan and active revisions before attachment: Azure makes
the identity available to all active revisions, including zero-traffic
revisions. Identical images, a specialist promotion artifact, and a locally
cached Docker image are not prerequisites for attaching the identity. The
setup-input check does not establish live caller authorization, safe traffic,
revision retirement, or rollback.

Earlier versions used `enable_fabric_data_agent_obo_identity` for both
provisioning and attachment. For an existing deployment, review the live
attachment and imported environment before applying the new default: it may
remove the identity or fail an environment precondition. A saved plan from
before the separate attachment gate is rejected by `deploy.sh` when the
identity provisioning opt-in was enabled; generate and review a new plan.
A federated credential lets the
trusted workload authenticate as the **app registration**, potentially using
that application's own role assignments as well as delegated access. An
API-only managed identity does not constrain the app registration's existing
privileges.

Before promoting or rolling back specialist configuration, independently
compare the SHA-256 of `/app/src/operations/specialists.v1.json` in its
digest-pinned image with its `AIOPS_SPECIALIST_MANIFEST_DIGEST` and the
reviewed promotion artifact. A healthy revision or a `validated_promotion`
environment value does not prove that the image contains the validated
manifest. Resolve a mismatch for that specialist release; do not rewrite the
snapshot or fabricate a promotion artifact. Matching digests do not replace
live provider-version and caller-authorization parity checks. Specialist
release validation is separate from testing Data Agent identity delegation.

The current deployment's API audience is also the setup service principal,
which has subscription-level Contributor and Fabric workspace Admin. Do not
federate the API workload to that registration. When no separate OBO audience
is selected, the opt-in Terraform identity and saved-plan guard continue to
reject an API application matching the selected deployment service principal.
This detects that specific collision only; a different application can still
have privileged roles, external credentials, or other trusted workloads. Review
its assignments and credentials separately. Do not rotate or remove the setup
application's existing credentials without a separate dependency review and
approval.

As an alternative to replacing the primary API audience, a reviewed setup can
select a separate Data Agent OBO audience and its exposed delegated scope:

```text
AIOPS_DATA_AGENT_OBO_AUDIENCE=api://<dedicated-application-client-id>
NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE=api://<dedicated-application-client-id>/<scope>
```

Both settings are optional together. Use a lowercase, nonzero application
client ID. The saved-plan and Terraform guards require a valid primary scope,
a separate dedicated application distinct from both the primary API and the
web client, and an actual OBO application distinct from the deployment
principal. When attachment is enabled, Terraform binds the dedicated audience
and scope to the API and sets the server-side client allowlist from the
selected web client ID. A stale or secret-backed imported binding is rejected.
The identity resource itself
also checks these prerequisites, including when targeted independently.

The explicit `create_dedicated_fabric_user_delegation` entry point requires
those server-owned bindings and matching authenticators, scope and allowlist.
It validates both signed assertions and requires matching tenant, user object
ID and allowed OAuth client ID before redeeming the dedicated assertion with
the dedicated application's client ID. Configuring any dedicated binding
prevents the primary-assertion path from being used, including when the
dedicated configuration is incomplete. Matching client IDs alone do not prove
the tokens came from the same physical session or device. The primary API's
object-ID grant and unrestricted-scope checks still apply.

The web build takes the
optional `NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE` from the selected setup file. When
set, the Fabric medallion page offers a user-initiated delegation diagnostic
using separate primary and dedicated user tokens. It requires the matching
protected API route and reviewed server configuration. A successful exchange
does **not** establish Data Agent access, queryability, source isolation, or
enrichment. The diagnostic remains hidden when the setting is absent and does
not activate enrichment. A different audience alone does not establish least
privilege or exclusive client authentication.

Operations Copilot also offers an explicit **Fabric Data Agent** answer source.
It sends the selected application scope and a question to
`POST /api/v1/fabric-data-agent/query` with the same account-bound primary and
dedicated assertions. The API validates the user and scope, exchanges the
dedicated assertion, and invokes the setup-selected Data Agent as that user.
Only unrestricted effective application scopes are supported: restricted
scope is rejected rather than widened, and Fabric still enforces the user's
own access. Returned text is labeled as Fabric output, not verified Copilot
evidence, and does not enter the canonical investigation thread. The query
route does not depend on the diagnostic flag. It requires the configured
dedicated identity and audience, the web build's matching scope, an
object-ID-bound local grant, and the user's Fabric consent and access.
Deployment of this code and its bindings must be verified separately.

In builds containing durable request recovery, deterministic and canonical
`POST /api/v1/copilot/investigate` requests with a `request_key` are admitted
once before provider dispatch and return an exact retained thread revision only
after the result and receipt are durably recorded. The request key must be
within the 15-minute admission window, allowing 60 seconds of clock skew.
Receipts remain readable for 24 hours; thread history has separate idle and
absolute retention limits. Authorized receipt and history reads do not renew
retention or rerun work. An accepted but unconfirmed receipt is not evidence
that a request failed or was cancelled, and its key cannot dispatch again.
Each newly retained keyed turn includes its request key so authorized history can
distinguish identical questions if receipt completion fails. This does not
change the receipt's status, and an absent turn does not prove work did not run.
Deterministic follow-up questions do not use prior turns as model context,
even when their results are retained in the same scope-bound thread.

Keyed requests without the required durable store fail before provider
dispatch. Canonical continuations use the exact reviewed thread revision and
do not automatically reconcile a concurrent change. Unkeyed requests retain
their legacy behavior. These guarantees apply only after the appropriate image
and its atomic OneLake storage have been qualified and deployed; older API
revisions may discard request keys. They do not establish the outcome of
earlier unconfirmed requests, which must not be retried on the assumption that
their keys were enforced.

The diagnostic is independently default-off on the API. Only after the
identity and deployment changes are approved, set
`AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK=true` in the selected protected
setup file and enable `enable_fabric_data_agent_obo_identity` in the reviewed
Terraform inputs, along with `AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY=true` in the
setup file for `deploy.sh`. `deploy.sh` reads both switches from that setup
file, defaults them to false, and prevents ambient Terraform variables from
enabling them. The Terraform and saved-plan guards require the dedicated
binding and reject conflicting, stale, or secret-backed imported API
environment values.
A web image containing the optional scope can show the control even while
the server remains disabled; it will not make the server available.

The diagnostic route requires a directly authenticated user with unrestricted read scope
and an explicit object-ID-bound grant. It validates the primary and dedicated
user assertions against the same tenant, user, and allowed web client, then
exchanges the dedicated assertion once and discards the resulting Fabric token.
It never calls the Data Agent. Its `204` response proves only that Entra
accepted the exchange. Responses are marked `Cache-Control: no-store`; errors
are generic. The diagnostic's additional binding validation runs in worker
threads with at most four slots per API process; the existing primary
authentication runs separately. There are also at most four active token
exchanges per process, with no wait for either slot. The exchange has a
15-second cancellation deadline, not a hard end-to-end latency guarantee:
signature validation and async credential cleanup can take longer.
Review the application and model destinations, retention, and geographic handling:
[Microsoft notes](https://learn.microsoft.com/fabric/data-science/data-agent-mcp-server)
that MCP responses can leave Fabric's compliance boundary or region.

For a documented `interaction_required` response, the local OBO credential
preserves bounded, syntactically valid claims JSON with a nonempty
`access_token` object only from the expected tenant's public-cloud Entra token
endpoint. It does not validate every claim's semantics. Other authentication
errors remain sanitized failures. The application treats the claims request as
request-local policy metadata, not a Fabric token, and does not intentionally
log or persist it. The browser sends the requested claims to Entra; MSAL's
normal browser token and temporary-state cache remains a separate storage
boundary. The check uses a separate MSAL client with its own silent logger and
server telemetry disabled, without suppressing ordinary sign-in logs. It
remains unavailable while `msal.browser.log.level` is nonempty or
`msal.browser.log.pii` is `true` in session storage, because MSAL's debug
settings can override that logger. Browser extensions and network inspection
remain separate logging boundaries. The Azure Identity SDK buffers the
response before the local size checks apply. The query route exchanges the assertion before invoking the MCP transport so
that it can forward this Entra challenge; the transport does not handle a
separate Fabric MCP 401 challenge. For both user-delegated endpoints,
the browser requests `cp1` only for the dedicated audience, accepts only a
bounded tenant-specific challenge, and retries once with a fresh token.
The API forwards a challenge only when the validated dedicated access token
advertises `cp1`; the dedicated registration must request the `xms_cc`
optional access-token claim for Entra to emit that capability. Interactive
sign-in requires a separate user click. This browser support does not by
itself prove an end-to-end deployment or any live Conditional Access policy.

MSAL Browser popup and silent-iframe responses use the existing registered
web-origin redirect. The root callback runs the
[MSAL redirect bridge](https://learn.microsoft.com/entra/msal/javascript/browser/redirect-bridge)
outside `MsalProvider`; ordinary redirect sign-in continues through the
provider. Do not add a `Cross-Origin-Opener-Policy` header to the callback:
it can prevent the bridge from reaching the requesting window.

The OBO wrapper sanitizes the token-endpoint failure before Azure Identity
logs it, disables credential HTTP logging, and disallows OBO retries and
redirects. Its private SDK hook is reviewed only for Azure Identity `1.25.3`;
other versions fail closed and emit `fabric_obo_sdk_version_not_reviewed`
until the hook, logging, and challenge behavior are reviewed again. The lockfile
selects that version for the API image. Do not enable credential request or
response body logging, and review logging and retention at proxies and other
instrumentation separately; the wrapper does not control those systems.

After confirming the API application is appropriately isolated, verifying that
the deployed identity is attached only to the API, and obtaining approval for
the Entra change, the API app registration's federated credential must use the
setup-derived tenant issuer `https://login.microsoftonline.com/<tenant-id>/v2.0`,
the identity's **object ID** from `fabric_data_agent_obo_credential_identity`
as subject, and `api://AzureADTokenExchange` as the global-cloud audience.
The identity's client ID is not the federated subject. See
[Microsoft's managed-identity federation guidance](https://learn.microsoft.com/entra/workload-id/workload-identity-federation-config-app-trust-managed-identity).
An API-only identity attachment does not eliminate other active credentials on
the app registration; review their owners and dependencies before claiming
exclusive client authentication or rotating any credential.
The Fabric token must still represent the signed-in user. Direct Data Agent MCP
uses the Fabric `.default` token scope, which can include previously granted
delegated permissions for that resource. Review all existing Fabric grants.
For the configured dedicated application, a user-specific
`DataAgent.Execute.All` grant supported a real browser-driven OBO exchange
and Data Agent query; this does not establish access for other users. Adding a permission to an app's
`requiredResourceAccess` records a request; it does not grant consent. A
dedicated OBO registration does not need the default Microsoft Graph
`User.Read` request solely for this exchange; review existing dependencies
and grants before removing it. A direct Azure CLI user token with only
`user_impersonation` in its delegated scope claim successfully queried the
selected agent on 2026-11-10; that token did not contain
`DataAgent.Execute.All`. The selected Fabric service principal did not
advertise `user_impersonation` in its delegated scope list, but did advertise
`DataAgent.Execute.All`. These first-party-client observations do not prove
that either permission is available or sufficient for every custom OBO client.
Do not grant one on that basis alone. Managed-identity and other SDK logs still
require appropriate access and retention controls.

#### Resource-observation membership remains blocked

The locally verified ontology ingestion generation does not publish
`inventory/resource_observations`. The separate inventory refresh publishes
that dataset, but its manifest lacks the ontology ingestion coverage proof,
and its resource projection excludes VM and Arc machines. A dataset carried
forward into a newer manifest is not evidence that it was observed in that
generation. The bound `exposure/source_partition_rows` contains ARG
`resources` payloads, but is not an established typed resource-observation
membership contract.

For a future consumer, `verify_bound_resource_query` provides an **opt-in
query-identity proof**, not a membership decision. The built-in ARG REST
adapter records bounded SHA-256 digests of the query text in each
response-associated HTTP request, including the supported four- and
sixteen-way hash-partition requests and fallback attempts. The coverage
receipt is part of the bound ingestion manifest; verification re-reads that
exact generation with a required positive, server-controlled total-byte limit
and compares the ordered request digests to the current trusted query catalog
and partition predicates. A changed filter is rejected even when name and
version are unchanged. Legacy verification remains unchanged.

The proof trusts the built-in source, the default HTTP transport and ARG
provider, and the authority supplying the source binding; it is not a
provider-signed execution attestation. Requests without inspectable matching
endpoint, scope and options, custom requesters or sources, CLI acquisitions,
old receipts, and readers without an explicit bounded-read interface cannot
produce this proof. SHA-256 digests do not authorize a caller or establish
which generation a Data Agent actually queried.

No `present_as_of` or `absent_as_of` decision is qualified. A future proof
must establish complete, scoped resource membership in the same verified
generation, including row identity and observation time, bounded reads,
an independently trusted resource-row limit, duplicates, and races. Partition
scans can span changes even when their initial and final totals agree;
completion-time freshness does not bound the start of an observation. Neither
absence nor provisioning state proves current resource lifecycle; even a
qualified absence would mean only “not observed in the source scope,” not that
the resource does not exist. The Gold active pointer and receipt, caller
authorization, and the generation actually queried by the Data Agent require
independent verification; source provenance alone does not establish them.

Any Data Agent access must use a validated signed-in user's delegated OBO
identity, not a direct managed-identity token. Microsoft states that the
agent honors the user's underlying source permissions, including applicable
row- and column-level security; see
[Fabric data agent sharing](https://learn.microsoft.com/fabric/data-science/data-agent-sharing).
That contract does not prove that the configured Fabric sources enforce the
application's narrower scopes. Local source verification does not establish
Fabric capacity availability or authorize production enrichment.

The local MCP transport requests `Accept-Encoding: identity` and accepts only
an absent or single `identity` content encoding. Compressed or ambiguous
encodings fail closed before JSON, event-stream, or notification bodies are
read. The accumulated response limit is 8 MiB, but network and HTTP client
allocations can occur before a chunk reaches this check. On 2026-11-10, one
direct signed-in-user query through this transport succeeded with independent
Gold source counts matching; that sample does not establish application OBO,
cross-user source isolation, or continued endpoint compatibility.

The local Gold evidence path bounds audit snapshots to 128 KiB of canonical
UTF-8 JSON and checks strings in chunks before full serialization. Data Agent
response collection also bounds content-entry count, all examined text
characters (including ignored whitespace), and retained UTF-8 bytes; oversized
input or invalid UTF-8 withholds the entire batch. These checks do not bound
data already buffered upstream, Python/JSON/model overhead, remote reads, or
elapsed time, and they do not enable production evidence admission.

Local candidate reconstruction also rejects selected ontology records that
are retired, internally inconsistent, or have an invalid or future lifecycle
start. It requires subscription-scoped resource IDs with a provider namespace
and complete resource type/name pairs, including for child and extension
resources; this structural check does not verify the provider or resource's
existence. The timestamp comes from the independently pinned ontology product,
not the Data Agent's claim. An active ontology record is not proof that the
Azure resource is currently active or that the agent queried that generation.

On 2026-11-09 UTC, a bounded read-only inspection of the selected Gold
Lakehouse returned one `DefaultReader` role: its wildcard Read rule includes
members with item `ReadAll`, and no role declared row constraints on either
ontology table. A second listing had the same collection ETag. On 2026-11-10,
the user reported that **Delegated identity mode** was selected for the
Terraform-matched SQL endpoint; the browser controller could not independently
inspect the settings frame. A separate read-only SQL check as the signed-in
Azure CLI user confirmed `VIEW DEFINITION` and SELECT access to both ontology
tables. It found no enabled security predicates on those tables, no `OLS_`
roles, and no direct `public` grants at the database, `dbo` schema, or
selected-table level. The caller was not a member of `db_owner` or
`db_datareader`, illustrating that the visible SQL metadata alone does not
explain every effective access path. These point-in-time observations do not
establish all effective Fabric or SQL permissions, cross-user filtering, or an
atomic snapshot.

For SQL analytics endpoints, [Microsoft documents two distinct data access
modes](https://learn.microsoft.com/fabric/onelake/security/sql-analytics-endpoint-onelake-security):
user identity mode applies OneLake roles, while delegated identity mode uses
the item owner's OneLake identity and applies SQL permissions. That SQL setting
is separate from the application's OAuth OBO flow. Microsoft states that new
endpoints start in delegated identity mode until switched; do not infer a
specific endpoint's mode from that default, role metadata, or an administrator's
successful query. Confirm the mode and effective SQL and OneLake grants, then
test allowed and denied users and restricted aggregates against the actual
Data Agent source. Elevated workspace roles may bypass the intended OneLake
filtering. Changing SQL access mode can
cancel queries across the workspace and remove existing security and metadata
objects, so inventory dependencies and obtain explicit approval before any
switch. To inspect without changing it, open the SQL analytics endpoint and
select **Security > View data access mode > Data access mode settings**; do
not select **Apply**.

#### App roles and subject grants

`AIOPS_API_GATEWAY_GRANTS` is the authorization source; a token or group
membership alone does not create an API grant. The direct authenticator first
resolves the signed-in subject, normally the preferred username, against that
map. For delegated OBO or bound records, it also resolves the signed user's
object ID and requires an independently configured object-ID grant. Both
resolutions must permit the requested action and scope.

When a token has a nonempty `roles` claim, `_gateway_grants` intersects it with
the configured subject's roles. When the claim is empty, the resolver retains
the configured grants except `ontology_maintainer`, which always requires its
explicit asserted role. Thus an empty claim does not by itself reject every
configured principal. A security group can be assigned an Entra app role, but
the API does not independently resolve group membership; any asserted role
still needs a matching subject grant.

For example, a user with an `admin` username grant and a separate `reader`
object-ID grant cannot use delegated access when the API token asserts only
`admin`: the object-ID grant is filtered out, even though `admin` permits reads.
An administrator can review an additional `reader` app-role assignment without
removing the existing `admin` assignment; obtain a fresh API token and confirm
that it asserts the roles needed by both grants. An object-ID `admin` grant
would authorize more than read and is not an equivalent least-privilege fix.
Role assignments and the object-ID grant are separate changes and require
their normal approval and rollout checks.

[`infra/scripts/configure-entra-app-roles.sh`](../infra/scripts/configure-entra-app-roles.sh)
is not a safe general-purpose reconciliation tool: its PATCH replaces the
application's complete `appRoles` array with three fixed roles, omitting
`ontology_maintainer` and `approver`. It assigns only the highest recognized
role per configured subject and reports some assignment failures without
failing the script. Do not run it as written against a registration with other
roles; use a reviewed reconciliation that preserves existing roles and
assignments. Any role or assignment change requires appropriate administrator
approval, and affected users must obtain a fresh token afterward.

### Administrator Entra configuration

Administrators can save the deployment's Entra values from `/admin`. The form
calls `POST /api/v1/admin/akv-config`; the API requires the `admin` role, accepts
only the fixed configuration fields, and writes fixed secret names using the
Container App managed identity. It never returns secret values or accepts
arbitrary Key Vault names. Saving these values does not mutate an existing
Container App revision; apply them through the normal deployment/revision
workflow before expecting build-time web settings or API authentication settings
to change.

## Hub/spoke end-to-end validation

```bash
API_URL="$(terraform -chdir=infra/terraform output -raw api_url)" \
WEB_URL="$(terraform -chdir=infra/terraform output -raw web_url)" \
API_TOKEN="$(az account get-access-token \
  --resource "$AIOPS_ENTRA_API_AUDIENCE" \
  --query accessToken -o tsv)" \
AIOPS_ARG_CONFIG=/secure/config.yaml \
AIOPS_FABRIC_CONFIG=/secure/fabric.config.yaml \
HUB_CONNECTION_ID=hub-prod \
SPOKE_CONNECTION_ID=spoke-prod \
infra/scripts/validate-runtime-e2e.sh
```

The check activates both subscriptions, refreshes the API, verifies all required
providers are loaded, asserts a real hub and spoke are present, verifies scoped
hub/spoke API reads, exercises vulnerability/incident/remediation APIs, and
checks that the deployed web application is reachable.
