# Operations Copilot Orchestration Rollout Runbook

**Plan:** 11-12 · **Owner:** Operations Copilot on-call · **Scope:** introducing the
canonical `OrchestrationService` behind a staged, reversible rollout.

This runbook is the operator procedure for moving the Operations Copilot from the
degraded Phase 10 baseline onto the governed canonical orchestrator **without a
big-bang break or a destructive thread/ledger migration**. Every stage is gated
by the predetermined absolute thresholds in
`tests/fixtures/copilot_release_thresholds.v1.json` and measured by
`scripts/evaluate_agents.py` against `tests/fixtures/copilot_evaluation_cases.v1.json`.

The rollout is controlled by two Terraform inputs on the API container app
(`infra/terraform/container_apps.tf`):

| Input | Meaning |
|---|---|
| `copilot_rollout_mode` | `compatibility` → `shadow` → `canary` → `default` |
| `copilot_canary_percentage` | bounded canonical-default traffic share while in `canary` |

These project to the running revision as `AIOPS_COPILOT_ROLLOUT_MODE`,
`AIOPS_COPILOT_CANARY_PERCENTAGE`, and the retained rollback target
`AIOPS_COPILOT_ROLLBACK_MODE` (always `compatibility`). The runtime orchestrator
selection (`agent_orchestration_mode`: `maf` / `deterministic` / `canonical`) is
orthogonal and unchanged; the **legacy `deterministic` page-anchored planners are
retained for rollback throughout Phase 11 and are not deleted by this plan.**

For an existing API, an approved rollout change also requires reconciling the
corresponding rollout entries in its protected imported environment snapshot
before reviewing the plan; changing Terraform inputs alone is rejected.
These settings do not by themselves establish that percentage-based routing
or live promotion is operational; qualify that runtime separately.

## Order of operations (create → validate → switch → observe → promote)

Each promotion is an additive revision deploy. The previous revision is retained
so a rollback is a revision/mode switch, never a rebuild.

### Stage 0 — Preconditions

1. Offline parity must pass: `.venv/bin/python scripts/validate_specialist_parity.py --offline`.
2. Live parity must pass (read-only) before any Foundry promotion:
   `bash infra/scripts/validate-runtime-e2e.sh` (a `blocked` live gate holds, it never counts as a pass).
3. The full corpus must be runnable against the candidate build.

Foundry MCP allowlists must be explicit and nonempty: omitting `allowed_tools`
defaults to all server tools, and an empty filter is not treated as proof of
no access. Specialists with no grant omit the MCP server instead. The live
check accepts both Foundry's `{"tool_names": [...]}` response and list-shaped
filters, and rejects duplicate or unrecognized MCP servers and unexpected
agent tools. It also checks each MCP URL, approval mode and project connection,
plus the configured Azure AI Search connection and index. Set
`FOUNDRY_OPERATIONS_MCP_CONNECTION_ID` and `FOUNDRY_AZURE_MCP_CONNECTION_ID`
to the full project connection resource IDs when running the gate manually;
when search is enabled, also set `FOUNDRY_AI_SEARCH_CONNECTION_ID` and
`FOUNDRY_AI_SEARCH_INDEX_NAME`. Terraform supplies these for candidate
publication. The shared coordinator and executive summary must have no tools.
The publisher sends an explicit `tools: []` for tool-free definitions, and
the live gate requires that explicit empty array on the executive prompt.
On creation, the provider version is read from the returned agent's
`versions.latest` entry; opaque IDs and the mutable `latest` alias are not
treated as version IDs.
To stage a tool-free executive without changing the existing agent's `latest`,
choose a separate `foundry_executive_agent_name_override` and use the single-agent
publisher with `FOUNDRY_AGENT_SPECIALIST_ID=executive_summary` and
`FOUNDRY_REQUIRE_NEW_AGENT=1`. A name conflict fails instead of adding a version.
The single create-only invocation can use the already authenticated Azure CLI
principal by setting `FOUNDRY_AUTH_MODE=azure_cli`; the script checks its tenant,
and the operator must also verify the selected subscription and endpoint. The
catalog publisher continues to use the configured deployment principal.
This only creates a candidate: retain its actual provider version and run the
full live parity and promotion process before activation.

To revalidate an already-created isolated executive without publishing any
other agents, set `foundry_selective_executive_agent_name` to its isolated name
and `foundry_selective_executive_provider_version` to its actual immutable
provider version. Leave `foundry_executive_agent_name_override` unchanged while
staging. Supply the existing validated promotion record through
`foundry_specialist_promotion_artifact`; first verify that its specialist and
coordinator mappings match the running revision. The publisher preserves every
other pinned mapping, checks the executive's exact projected prompt and model,
and runs the full offline and live parity gates. A held or failed check leaves
the existing promotion record untouched; the separate `.candidate` record is
not an activation artifact, and a blocked selective validation fails the
publication step. A different existing candidate record is never
overwritten. Review the resulting artifact and a later deployment plan before
switching revisions, including the rollback target and any manifest change.
Active-mode Terraform staging still evaluates the API's promotion gate: the
reviewed baseline artifact must match the checkout manifest and the running
specialist mapping. If the artifact is missing or its manifest differs, do
not fabricate a validated record or switch to legacy to make the plan pass.
Locate the reviewed baseline and reconcile the drift before staging.
Only on that later plan, select the candidate with
`foundry_executive_agent_name_override`. Keep the selective inputs in place
while candidate publication is enabled; disable candidate publication before
clearing them. Without the selective inputs, catalog publication still creates
new versions of the coordinator and every specialist. Retain the `.candidate`
receipt: revalidation of an already-promoted executive checks it and repeats both
parity gates without rewriting the promotion or rollback records.
As a runtime defense, executive-summary calls use the REST client with
`tool_choice: none` and `store: false`, and first verify that the exact pinned
provider version has a tool-free prompt definition. Missing pins, unverifiable
definitions, and configured tools fail closed before narration; the Agent
Framework client does not reliably forward per-run restrictions for agent
references. This does not authorize specialist tools. When the executive agent
is unavailable, synthesis returns deterministic findings rather than falling
back to a page specialist or shared narrator.
The local Azure-mediation configuration forces Foundry narration through the
REST client with `tool_choice: none` and `store: false`; returned tool-call
output is rejected. Setting any `AIOPS_AZURE_MCP_*` client setting enables
this boundary even if configuration is incomplete. Retrieval must complete
first through the API's governed executor, which receives the
request's effective scope. The Agent Framework adapter cannot enforce this
per-run boundary and refuses calls when it is required, including its async
Gold grounding entry point. Mediated specialist prompts also instruct the model
to use only supplied evidence rather than calling hosted tools. With mediation unset,
legacy hosted-tool behavior remains unchanged; the direct gateway bypass
therefore remains open and must not be mistaken for an authorized rollout.
A live test of
the pinned inventory candidate returned `mcp_list_tools` entries but no tool
call with `tool_choice: none`: the setting does not prevent MCP discovery or
prove that other callers cannot invoke tools directly. It does not make the
direct Azure MCP connection caller-scoped; candidate promotion remains held
until every Azure MCP call is mediated by the API or independently proven to
enforce the same scope contract. The API's `apps` identity is shared with the
web app and exposure-enrichment job, so allowlisting it does not identify the
API alone.

With mediation configured, exact Azure requests on `/copilot/investigate` can
be selected from natural language when the question supplies the selectors the
operation requires. The current deterministic routes cover subscription and
resource-group inventory, Advisor summaries and recommendations, cost totals,
role and policy assignments, service-health events, exact-resource health and
activity, named VM/App Service/Function App/deployment lookups, and public
Well-Architected guidance. A subscription must be explicit or uniquely
selected by the effective scope; resource and deployment lookups require their
exact names and resource group or ARM ID. The proposal still passes canonical
specialist/tool grants, argument validation, effective-scope authorization,
and response checks before provider I/O. Unsupported or incomplete requests do
not trigger a broader fallback query. Unrestricted Resource Graph and
workspace-log queries remain explicit-hint-only; arbitrary natural-language
text is never converted into KQL or Resource Graph.

The durable canonical overview drawer now routes those same recognized Azure
questions through the canonical executor after request admission, preserving
the exact thread revision and receipt. Other overview questions continue to
re-read the four server-owned aggregate sources. The inventory drawer also
routes recognized, fully specified Azure questions through the canonical
executor; other inventory questions remain inventory-specific. The Operations
heuristic planner still handles the non-Azure questions it recognizes,
including governed `search` where the selected specialist grants it; Azure
retrieval is not silently combined with knowledge search, and this does not
establish parity for every hosted knowledge source or direct-gateway caller.
Questions with no usable planned call return unavailable without tool I/O.

The local API has opt-in, request-bound Azure MCP hints on
`/copilot/investigate` for resource-group listing, exact VM and resource-health
lookup, Advisor category summaries and recommendations, role assignments,
service-health events, exact-resource activity logs, named deployment status,
and subscription cost totals. Azure hints use a 20-second wall-clock budget,
bounded by the orchestration policy and any shorter caller deadline. Each
requires an explicit subscription UUID, an authorized principal, the corresponding
specialist grant, and a scope with no other dimensions. VM lookup also
requires an explicit resource group and VM name, and validates the returned
resource ID against the exact request. Resource health requires an explicit
non-nested ARM resource ID and verifies the returned status belongs to that
resource.
Advisor summaries are restricted to subscription-wide category counts.
Recommendation listing validates subscription ownership of both recommendation
and affected resource IDs and reports truncation explicitly.
Role listing validates every assignment and definition scope and reports
truncation; inherited management-group roles are not exposed by this path.
Service health requires explicit attribution to the requested subscription and
omits other subscription identifiers.
Activity logs require one explicit non-nested resource ID and a bounded lookback;
each returned event must match that exact resource.
Deployment status requires an exact resource group and deployment name and
never exposes deployment parameters. Cost queries are limited to month-to-date
pre-tax subscription totals and report incomplete results.
The public Well-Architected service guide is also available to authorized
principals and granted specialists, including when a narrower scope applies;
it does not query subscription data. Subscription inventory is available only
when both the request and effective read grant are unrestricted, because the
upstream tool cannot filter subscriptions. Resource Graph queries and effective policy assignment
listing also require an unrestricted request and effective read grant; the
former has no subscription selector and the latter returns inherited
management-group assignments. Policy parameters are not exposed. Log queries
also require unrestricted request and read scopes: a workspace can contain
data from other resources and subscriptions. The supported `recent` and
`errors` queries use an explicit table, lookback, and row limit; arbitrary KQL
is not accepted.

Exact App Service and Function App lookups require a subscription, resource
group, and app name. The pinned Azure MCP release performs a specific ARM
lookup but its response omits the subscription ID: the API verifies the
returned name and resource group and relies on that pinned backend for the
subscription selection. The release's response contract and empty live
catalog results were inspected, but successful individual app responses have
not been validated against live resources. Do not treat them as live-qualified
until that evidence exists.
The client uses `AIOPS_AZURE_MCP_URL`, `AIOPS_AZURE_MCP_AUDIENCE`, and
`AIOPS_AZURE_MCP_API_CLIENT_ID`; all three are required, and the identity
must differ from `AZURE_CLIENT_ID`. Derive the gateway and audience from the
reviewed deployment configuration and attach an API-only identity before
enabling the client. Do not enable it or promote the candidates until gateway
access is restricted and positive and negative live bypass tests pass.
Local live probes using the existing platform credential verified fourteen
other request paths and a populated, truncated log query, not either app
lookup, the dedicated identity, or gateway isolation.

Pinned agents use their agent-specific Responses endpoint rather than the
project-wide Responses endpoint. A caller can be authorized for the former
while receiving HTTP 403 from the latter; do not grant the broad Foundry User
role solely to bypass that denial. Verify the exact version and caller's
permissions, and separately qualify the user and requested-scope authorization
of any specialist tools.
The REST runtime does not approve MCP requests. If a pinned agent requests
approval, it reports an error instead of returning a partial answer; an
approval-required test agent must not be activated as an unattended
specialist without a supported approval workflow.
The catalog probe uses the configured deployment principal; a passing catalog
comparison alone does not prove the actual Foundry caller's identity or
per-specialist authorization. Until a caller-specific verification is
implemented, even matching definitions and catalogs return
`specialist_caller_identity_unverified` with a blocked status and cannot
promote a candidate.
The checked-in Azure MCP gateway removes the incoming authorization and
principal/scope headers before forwarding, while the Azure MCP container
uses its own managed identity for Azure access. Consequently, a successful
tool call does not demonstrate enforcement of the requesting user's scope.
Closing this gate requires a supported caller-bound authorization path and
live positive and negative scope checks; changing the approval policy or
repeating a catalog check is insufficient.
Read-only probes confirmed that both the API workload identity and the Azure
MCP workload identity can obtain a token for the Azure MCP APIM audience and
successfully invoke `group_list`, despite neither identity appearing in the
API application's grant subjects. This confirms that the current APIM policy
does not enforce application grants; it is not an arbitrary-user or
cross-subscription scope test. The existing curator `AgenticIdentityToken`
connection does enforce its Operations MCP specialist grant, but that result
does not transfer to the separate Azure MCP gateway. Keep candidate promotion
held until Azure MCP calls are bound to an authorized specialist and the
effective request scope is enforced before the shared managed identity queries
Azure.

The Azure MCP Container App defaults to namespace mode, whose tool names do
not match the manifest's operation-level grants. A reviewed deployment can
opt into `azure_mcp_operation_catalog_enabled` to expose only the union of
manifest operations via `--tool`. This replaces the namespace catalog for
every caller of that app; check existing consumers and review the Terraform
plan before changing it. The pinned server initialized and listed the exact
manifest catalog locally, but the opt-in still requires deployed catalog and
latency validation. It does not establish caller-bound authorization or
approve a specialist promotion.

Microsoft documents two potential delegated paths for a custom MCP endpoint:
[custom OAuth identity passthrough with an Azure MCP OBO server](https://learn.microsoft.com/azure/developer/azure-mcp-server/how-to/deploy-remote-mcp-server-on-behalf-of)
and preview
[`AgentOnBehalfOfUser`](https://learn.microsoft.com/azure/foundry/agents/how-to/configure-user-delegation#configure-agentonbehalfofuser-preview).
Neither is configured or verified here. The former requires a separate
per-user sign-in and supported downstream permissions; the latter requires
the `AgentBlueprint` endpoint scheme and incoming user context. The current
project-managed-identity connection and gateway cannot simply be relabeled as
either path. Any candidate must also preserve specialist-level restrictions
and prove user and scope isolation, including denied cross-scope calls, before
promotion.

### Stage 1 — `compatibility`

- **Deploy:** `terraform apply -var 'copilot_rollout_mode=compatibility'` (default).
- **Behaviour:** serve the legacy projections to clients while recording canonical
  decisions for comparison. No client sees canonical output yet.
- **Validate:** offline + live parity pass; v1 and v2 reads both succeed.
- **Rollback:** none required — this is the safe baseline.

### Stage 2 — `shadow`

- **Deploy:** `terraform apply -var 'copilot_rollout_mode=shadow'`.
- **Behaviour:** for each turn, compute the canonical decision alongside the
  fallback and record the comparison. **Shadow reuses the already-collected
  deterministic inputs and never double-runs external tools or models, and never
  exposes a mutation** (per D-02, D-09, D-10).
- **Validate:** run the corpus; confirm zero deterministic safety/citation-integrity
  violations and that shadow adds no external tool/model calls.
- **Rollback:** `terraform apply -var 'copilot_rollout_mode=compatibility'`.

### Stage 3 — `canary`

- **Deploy:** `terraform apply -var 'copilot_rollout_mode=canary' -var 'copilot_canary_percentage=10'`.
- **Behaviour:** the canonical orchestrator becomes the default for the bounded
  traffic share only. Raise the percentage in reviewed increments (e.g. 10 → 25 → 50).
- **Automatic hold:** if any applicable predetermined threshold fails
  (`scripts/evaluate_agents.py … evaluate_gates`), the canary **holds
  automatically** — a deterministic safety or citation-integrity failure HOLDs the
  whole build; a model-quality, provider-parity, latency, reliability, or spend
  failure HOLDs OR DISABLES only the affected optional mode while the governed
  deterministic fallback stays available.
- **Validate:** completed-turn rate ≥ 0.98, timeout rate ≤ 0.01, latency and spend
  ceilings met for the served share.
- **Rollback:** `terraform apply -var 'copilot_rollout_mode=shadow'` (or
  `compatibility`) — the prior revision and threads are untouched.

### Stage 4 — `default`

- **Deploy:** `terraform apply -var 'copilot_rollout_mode=default'`.
- **Behaviour:** canonical default for all traffic; the deterministic fallback
  remains wired behind the rollback seam.
- **Promote Foundry versions only when live parity is green** and every applicable
  threshold row passes (`PROMOTE`). Any model threshold miss is recorded as a
  `HOLD` in `.planning/eval/copilot-orchestration-baseline.json`, never a fabricated pass.
- **Rollback:** `terraform apply -var 'copilot_rollout_mode=canary'` /
  `shadow` / `compatibility`, or redeploy the retained previous revision. No thread
  or ledger is rewritten.

## Rollback (any stage)

```sh
# Reverse one stage at a time; each is additive and non-destructive.
terraform apply -var 'copilot_rollout_mode=<previous-stage>'
# Or restore the retained previous revision:
az containerapp revision list -n <api-app> -g <rg> -o table
az containerapp ingress traffic set -n <api-app> -g <rg> --revision-weight <prior-revision>=100
```

Rollback restores the prior revision/mode and the retained `compatibility`
fallback. Threads and ledgers are **never** rewritten; v1 and v2 reads both keep
working.

## Legacy retirement (separately reviewed, out of scope for this plan)

The legacy page-anchored planners and v1 reads are **retained through Phase 11**.
Deletion is a **separate, separately reviewed post-promotion change** that may only
proceed after **zero v1 requests for 30 consecutive days**. This plan does not
delete any legacy planner and does not schedule that retirement.
