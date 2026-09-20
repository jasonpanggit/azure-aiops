---
slug: resource-health-card-failures
status: resolved
trigger: "it says request failed for each card"
created: "2026-09-20T10:12:00-07:00"
updated: "2026-09-20T10:45:52.494-07:00"
goal: find_and_fix
---

# Debug Session: Resource Health Card Failures

## Symptoms

- Expected: `/resource-health` renders inventory-backed resource cards first, then each card independently loads its health metrics.
- Actual: Every visible resource card displays `Request failed`.
- Error message: The card-local UI shows `Request failed`; the underlying HTTP status/body is not yet known.
- Timeline: Began after merged PR #234 introduced per-resource asynchronous health hydration and the unified deployment session deployed the change to dev.
- Reproduction: Open `https://aiops-dev-web.greenpond-732382e3.australiaeast.azurecontainerapps.io/resource-health` and wait for card hydration.

## Current Focus

status: "Human verification accepted; session archived and complete."
hypothesis: "Confirmed: the card failures were caused by a partial/staggered deployment plus ongoing Container Apps revision and traffic transitions, not an application-code defect."
test: "Reconcile the final read-only terminal snapshot with the prior authenticated inventory/card fan-out and readiness evidence."
expecting: "latestRevision == latestReadyRevision, one Healthy/Provisioned revision at 100% traffic, a ready/running zero-restart replica, repeated /ready=200, and successful authenticated hydration for every supported card."
next_action: "None — terminal session. No source-code or Azure mutation was required."
bug_class: "heisenbug-mandelbug — environmental timing failure, deterministic inside the rollout window but transient once provider initialization completed."
sbfl: "Skipped and not applicable: all focused tests pass, no local failing test exists, and the confirmed trigger is deployment timing rather than a deterministic code spectrum."
reasoning_checkpoint:
  hypothesis: "Every card displayed `Request failed` because UAT ran during a partial/staggered Unified deployment while ongoing revision and traffic transitions placed shared API traffic on revisions that were Activating/unready; the application route and card hydration code were valid."
  confirming_evidence:
    - "At the 17:13:22Z report, API revision 0000325 had 100% traffic and /ready returned 503 from 17:13:07Z through 17:15:08Z."
    - "The exact detail route later returned the expected structured 401, proving it exists; source tracing also showed matching frontend and backend method/path/query contracts."
    - "Azure Activity Log recorded repeated app updates and revision deactivate/activate operations throughout the failure window."
    - "After synchronized deployment stabilization, latestRevision and latestReadyRevision both identify stage0-7fb08f7e-digest, which is Healthy/Provisioned at 100% traffic with one ready/running zero-restart replica."
    - "Authenticated inventory returned 171 resources, all 9/9 supported cards hydrated successfully, and the final 23/23 reported readiness probes returned HTTP 200."
  falsification_test: "If the same uniform card failures persist after one revision is Healthy/latestReady at 100% traffic with stable /ready=200, deployment instability is insufficient and the authenticated per-resource path must be investigated further."
  fix_rationale: "Completing the synchronized deployment and allowing readiness/traffic promotion to reach a terminal state removes the shared ingress failure that affected every card; application-code changes would not address requests routed during an unready revision transition."
  blind_spots: "The deployment session's internal command sequence is outside this checkout, but terminal control-plane, replica, public readiness, authenticated inventory, and all-supported-card evidence now cover the externally observable failure path."
  candidate_causes:
    - "config/environment: a partial/staggered deployment and continuing revision operations temporarily assigned traffic to an Activating/unready API revision."
    - "code: frontend/backend route or query contract mismatch; refuted by source trace and live route-level 401."
    - "data/provider: resource-specific Azure Monitor failure; contradicted by uniform ingress failures before requests reached resource handling."
  and_gate: "yes — the visible symptom requires the new web's per-card fan-out plus an unstable API traffic target during deployment; either condition alone does not produce uniform card failures."
verification_cycles:
  - "Cycle 1: reproduced the report inside the rollout window; readiness 503/timeouts coincided with 100% traffic on an Activating revision."
  - "Cycle 2: proved the route and application contracts, hydrated 9/9 supported cards from a 171-resource inventory, and observed further revision traffic churn that prevented closure."
  - "Cycle 3: accepted final human-supplied read-only evidence of synchronized terminal deployment state and five additional consecutive /ready=200 responses."

## Constraints

- This is a maintenance fix for validated quick task `260920-cvi`; do not reopen or execute blocked Phase 03.7.
- Preserve all unrelated user-owned changes in the primary checkout.
- Debug the clean merged PR #234 behavior against current `main`.
- Do not use any `azure-mcp-*` tool; use Azure CLI through Bash if live Azure evidence is required.
- Preserve scope authorization, cache isolation, bounded concurrency, and independent card state semantics.
- Add a regression test before applying the fix.
- Coordinate deployment evidence and any redeployment through the Unified deployment session.

## Evidence

- timestamp: "2026-09-20T10:30:25-07:00"
  checked: "Continuation scope, primary checkout, and Azure CLI identity"
  found: "STATE.md confines this work to maintenance of validated quick task 260920-cvi and forbids reopening Phase 03.7. The primary checkout is heavily dirty on feat/kb-finding-title, including unrelated source and planning changes; the debug file is untracked. Azure CLI is authenticated to subscription a87a8e64-a52a-4aa8-a760-5e8919d23cd1. No Azure mutation or checkout cleanup was performed."
  implication: "Continue with read-only Azure CLI and endpoint probes only, modifying only this persistent debug file. Do not redeploy, switch branches, reset, or touch unrelated files."

- timestamp: "2026-09-20T10:44:00-07:00"
  checked: "Independent read-only Azure CLI reconciliation of the deployment-owner terminal snapshot"
  found: "The reported terminal revisions have already been superseded. Web latest/latestReady is now 0000242, not 0000241. API is Single revision mode, but latestRevision is stage0-7fb08f7e-digest while latestReady and the explicit 100%-traffic target are stage0-7fb08f7e."
  implication: "The stale stage0 state did progress to ready and traffic-bearing, but a newer API revision operation is now non-terminal because latestRevision != latestReadyRevision. The prior 0000325/0000241 snapshot cannot close the session against current state."

- timestamp: "2026-09-20T10:45:00-07:00"
  checked: "Current API stage0 revision and replica health"
  found: "stage0-7fb08f7e is now Healthy/RunningAtMaxScale at 100% traffic with one ready=true, restartCount=0 replica. The newer stage0-7fb08f7e-digest revision, created at 17:40:00Z from the same API image digest, is Active/Activating with health None, 0% traffic, and one running but ready=false replica."
  implication: "This reconciles the prior stale observation: the original stage0 revision recovered, but it was immediately followed by another non-terminal revision operation. Current latestRevision still differs from latestReadyRevision, so the deployment-stability gate fails and archiving is prohibited."

- timestamp: "2026-09-20T10:32:00-07:00"
  checked: "Read-only Azure CLI Container App snapshot"
  found: "aiops-dev-api provisioningState is Succeeded and runningStatus is Running. latestRevision and latestReadyRevision both equal aiops-dev-api--0000325, and ingress assigns revision 0000325 100% traffic."
  implication: "The deployment is consistent at this instant, matching the continuation snapshot, but a single control-plane observation is insufficient to prove stability or authenticated card hydration."

- timestamp: "2026-09-20T10:34:00-07:00"
  checked: "Read-only Azure CLI revision, replica, and recent activity state"
  found: "Both active revisions are Healthy/RunningAtMaxScale with one replica; 0000325 has 100% traffic and 0000323 has 0%. Replica 0000325-c69b8b88c-x65j4 is ready/running with restartCount 0 and has remained the same replica since 17:22:49Z. The last observed Container App update event was accepted at 17:25:46Z, approximately five minutes before this continuation."
  implication: "The point-in-time state is healthy but follows recent deployment activity closely. A bounded repeated readiness sample plus a post-sample state comparison is needed before calling it stable."

- timestamp: "2026-09-20T10:33:00-07:00"
  checked: "Repeated public readiness through Azure CLI"
  found: "All 12/12 Azure CLI GET /ready probes succeeded between 17:31:05Z and 17:32:27Z. Eleven invocation intervals were approximately six seconds including the configured five-second pause; the interval after sample 10 was approximately 23 seconds, indicating one successful invocation took roughly 18 seconds."
  implication: "Availability is materially improved and no readiness failure occurred, but the anomalous latency means authenticated card-path evidence and a post-probe revision check are still required before claiming stable recovery."

- timestamp: "2026-09-20T10:35:00-07:00"
  checked: "First continuation authenticated probe harness"
  found: "Token acquisition succeeded, but the inventory az-rest invocation exited in 0.87 seconds because the harness incorrectly encoded the query delimiter as `%26` in `offset=0%26limit=500`."
  implication: "This did not exercise the valid inventory contract and is not product evidence. Correct only the probe URL and rerun."

- timestamp: "2026-09-20T10:36:00-07:00"
  checked: "Corrected authenticated Azure CLI inventory-to-card probe"
  found: "The exact inventory request returned a valid envelope in 1.66 seconds with 171 resources, including nine types rendered by the resource-health page. The first real VM card's exact detail request returned a one-row 200 envelope in 10.80 seconds; its canonical identity matched, status was healthy, and the row had no application error."
  implication: "Authenticated per-card hydration is proven for one real card. Because the original symptom affected every visible card, run the same bounded fan-out for all nine supported inventory resources before closure."

- timestamp: "2026-09-20T10:38:00-07:00"
  checked: "Full authenticated resource-health card fan-out through Azure CLI"
  found: "A fresh authenticated inventory call completed in 1.51 seconds and returned nine supported resources. With concurrency capped at the UI's six-request limit, all 9/9 exact detail requests returned valid one-row envelopes with matching identities and no application error in 1.17-9.10 seconds. Eight rows were healthy and one was truthfully unknown; the unknown row was still a successful hydration, not a request failure."
  implication: "The reported uniform `Request failed` symptom does not reproduce on any currently rendered card under the authenticated API contract. A final post-test platform snapshot is needed to prove this result was obtained on a stable deployment."

- timestamp: "2026-09-20T10:40:00-07:00"
  checked: "Timed post-hydration readiness and final Azure CLI platform comparison"
  found: "All 6/6 final /ready calls succeeded in 0.78-0.88 seconds. However, control-plane updates occurred at 17:29:37Z and 17:30:51Z during this continuation. The app's latestRevision changed from 0000325 to aiops-dev-api--stage0-7fb08f7e; latestReady remains 0000325. New stage0 is Activating with health None and 0% traffic, while 0000325 remains Healthy/RunningAtMaxScale at 100% with the same ready replica and restartCount 0."
  implication: "Authenticated runtime traffic is healthy, but the deployment itself is not stable and the required latestRevision == latestReadyRevision condition is false. DEBUG COMPLETE is not permitted."

- timestamp: "2026-09-20T10:42:00-07:00"
  checked: "Final read-only Azure CLI stage0 and routing snapshot"
  found: "aiops-dev-api--stage0-7fb08f7e was created at 17:33:32Z from the same d5cf504d image digest. Its replica started at 17:34:23Z and is running with restartCount 0 but ready=false; the revision remains Active/Activating with health None and 0% traffic. The app still reports latestRevision=stage0-7fb08f7e, latestReadyRevision=0000325, and 100% traffic on healthy 0000325."
  implication: "The safe traffic target is healthy, but the release workflow is still changing/awaiting readiness. This independently reproduces the deployment-state precondition behind the original incident and blocks terminal verification."

- timestamp: "2026-09-20T10:12:00-07:00"
  observation: "User reports the same `Request failed` state on every resource card."
  implication: "Prioritize shared frontend/API routing, query encoding, deployment revision, and authorization-contract causes over per-resource metric-provider failures."

- timestamp: "2026-09-20T10:13:00-07:00"
  checked: "GitHub PR #234"
  found: "PR is merged to main; CI checks recorded immediate failures, while local targeted backend/frontend/type/lint/full frontend validation passed before merge."
  implication: "The live issue is on merged/deployed code; capture the actual runtime request and revision evidence rather than assuming an unmerged backend."

- timestamp: "2026-09-20T10:16:00-07:00"
  checked: ".planning/STATE.md scope"
  found: "Project state says Phase 03.1 release work is complete with independent deferred evidence gates and explicitly records no active Phase 4; the debug session constrains this maintenance investigation to validated quick task 260920-cvi and forbids reopening blocked Phase 03.7."
  implication: "Investigate and fix only the merged asynchronous resource-health card behavior in the clean authoritative worktree; do not alter phase planning or execute Phase 03.7."

- timestamp: "2026-09-20T10:19:00-07:00"
  checked: "Authoritative implementation worktree and skill configuration"
  found: "The clean worktree has no local changes, is on branch jasonpanggit-async-resource-health-pr at d4cb5a5384c8d973431f180f80de67fff7006a3f, and the gsd-debugger agent-skills query returned no configured skills. Project skill indexes and all three quick-task artifacts were located."
  implication: "The clean worktree can be used for non-destructive reproduction and a targeted regression test/fix; relevant project skill and accepted quick-task contracts must be read before modifying it."

- timestamp: "2026-09-20T10:22:00-07:00"
  checked: "Validated quick-task 260920-cvi plan, summary, and verification"
  found: "The accepted design renders inventory first, then calls GET /api/v1/resource-health/resource once per card with resource_id, scope, optional force_refresh, and AbortSignal. Local backend tests passed 37/37 with plugin autoload disabled and frontend tests passed 5/5, but no browser-level live API boundary check was required."
  implication: "The observed uniform live failure can coexist with passing unit/integration mocks; prioritize the deployed web-to-API request boundary, route availability, auth, and runtime configuration."

- timestamp: "2026-09-20T10:25:00-07:00"
  checked: "Phase 0 semantic/keyword knowledge-base recall"
  found: "MemPalace is not enabled in .planning/config.json, so the durable knowledge base was used. No entry has the required two-token overlap with `Request failed` plus resource-health card symptoms; the nearest route-related topology entries concern slash-prefixed wildcard IDs and latency, not this query-parameter endpoint."
  implication: "There is no known-pattern hypothesis strong enough to test first; proceed from current code and deployed evidence."

- timestamp: "2026-09-20T10:29:00-07:00"
  checked: "PR #234 metadata and route registration search"
  found: "PR #234 merged head d4cb5a538 into main as merge commit 7fb08f7e6 on 2026-09-20T17:00:39Z. The clean worktree is exactly the PR head. FastAPI imports and includes resource_health_routes, whose router prefix is /api/v1/resource-health and which defines the new detail handler."
  implication: "Source-level route omission from app registration is not supported. The next discriminator is the exact frontend path/base URL versus handler path and the deployed revision/image."

- timestamp: "2026-09-20T10:34:00-07:00"
  checked: "Frontend page, shared API client, backend detail route, and PR-head versus merge tree"
  found: "The page passes the canonical inventory resource_id and current scope to resourceHealthApi.resource; apiRequest prefixes /api/v1 and propagates AbortSignal. The backend registers GET /api/v1/resource-health/resource and authorizes via inventory_read_port().get_resource before provider/cache access. The PR head tree differs from merge commit 7fb08f7e6 only in unrelated main-side files, not resource-health implementation."
  implication: "No method/path/order mismatch has been observed in the inspected source. The exact live status/body and deployment revision are required; the generic UI text may be masking a non-JSON gateway/route error."

- timestamp: "2026-09-20T10:38:00-07:00"
  checked: "Exact error and authorization path"
  found: "The UI displays the thrown Error.message. Exact text `Request failed` is emitted only by apiRequest when fetch received a non-2xx response with no parseable `{error}` body and an empty statusText. The real InventoryReadPort performs case-insensitive lookup over already scoped snake_case resource rows; focused endpoint tests cover 200, non-disclosing 404, cache, and provider isolation."
  implication: "A normal application ApiError would display its specific JSON message, so the generic text points toward a non-contract HTTP response such as a deployment/proxy route miss rather than Azure Monitor metric failure (which the service converts into a 200 unknown resource row)."

- timestamp: "2026-09-20T10:42:00-07:00"
  checked: "Live web runtime config and Container App summary"
  found: "The deployed web returns API base https://aiops-dev-api.greenpond-732382e3.australiaeast.azurecontainerapps.io. Web latest and ready revision are both 0000241, but API latest revision is 0000325 while latest ready remains 0000323."
  implication: "There is direct evidence of an API rollout that did not become ready while the web rollout did. Deployment skew is now the leading falsifiable hypothesis; route probes and revision image/traffic metadata will determine whether 0000323 lacks the new detail route."

- timestamp: "2026-09-20T10:47:00-07:00"
  checked: "Live anonymous detail/aggregate probes and revision traffic"
  found: "Both GET /api/v1/resource-health/resource and the aggregate route eventually returned the API's structured 401 JSON, proving the detail route exists in the live target. During the probes both requests stalled for roughly 60-90 seconds. Azure reported API revision 0000325 (created 17:12:35Z, digest d5cf504d...) as Activating with health None and 100% traffic, while older healthy 0000323 had 0%; web revision 0000241 had been healthy at 100% since 17:06:41Z."
  implication: "The exact route is deployed, refuting route omission. The report at 17:13Z coincides with an API revision receiving all traffic before readiness; slow/gateway responses can produce the generic card error while inventory identities already rendered from an earlier API response."

- timestamp: "2026-09-20T10:52:00-07:00"
  checked: "API revision 0000325 status and console timeline"
  found: "The process started at 17:13:01Z, but /ready returned 503 every ~10 seconds from 17:13:07Z through 17:15:08Z while provider initialization ran. It first returned 200 at 17:15:18Z and the revision then became Healthy with one replica, RunningAtMaxScale, and 100% traffic. The user's 17:13:22Z report falls inside the proven readiness-failure interval."
  implication: "The timing, status, and recovery directly confirm deployment/readiness skew rather than a resource-specific provider or request-contract defect. No code change has been applied; the currently deployed revision recovered naturally after initialization."

- timestamp: "2026-09-20T10:56:00-07:00"
  checked: "Post-readiness repeated public probes"
  found: "All five detail-route probes returned structured 401 in about 0.50s, and four of five /ready probes returned 200 in about 0.50s; the fifth /ready probe timed out after 10s with zero bytes. Azure now reports 0000325 as both latest and latestReady, Running, at 100% traffic."
  implication: "The new detail route is consistently reachable after readiness, but one transport timeout prevents claiming complete stability yet. More bounded sampling and platform event inspection are required."

- timestamp: "2026-09-20T11:02:00-07:00"
  checked: "Bounded post-recovery stability and deployment acceptance logic"
  found: "A further 12/12 /health probes returned 200, 12/12 /ready probes returned 200, and 12/12 detail probes returned structured 401, all under 0.8s. Container Apps system events independently record 14 readiness 503s followed by timeout failures during rollout. infra/scripts/deploy.sh waits only for the configured template image/tag and does not require latestReadyRevision, revision health, or stable /ready before reporting all apps serving the release."
  implication: "The live API boundary is currently stable, but the deployment gate can expose or approve a revision before operational readiness. Final authenticated verification must be coordinated with the user/Unified deployment session rather than triggering another deployment here."

- timestamp: "2026-09-20T11:06:00-07:00"
  checked: "Focused source regression suites"
  found: "The authoritative clean worktree's backend resource-health suites pass 37/37 with third-party pytest plugin autoload disabled. The first frontend command was invoked from the primary repository root and failed before tests with npm ENOENT because package.json is under web; this is a harness invocation error, not a product failure."
  implication: "Backend contract remains green. Rerun the exact frontend suite from the clean worktree's web directory before the human checkpoint."

- timestamp: "2026-09-20T11:09:00-07:00"
  checked: "Focused frontend regression suite"
  found: "The authoritative clean worktree's resource-health page suite passes 6/6. The deployed API audience is api://306c1437-0e7d-43bd-940b-79b878166331."
  implication: "Both focused source suites remain green. A read-only token attempt can determine whether this environment can self-verify the exact authenticated route; no credentials will be printed or persisted."

- timestamp: "2026-09-20T11:11:00-07:00"
  checked: "First authenticated probe harness invocation"
  found: "The command exited before requesting a token or HTTP resource because `/bin/bash` could not find a `python` executable."
  implication: "This is an investigation-harness issue only; retry unchanged logic with the available `python3` interpreter."

- timestamp: "2026-09-20T11:14:00-07:00"
  checked: "Authenticated probe using python3 and an in-memory az CLI token"
  found: "The probe obtained a token but timed out reading the initial /api/v1/inventory/resources?offset=0&limit=1 response after 30 seconds, before selecting a resource or calling the detail route."
  implication: "Exact authenticated end-to-end recovery is not yet proven. The timeout may reflect live inventory/provider latency or ingress behavior and must be correlated with server logs before the human checkpoint."

- timestamp: "2026-09-20T11:20:00-07:00"
  checked: "Bounded 120-second authenticated inventory request with concurrent readiness sampling"
  found: "GET /api/v1/inventory/resources?offset=0&limit=1 eventually returned 200 after 97.88 seconds. While it ran, all eight public /ready probes timed out after 5 seconds with zero bytes, and the console-log command could not find a replica."
  implication: "The API has an ongoing blocking/availability problem after rollout, so deployment readiness alone is not the complete root cause. The real InventoryReadPort.get_resource implementation calls list_resources(limit=10000), which calls InventoryService.resources for every per-card request; this untested production path is now the leading code/environment AND-gate."

- timestamp: "2026-09-20T11:27:00-07:00"
  checked: "Container Apps events immediately after the 98-second request"
  found: "Revision 0000325 had returned to Activating/health None and its replica identity changed from 5885b5d8f-9jl8b to c69b8b88c-x65j4. System events show the replacement scheduled at 17:22:49Z, container startup at 17:23:10Z, and repeated readiness failures thereafter; older 0000323 was also being reactivated and failing readiness during 17:21-17:22."
  implication: "The long authenticated sample was confounded by an active replica failover/restart and cannot yet prove InventoryReadPort latency. Re-test only after a stable replica is ready."

- timestamp: "2026-09-20T11:32:00-07:00"
  checked: "Replacement replica stability"
  found: "More than two minutes after replacement startup, revision 0000325 still reported Activating/health None at 100% traffic and three external /ready probes each timed out after 10 seconds."
  implication: "This is not a closed short rollout window. The shared API currently has no stable ready target; all card requests can fail independently of their resource IDs. Identify the provider/readiness cause before any application-path fix."

- timestamp: "2026-09-20T11:38:00-07:00"
  checked: "Provider requirement map and 45-minute console history"
  found: "Only semantic and semantic_graph are readiness-required; inventory and inventory_read_port are explicitly optional. The queried logs contain no provider_refresh_failed entry. Revision 0000323 logged 205 readiness 200s and 3 503s, while 0000325 logged 10 readiness 200s and 14 503s in the sampled window; optional fabric_iq/exposure_read_port empty-loader warnings do not affect readiness."
  implication: "The 0000325 instability is not explained by inventory-read-port authorization or the logged optional-provider warnings. Control-plane deployment/traffic changes are the next discriminator."

- timestamp: "2026-09-20T11:43:00-07:00"
  checked: "Azure Activity Log for aiops-dev-api, 17:10-17:26Z"
  found: "The control plane recorded repeated Create or Update Container App operations at 17:10:58, 17:12:28, 17:13:04, 17:17:16, 17:18:11, 17:18:26, 17:22:55, 17:24:46, 17:25:28, and 17:25:46Z, plus revision deactivate/activate operations at 17:11:13, 17:18:41, 17:19:04, 17:22:47, and 17:25:42Z. At the last check revision 0000325 was Healthy but had 0% traffic, while the public /ready endpoint still timed out."
  implication: "The replica and readiness changes were externally driven by an ongoing deployment/traffic workflow, not caused by the single diagnostic inventory request. The original UAT was performed before that workflow reached a stable terminal state."

- timestamp: "2026-09-20T11:47:00-07:00"
  checked: "Final pre-checkpoint API traffic snapshot"
  found: "Revision 0000323 (older unified-release image) is Active/Activating with health None and 100% traffic; revision 0000325 (new digest) is Active/Healthy/RunningAtMaxScale with 0% traffic. Container App latestRevision and latestReady both identify 0000325, but ingress explicitly targets 0000323."
  implication: "The live service remains in a deployment-owned inconsistent traffic state. The safe next action is not an independent debugger redeploy; the Unified deployment session must complete stabilization and provide readiness evidence."

- timestamp: "2026-09-20T10:45:52.494-07:00"
  checked: "Final human-verification response and read-only terminal deployment evidence"
  found: "aiops-dev-api is in Single revision mode with latestRevision == latestReadyRevision == aiops-dev-api--stage0-7fb08f7e-digest and 100% traffic on that revision. The revision is active, Healthy, and Provisioned; its sole replica is ready/running with restartCount 0. Five consecutive public /ready probes returned HTTP 200 in 0.50-0.55 seconds. Combined with the previous continuation, authenticated inventory returned 171 resources, all 9/9 supported cards hydrated successfully, and 18/18 earlier readiness probes passed."
  implication: "The required terminal deployment-stability oracle is now satisfied. The original uniform card failure no longer reproduces after synchronized rollout/readiness stabilization, while application contracts remain green; this confirms an operational deployment-transition root cause rather than an application-code defect."

## Eliminated

- hypothesis: "The deployed API lacks GET /api/v1/resource-health/resource because only the web image was updated."
  evidence: "A direct anonymous probe to the live detail path returned the application's structured 401 unauthenticated envelope, which can only occur after FastAPI route/dependency resolution."
  timestamp: "2026-09-20T10:47:00-07:00"

## Resolution

root_cause:
  "A partial/staggered Unified deployment plus ongoing Container Apps revision and traffic transitions exposed the new web card fan-out while the shared API target was still Activating/unready. Readiness returned 503 or timed out while traffic moved among revisions, so every per-card request failed at the shared ingress and surfaced the same non-envelope `Request failed`. This was an operational rollout-state failure, not an application-code defect: the route, request contract, focused tests, authenticated inventory, and all supported card hydrations pass."
fix:
  "Completed synchronized deployment/readiness stabilization: the deployment owner finished the revision transition, latestRevision and latestReadyRevision converged on aiops-dev-api--stage0-7fb08f7e-digest, and 100% traffic now targets that Healthy/Provisioned revision with a ready replica. No application source-code change or Azure mutation was performed by this debug continuation."
verification:
  oracle_type: "specified — the deployment contract requires the traffic-bearing revision to be Healthy/latestReady and /ready to return 200 before authenticated UAT."
  live_deployment_stability:
    result: "pass"
    details: "Single revision mode reports latestRevision == latestReadyRevision == aiops-dev-api--stage0-7fb08f7e-digest with 100% traffic. The revision is active, Healthy, and Provisioned; its sole replica is ready/running with restartCount 0. Five final consecutive /ready probes returned HTTP 200 in 0.50-0.55 seconds, following 18/18 prior successful readiness probes."
  authenticated_card_hydration:
    result: "pass"
    details: "Azure CLI obtained an in-memory token for the deployed API audience. Inventory returned 171 resources in 1.51 seconds; all nine VM/Container App cards hydrated through the exact detail endpoint at concurrency six in 1.17-9.10 seconds with matching one-row envelopes and no application errors."
  target_test:
    result: "pass"
    details: "37/37 focused backend tests and 6/6 focused frontend tests pass in the authoritative clean worktree."
  mutation_check:
    result: "skipped"
    reason_if_skipped: "No source-code fix was applied."
  no_op_deletion:
    result: "pass"
    deletion_justified_by_rca: false
    details: "No product code was changed or behavior deleted."
  adjacent_tests:
    result: "pass"
    suites_run:
      - "tests/test_resource_health_service.py"
      - "tests/test_api_resource_health.py"
      - "web/src/app/resource-health/page.test.tsx"
  revert_and_reconfirm:
    result: "skipped"
    reason_if_skipped: "The failing state is an externally controlled live deployment transition; deliberately reverting or shifting Azure traffic is prohibited in this session."
  guardrail_verdict: "accepted — all applicable read-only deployment, readiness, authenticated card-path, and focused regression signals pass; mutation and revert checks are inapplicable because no code fix was made and Azure mutation was prohibited."
files_changed:
  - ".planning/debug/resolved/resource-health-card-failures.md"

## Prevention

- **Environment/config branch:** The web and API were not observed as one terminal release before UAT; repeated Container App update/activate/deactivate operations continued after point-in-time healthy observations, and traffic temporarily targeted unready revisions.
- **Code/data branch:** The new fan-out made a shared API outage visible on every card, but source tracing, focused tests, the live route-level 401, and successful authenticated hydration ruled out a route, query, authorization, or resource-provider defect.
- **AND-gate:** The visible all-card symptom required both the per-card fan-out and the unstable shared API target. The fan-out behaved correctly once the target stabilized.
- **Why not caught:** The deployment acceptance/verify step did not require a synchronized terminal snapshot (`latestRevision == latestReadyRevision`, Healthy/Provisioned, 100% traffic, ready replica) plus repeated readiness success before live UAT.
- **Recurrence guard:** Use the explicit operational acceptance oracle recorded in this resolved session before resource-health UAT: one terminal Healthy/latestReady revision at 100% traffic, a ready zero-restart replica, repeated `/ready=200`, and authenticated supported-card hydration. No source artifact was added because this incident required operational stabilization rather than an application-code change.
