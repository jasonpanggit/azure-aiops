# Azure Deployment Plan: Gateway identity and Azure MCP mediation

> **Status:** In Preparation

The original gateway-assertion work and its evidence remain below. The user
requested adding Azure MCP mediation to this plan on 2026-11-15; the expanded
scope is not yet ready for validation or deployment. The existing
`.azure/validate-status.json` checkpoint belongs to the earlier scope and must
not be treated as validation of the expanded plan.

## 1. Project overview

Remove legacy gateway assertion authentication from the API, Operations relay,
Azure MCP bridge, APIM policies, and Terraform; reconcile the managed
configuration and verify the existing managed-identity gateway end to end.
This modifies an existing development deployment.
The expanded scope also introduces request-bound Azure MCP retrieval, an
API-only identity or equivalent isolation, and a coordinated gateway and
Foundry cutover. Section 8 records its pending work and acceptance gates.

## 2. Requirements

| Attribute | Value |
|-----------|-------|
| Classification | Development |
| Scope | Existing gateway apps, APIM policies, Terraform state, and Azure MCP mediation |
| Subscription | `890c9bfc-d09c-4143-9ce5-465e75e3eecc` |
| Region | `australiaeast` |
| Existing deployment plan | Preserved as `.azure/deployment-plan.before-gateway-mi-20261114.md` |

## 3. Components and architecture

APIM authenticates the caller and uses its user-assigned managed identity to
reach the Operations relay and Azure MCP bridge. The relay uses its own managed
identity to reach the Operations API. Existing server-owned grants and
user-delegated Fabric authorization remain unchanged. The existing Terraform
configuration and deployment scripts are the reconciliation path.

## 4. Resource inventory and capacity

The original assertion-removal work proposed no new Azure resource. The added
mediation work may require an API-only user-assigned managed identity; review
its final resource and role assignments in the candidate plan. Updating
container images may create new revisions within existing Container Apps. The
API uses the existing `api-d4` workload profile; relay and bridge use
Consumption. The Microsoft.Quota provider is not registered, so quota data
could not be obtained. Verify actual revision capacity before deployment; do
not register providers or add capacity without authorization.

## 5. Execution checklist

- [x] Identify the existing Terraform workspace and gateway resources.
- [x] Remove assertion and transition fallback from API, relay, bridge, policies,
  configuration, tests, and directly related documentation; fail closed when
  workload identity is unavailable. The live gateway revisions now use MI.
- [x] Add independent relay and bridge image digest inputs. Supply and review
  the live digests using `infra/terraform/gateway-mi.auto.tfvars`:
  relay `sha256:5dc52e0a4134e037695a87922da9f9ae5f606fb78119a77c8c03a628a7aed124`,
  bridge `sha256:2b3124ee2f55f4e099f389cf967b87ff56140d924ae0a839cde741fb63a62477`.
- [x] Reconcile the local Terraform state: re-import current API, relay, and
  bridge app state without the removed assertion, then remove the obsolete
  assertion password resource. Use `/dev/null` for Terraform's backup output;
  leave the existing historical backup untouched.
- [x] Run focused authentication and infrastructure checks. The candidate plan
  remains blocked by the API setup and specialist-setting preconditions below.
- [ ] Complete Azure validation. Preserve the existing API settings and do not
  apply while the candidate plan is blocked; the live gateway deployment is
  already verified.
- [x] Verify image digests, ready revisions, managed-identity configuration,
  unauthenticated rejection, and signed-in MCP initialize and tool discovery.

## 6. Boundaries

Do not overwrite user changes or modify unrelated resources. Preserve older
revisions as previously directed. Historical revisions and state backups may
retain old configuration; do not claim their contents have been removed.
Do not access or resubmit the literal assertion or existing protected API
snapshot; establish an authorized, safe method for obtaining a current
snapshot before planning the expanded deployment.
The current state is local and last changed on 2026-11-10. The live API,
Operations relay, and Azure MCP bridge are already serving the managed-identity
candidate images. API is serving `sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`.
Their active revisions are healthy, the API's
`gateway-mi-20261113` revision serves 100% of traffic, and the relay and bridge
serve their latest revisions. Live container environment names no longer
include the assertion. The API remains in multiple-revision mode; preserve its
older active revisions as directed. The existing Terraform state backup is
historical and was not modified or deleted. Terraform import emitted setup
precondition warnings for API bindings/settings, so no Terraform apply was run.

## All validation checks pass

The following checks and observations are for the original assertion-removal
scope; unchecked items remain open and must be reassessed for the expanded plan.

- [x] Terraform initialized and configuration validated.
- [x] Changed Terraform `.tf` files passed `terraform fmt -check`.
- [ ] Generic Terraform preflight: `fmt -check` flags the pre-existing ignored
  `terraform.tfvars`; its bare plan lacks required setup variables.
- [ ] After the user-authorized resume, the Fabric capacity is `Active`
  (provisioning state `Succeeded`, SKU F8), and the previous capacity-state
  errors are resolved. The plan now stops on two API lifecycle preconditions:
  the imported API authentication/endpoint/orchestration settings and
  specialist promotion/version pins do not match the selected setup. Those
  unrelated live settings were not inspected or changed, and no apply ran.
- [x] Terraform state lists the imported API, relay, and bridge resources and
  no longer lists `random_password.apim_gateway_assertion`.
- [x] Current ACR digests match the running API, relay, and bridge images.
- [x] Current revisions are healthy; API `/health` and relay `/health` return
  HTTP 200. Unauthenticated MCP requests to both public backends return HTTP
  401.
- [x] Signed APIM MCP initialize and tools/list succeed: Operations 26 tools,
  Azure MCP 69 tools.

## 7. Validation Proof

The full Terraform preflight and candidate plan are not passing, so this plan
is not marked `Validated`. Resuming the F8 Fabric capacity resolved the
capacity-state errors; the remaining candidate-plan blockers are the API setup
and specialist-setting preconditions described above. Their live values were
not inspected or reconciled. The existing live gateway is already serving the
requested MI-only image revisions; no further gateway cloud update was
necessary for assertion removal.
Terraform state was reconciled by importing the three current app resources
and removing the obsolete password resource with backup output directed to
`/dev/null`. The existing historical state backup was left untouched.

## 8. Added scope: request-bound Azure MCP mediation

### Current state

- The local opt-in API mediator applies the authenticated principal's grant,
  specialist tool grant, effective request scope, argument validation and
  response checks. Supported natural-language Azure requests also route
  through the canonical overview and inventory drawers. This code has not
  been deployed.
- The checkout now contains the opt-in Terraform path for a dedicated
  API-only Azure MCP caller identity, API environment bindings, an exact APIM
  `oid` requirement, and mediated-mode Foundry definitions with no direct
  Azure MCP tools. Candidate parity also has a direct-gateway-denial check.
  These changes remain unvalidated against Azure and are not deployed.
- Direct Azure MCP gateway calls currently accept workload identities without
  an application grant and do not receive the caller's effective scope. The
  API's existing `apps` identity is shared with the web app and an enrichment
  job; allowlisting it alone cannot establish an API-only boundary.
- The additive version-4 candidate changes only `require_approval` for the
  allowlisted, read-only `group_list` tool; version 2 remains serving. The
  formerly blocked `group_list` call now completes without an approval
  handoff. Exact-candidate parity found 26 Operations and 17 Azure catalog
  tools with no catalog, connection, or policy mismatches, but remains
  `blocked` on `specialist_caller_identity_unverified`. The earlier 69-tool
  count above is historical, not the current allowlisted catalog count.
- Focused local mediation, identity-boundary, APIM, orchestration,
  source-manifest, Copilot, and Foundry tests pass. This does not substitute
  for live caller-bound authorization evidence or candidate validation.
- Tool-free Foundry narration alone does not close direct gateway access and
  suppresses hosted retrieval. Ordinary knowledge-search and specialist
  narration parity have not been established. App Service and Function App
  successful lookups have not been qualified against existing resources.
- An isolated API candidate preserves the serving page/tool grants and adds
  authenticated Azure mediation, including inventory-page requests. The
  retained source matches all 396 Python and JSON files checked in the exact
  serving image (ACR task `cr78`). A non-serving exploratory image
  `sha256:876534985d20f4a087728dfcd17e58efe85c01e80ce462200d624eb008d23d6b`
  was built from that digest (task `cr79`); all 397 candidate source hashes
  and 249 focused tests passed against the image (task `cr7a`). It is not a
  release candidate and has not been deployed. Subsequent isolated source
  changes add deterministic-mode natural-language routing; this image does
  not contain those changes and must not be used as their validation.
- The candidate's merged specialist manifest differs from the checkout
  manifest that Terraform and parity validation currently read. Reconcile
  that contract before using a Terraform plan or publishing agent definitions;
  otherwise the plan would not describe the image's actual grants.
- The staged Foundry Operations connection uses one project managed identity
  for all specialists. If that caller is not explicitly bound to a specialist,
  the candidate API exposes its 26-tool legacy catalog, which excludes
  `governance_summary`, `identity_summary`, and `finops_summary` despite
  their specialist grants. Separate agent identities could distinguish
  specialists, but do not alone establish the requesting user's effective
  scope. Verify actual live identities and scoped execution before enabling
  hosted Operations retrieval; do not broaden the legacy catalog as a fix.
- In isolated candidate staging, overview admission and routing retain the
  resource page's grants, and rejection receipts use create-only fencing. A
  candidate-only Terraform projection adds the five missing Operations tools;
  the staged Terraform configuration passes `terraform validate` with the
  existing providers. The original eight offline parity checks pass, but an
  added candidate check fails on the shared-identity catalog mismatch above.
  This is not a live plan or proof of live catalog parity.
  Focused candidate tests passed (321); a broader run passed 329 with one
  known baseline Data Agent warning test deselected.
- The temporary mediated Foundry guard prevents direct tool use but also
  suppresses hosted Operations and knowledge retrieval. It is not a
  behavior-equivalent release. Confirm the overview resource-page grant
  mapping against the intended UX, and verify admission and rejection-receipt
  compatibility across older active revisions before rollout or rollback.
  Tests against the image-verified serving source show that mixed-version
  admissions are fenced, including concurrent delegated and unbound requests,
  but old revisions cannot read the new rejection status. Subsequent
  shared-store checks are summarized below; deployed-identity behavior,
  ingress routing, and rollback are not yet established.
- Two non-serving Foundry probes demonstrate that client-executed functions
  and hosted knowledge search can coexist without hosted MCP: a synthetic
  function round trip and a search with a URL citation completed, and a
  governance probe automatically proposed the real `governance_summary`
  function using the specialist's reviewed schemas. The candidate's local policy accepted
  that real proposal for an allowed page and synthetic scope, and denied it
  for a different page and a widened scope. No governance call was executed.
  A follow-up using a synthetic unavailable result completed with hosted
  search and URL citations. This does not establish live caller-bound
  authorization or application parity. An
  `allowed_tools` request selecting `azure_ai_search` returned HTTP 400;
  its precise cause remains unverified.
- An isolated, not-yet-wired function planner validates exact pinned agent
  definitions, reviewed page grants, complete proposed plans and effective
  scope before tool execution. The earlier live governance probe was
  accepted under the former hosted-search contract; the staged planner now
  rejects hosted search and can validate mixed client-side Operations and
  approved-knowledge function proposals. Focused tests pass. The non-serving
  `aiops-knowledge-fn-probe-51350e0f66bb` version `1` returned a client-side
  knowledge function and completed a continuation with a synthetic result.
  It did not execute real search. An isolated dispatcher now checks the
  pinned, page-specific function definition, complete proposal and caller's
  read grant and requested scope before dispatch. It binds results to the
  provider's call IDs and rejects invalid continuation IDs before execution.
  A staged process-isolated executor repeats caller, scope, specialist and
  page checks in a worker and terminates its supervised local process group
  on completion, failure, cancellation or deadline. A parent-pipe watcher
  also terminates the group on parent disconnect. Local tests include an
  actual tool through the dispatcher and child-process cleanup, including
  parent disconnect and an abrupt controller-process exit. Descendants that
  escape the process group or remote requests already received by providers
  may continue; abrupt supervisor
  death and deployed concurrency, resource use and cancellation remain
  unverified. A non-serving, pinned Foundry function agent proposed
  `governance_summary`; the staged dispatcher ran it through the real
  supervisor and demo worker, returned an `unavailable` synthetic result,
  and successfully continued the Foundry response. This confirms protocol
  mechanics only, not production caller authorization or provider parity.
  The staged round-trip adapter now validates caller scope before any provider
  I/O, checks the exact agent definition before sending the question, enforces
  one deadline across the proposal, dispatch and tool-free continuation,
  and returns the model response as untrusted. Its bounded async transport
  refuses redirects and verifies the Azure project origin. The same
  non-serving probe completed through this transport and adapter. Neither is
  integrated with the API, receipts, production identity, or UI citation handling.
  Staged dispatcher outputs now attach server-minted citation IDs to their
  exact Operations evidence and verified knowledge chunks. An additional
  finding validator rejects unknown or unavailable citations and resource
  IDs not supported by the cited evidence. These checks establish reference
  closure, not factual entailment. A non-serving pinned Foundry agent
  retrieved a synthetic in-memory Search chunk and returned one structured
  finding that passed citation closure after the synthetic question explicitly
  requested the schema; this does not prove the real corpus, production
  prompt or rendered UI. The staged continuation now supplies the
  manifest-derived output contract, and two later synthetic calls returned
  citation-closed findings without embedding the schema in the question. An
  earlier call returned malformed JSON and was rejected; this does not prove
  reliable production narration. The agent-bound Responses endpoint rejected
  a request-level `text` format override, which is not included in the staged
  candidate. The manifest contains page-specific
  subsets for several specialists (for example governance has eight tools on
  its own page and seven on resource); a single exact definition per
  specialist cannot be assumed to match every page.
  A read-only three-way source comparison found 21 Python files changed from
  the image-verified serving source. Eight are new in the isolated candidate,
  three already match checkout, and most remaining checkout files diverge.
  Automatic merge previews report 25 conflict sections across eight files;
  no checkout source was overwritten. These include request admission,
  orchestration, the specialist manifest and OneLake storage and must be
  reconciled against both serving and user changes before a release build.
  A separate preview replaying checkout changes relative to `HEAD` onto the
  serving-based candidate found 49 conflicts across six files; two additional
  files were independently added and have no `HEAD` ancestor. The serving
  source is not the checkout's common ancestor, so neither preview is an
  automatic resolution of the user's work.
  A separate OneLake preview preserves checkout atomic document publication
  and bounded reads alongside the candidate's non-deleting direct receipt
  fence. Its focused receipt, document and atomic-storage tests pass. One
  older test assumes deletion of a partial destination; checkout atomic
  staging intentionally leaves that destination absent instead. Broader
  checkout-dependent tests and full source reconciliation remain open.
  A second preview based on the complete checkout plus the receipt overlay
  passed 140 checkout storage/document cases and 91 staged receipt cases.
  It exposed a malformed delegated-fingerprint rejection bug, now fixed in
  the isolated candidate. Adapted checkout receipt tests pass with a simulated
  post-cutover flag; this does not prove the required deployed-writer drain.
  The staged subprocess now accepts the canonical Inventory route's
  page-derived selector and reuses its grouped OS/software/PaaS handling,
  rejecting missing or conflicting selectors. API integration must derive and
  bind the selector from the page snapshot; subscription scoping alone is
  not equivalent.
  Neither component is connected to the API request path; API-path parity
  remains unproven.
- The pinned live knowledge index has no ACL or scope fields. All six indexed
  chunks matched the three general standards in `infra/knowledge` at
  inspection time, but ingestion permits arbitrary files and retains stale
  chunks, and live assignments include three Search Index Data Contributors
  and inherited Owners. This snapshot is not a durable authorization
  boundary. The three local files match `origin/main`, and the repository is
  public; this supports their public availability, not an operator decision
  that they are the authoritative global policy corpus. A separately
  reviewed, versioned global-only corpus with
  controlled writers is a possible solution if every document is approved
  for every authorized caller.
  Azure AI Search supports index-scoped data roles, but those roles do not
  override broader inherited or service-wide access. Microsoft also notes
  that trusted service administrators can obtain admin keys and that indexers
  can write across indexes. Review those effective paths before treating a
  separate index as an isolated corpus:
  https://learn.microsoft.com/en-us/azure/search/search-security-rbac
- An isolated API-mediated retrieval prototype uses the existing index's
  semantic hybrid configuration, a bounded overall deadline and response
  size, and a digest-pinned approved corpus manifest. It verifies every
  returned chunk's ID, source, title and content hash before releasing any
  result, and drops search-provider metadata. Ingestion and manifest
  generation share the existing chunking algorithm. The staged function
  planner now rejects hosted search as well as hosted MCP. Focused local
  tests cover the prototype, but it is not connected to request execution or
  deployed. The exact hybrid query was exercised read-only against the live
  index using the existing signed-in Azure CLI credential. Three topic
  probes each returned five chunks matching a manifest generated from the
  three local standards files, with the expected source in the top three.
  This is limited retrieval evidence, not global corpus approval, caller
  authorization, citation parity, or deployed-identity proof.
- Staged non-overview canonical investigations now optionally reserve a
  caller- and scope-bound request key and exact thread revision before tool
  dispatch. Local tests cover duplicate and overlapping requests, exact
  history, stale revisions, scope denial and an unconfirmed completion.
  These changes have not been built or deployed; old-revision ingress,
  compatibility and live identity checks remain required.
- The isolated API candidate now has a default-absent mediated function
  binding for single-specialist keyed non-overview turns. An opt-in runtime
  configuration validates setup-selected Foundry endpoint, per-page
  specialist pins and prompt digests; its current resource factory provides
  Operations functions only, not knowledge retrieval. Admission
  precedes resource creation and the real supervised Operations worker, and
  explicit hints, Azure questions, unkeyed clients, multi-specialist turns
  and overview retain their existing paths. Local HTTP tests exercised a
  synthetic Foundry transport, a supervised demo worker, exact receipt
  completion, duplicate keys, foreign scopes, stale and concurrently changed
  threads, ungranted functions, invalid arguments, citation rejection and
  Inventory selector binding. A separate staged web preview renders canonical
  specialist synthesis on non-overview pages; its focused UI tests and
  type-check pass. The checkout-wide web type-check has pre-existing unrelated
  test errors, and the isolated preview also lacks a checkout-level fixture.
  At that stage no production binding was configured and non-overview web
  requests did not supply request keys. The preview copies checkout web
  sources and has not been reconciled with the deployed web image.
- Subsequent isolated preview work adds opt-in keyed non-overview drawer and
  insight requests with page- and scope-bound recovery. Handler-level API
  errors signal rejection only after a create-only fence; an explicit
  authenticated fence-if-unadmitted action also handles failures before the
  handler without cancelling admitted work. An API race test confirmed one
  winner locally. Rejection writes and this action remain gated until
  incompatible writers have drained, admission keys have expired or migrated,
  and compatible readers and rollback are established.
- The staged runtime can optionally use client-side Search with a
  digest-pinned reviewed manifest and a configured all-authorized-callers
  audience per knowledge-enabled page binding. This is configuration, not
  proof of corpus approval; no production corpus or binding has been enabled.
  Per-user knowledge authorization is not implemented. Focused staged API
  tests (110), web tests (113), TypeScript and Ruff pass, but the code remains
  unreconciled and unbuilt. Setup-derived immutable agent definitions,
  deployed caller-bound evidence, corpus authorization, mixed-revision ingress,
  drain and rollback remain prerequisites for the authorized deployment.
- The staged HTTP API completed a citation-closed turn and durable receipt
  using the existing non-serving Foundry probe and synthetic local Search
  data. This demonstrates the integrated local API/protocol path only; it
  does not establish production identity, corpus authorization, gateway
  enforcement or a signed-in user journey.
- A reader-only bridge staged separately from the verified serving source
  recognizes rejection receipts without writing them; it has not been built
  or deployed. A strict old client rejects the new status. A local
  counterexample also shows an older bound-only writer can bypass the legacy
  fence, and an ambiguous remote flush can delete an already-observed fence.
  The isolated candidate and bridge now use a receipt-specific non-deleting
  primitive and a default-off single-fence rejection protocol, with local
  fault and race tests. The latter requires a verified incompatible-writer
  drain and expiration or migration of old admission keys. Against the live
  API's matching OneLake store, a local Azure credential exercised three
  concurrent fence-create races and three synchronized atomic-create and
  conditional-replacement races; each produced one winner and one conflict,
  and synthetic records were removed by ETag. Staged receipt-store checks also
  passed synthetic bound and unbound accept-versus-reject races,
  admission/completion round trips, duplicate admission, and foreign-owner
  and scope denial. Simulated client-side loss of successful OneLake create and
  flush responses retained fences and blocked duplicate creation; incomplete
  reads failed closed. Independent processes using image-verified serving and
  candidate source also admitted exactly one of two racing synthetic requests
  for both bound and unbound identities, and both source versions read the
  winner. Both directions of cross-version admission and completion worked for
  bound and unbound receipts with the exact resulting thread and revision.
  These tests used a local credential and did not establish API identity
  or HTTP authorization, real network failure recovery, long-term durability,
  revision ingress, behavior of other older writers, drain or rollback.
  Receipt expiry does not itself delete existing documents.
- The user reports that the deployed web image's Copilot page recognizes only
  accepted and completed receipts; this has not been independently verified.
  Candidate and bridge readers now return an explicit
  conflict for rejection receipts to old clients, while a version-2 query
  opts updated clients into the structured rejection response. The checkout
  web client requests version 2 and local tests pass. Reconcile its source
  with the deployed web image and validate old, updated and cached clients
  before enabling rejection writes; do not assume cached tabs have updated.
  ACR run `cr45` produced the serving web digest, but its available record
  has no source commit or archived build context, and the image has no
  provenance labels or OCI attestations. A retained build matches 30 of 70
  image static files by path and hash; this does not establish full source
  provenance. A cryptographically linked build context or equivalent
  evidence is still needed before treating that source as the serving base.
- The live parity validator currently always reports caller identity as
  unverified and returns blocked even when its other checks pass. A real,
  candidate-bound API-path validation must be implemented and exercised;
  configuring credentials alone cannot make the existing validator pass.
- The API environment importer now reads only named Terraform outputs and a
  filtered live Container App projection, refuses any returned or excluded
  retired assertion, and cannot overwrite an existing snapshot. The live
  projection showed one API container, 109 retained entries and no excluded
  assertion at inspection time without displaying values. No new snapshot or
  Terraform plan has been created; recheck immediately before a candidate
  plan and use a distinct protected, ignored output file.
- The existing serving baseline also fails two Data Agent warning expectations;
  those failures reproduce without the mediator. They are not evidence of
  candidate parity or permission to ignore live Data Agent behavior.
- Nine native-page narration and mutation-attribution expectations also fail
  against both the candidate and unchanged serving source. They need separate
  qualification before claiming the broader narration contract is preserved.
- The checkout-based scratch merge now preserves Azure question routing when
  the Inventory drawer supplies its default hint. Local tests cover keyed
  admission, exact continuation, a competing rejection, delegated receipt
  ownership and versioned receipt reads. The scratch worker initially failed
  because checkout `build_context` lacked its authenticator argument; the
  preview now supports the worker's explicit authenticator while preserving
  default API authentication. Worker and mediated HTTP tests were rerun with
  subprocesses importing the scratch source. Four checkout Copilot contract
  differences remain, including ownership questions without a subject; the
  scratch merge is not a release source. No candidate image or deployment
  resulted from this reconciliation.

### Preparation and candidate

- [ ] Reconcile the original Terraform preconditions. Establish an authorized,
  safe way to obtain and review a current protected API environment snapshot
  without exposing its contents. Derive tenant, subscription, resource targets
  and bindings from the selected setup and Terraform state; verify live values
  where state can be stale.
- [x] Implement the opt-in API-only identity and APIM caller restriction in
  Terraform, with Foundry candidates switched away from direct Azure MCP
  tools. Preserve the existing Fabric delegated authorization path.
- [ ] Validate that the exact API identity can call APIM and all other
  workloads are denied at both the gateway and bridge; verify the API applies
  grants, specialist tools, effective scope, argument validation and response
  checks on live requests.
- [ ] Finish or establish a behavior-equivalent migration for hosted
  Operations and knowledge retrieval and specialist narration. Prepare
  compatible pinned Foundry definitions before restricting their direct
  connections; do not assume `tool_choice: none` prevents MCP discovery.
  The staged manifest currently yields 41 read-only page/specialist pairs
  with Operations tools and 16 distinct full tool-schema sets per specialist.
  This is a preliminary grouping only: agent instructions, knowledge grants,
  configuration and setup-derived targets must also match before sharing a
  pinned definition. Overview and other existing paths are not covered by
  those counts. A private offline preview now contains 41 Operations-only
  definitions, validated against the staged runtime; it has no published
  versions or corpus grant and does not establish parity. The Terraform
  console role-input failure was resolved for this read-only preview by
  supplying the two Fabric identifiers from the selected setup without
  displaying them. The checkout and staged specialist manifests differ, so
  reconcile and review both before publishing any definitions.
  A checkout-based structural manifest preview preserves its optional
  sources and 21-tool unbound catalog, but the serving candidate uses 26
  unbound tools. Its loader now accepts the five restored tool
  implementations and focused synthetic provider tests pass, but production
  KB wiring and generation-backed behavior remain unverified. Do not select
  either catalog as production-compatible based on local validation alone.
  Full preview parity still fails on incompatible router contracts. Scratch
  adaptations of checkout validation messages and FinOps expectations pass,
  but the original tests remain unchanged. The serving-based FinOps
  implementation avoids summing mixed or missing currencies, and its output
  differs from checkout; review the behavior change before promotion.
- [ ] Review the selected source changes and build an immutable candidate that
  includes the reviewed uncommitted inputs. The checkout currently has 629
  uncommitted paths; select only reviewed API mediation and validation inputs,
  not the whole worktree. Bind the release to its source manifest, image
  digest, configuration, specialist pins and rollback target. The default
  HEAD-only build is insufficient for uncommitted changes.
- [ ] Review a candidate-specific Terraform plan and coordinated deployment
  sequence. Preserve live environment settings and all active revisions;
  verify rollback compatibility and capacity before making changes.

### Validation and cutover gates

- [ ] Establish a candidate-specific validation workflow without overwriting
  the existing validation checkpoint or treating its `RecordProof` step as
  proof for this expanded plan. Resolve the checkpoint lifecycle through the
  supported workflow before setting this plan to `Ready for Validation`.
- [ ] Validate the exact candidate end to end: authorized and unauthorized
  principals, specialist/tool grants, effective and foreign subscriptions,
  unsupported scope dimensions, and denial of direct gateway and bridge
  bypasses. Verify the API-only identity and live Foundry connection behavior.
- [ ] Verify supported signed-in overview, inventory and Operations journeys,
  including retrieval, narration and explicit failure behavior. Qualify
  successful App Service and Function App lookups if those capabilities are
  retained in the promoted catalog.
- [ ] Pass the required Azure validation and exact-candidate parity gates,
  including real caller-bound authorization evidence. A blocked parity result
  is not a pass and must not be bypassed.
- [ ] Deploy the coordinated candidate only after all gates pass, then check
  health, traffic, authorization and user journeys. Retain the proven rollback
  path; do not deactivate old revisions without separate authorization.

### Verification recheck (2026-11-15)

- Focused local mediation and Foundry suites pass:
  `tests/test_apim_iac.py`, `tests/test_terraform_deployment_bindings.py`,
  `tests/test_azure_clients.py`, `tests/test_api_copilot_unified.py`,
  `tests/test_orchestration_parity.py`, `tests/test_azure_mcp.py`, and
  `tests/test_foundry_agent.py`. `terraform validate` and `git diff --check`
  also pass. These checks do not prove live caller-bound authorization.
- An Azure CLI context is available, but `AZURE_SUBSCRIPTION_ID` and
  `FABRIC_SQL_ENDPOINT` are absent from the current shell. The Phase 03.1-27
  validator was run against the retained
  `.planning/phases/03.1-exposure-reliability-and-scale/03.1-19-LIVE-EVIDENCE.json`;
  it remains blocked on missing fresh source/generation bindings, supported
  Container Insights and Defender evidence, exact traversal, the qualified
  100k Fabric SQL benchmark, canary/rollback evidence, and operator acceptance.
  The historical evidence file was not changed.
- No source refresh, publication, benchmark, Terraform mutation, serving pin
  change, or deployment was performed. This plan remains `In Preparation`;
  the old validation checkpoint does not cover the expanded mediation scope.

### Scoped Terraform plan review

- The private targeted plan contains only three non-no-op resource changes:
  create the API-only Azure MCP identity, update the Azure MCP APIM policy,
  and update the API Container App. The API image, ingress routing and
  revision mode are unchanged; the API adds only the three Azure MCP URL,
  audience and client-ID runtime bindings. The planned identity ID list is
  computed because the new identity does not exist yet; the Terraform
  expression retains the existing `apps` identity and optional Data Agent OBO
  identity while adding the new mediation identity.
- The targeted plan was not applied and does not satisfy the candidate-specific
  release-plan gate. It would leave the serving API image in place, which lacks
  later deterministic-mode routing changes. Hosted Operations/knowledge
  retrieval parity and live caller-bound authorization evidence also remain
  open. No Azure resource, Foundry serving pin or traffic was changed.
