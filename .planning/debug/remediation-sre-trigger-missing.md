---
status: diagnosed
trigger: "Check the deployed remediation workflow and determine why it is not triggering the SRE Agent."
created: "2026-09-20T23:47:00-07:00"
updated: "2026-09-21T01:11:00-07:00"
---

# Debug Session: Remediation SRE Trigger Missing

## Symptoms

- Expected: After selecting an executable remediation, reviewing impact, recording the required approval, and choosing Run, the API submits the execution to the configured Azure SRE Agent and persists provider/thread evidence.
- Actual: The deployed `/remediation` workflow does not appear to trigger the SRE Agent.
- Errors: No explicit error text was provided; browser, API, execution, and provider evidence must be captured.
- Timeline: Reported against the live development URL on 2026-09-20 after the validated Network default rollout.
- Reproduction: Open `https://aiops-dev-web.greenpond-732382e3.australiaeast.azurecontainerapps.io/remediation`, select a fix, review impact, approve if eligible, choose Run, and trace the browser request through execution persistence and SRE provider submission.

## Current Focus

reasoning_checkpoint:
  hypothesis: "The new post-PR #262 report is caused by a deployed revision/source/config or latest execution-path change distinct from the previously diagnosed client-side approval snapshot mismatch."
  confirming_evidence:
    - "The user reports a new live execution attempt after PR #262 deployment."
    - "The prior session's deployed evidence predates the requested PR #262 correlation and cannot establish the latest attempt's path."
  falsification_test: "If the latest attempt's immutable deployed revision, API logs, and persisted execution state show the same pre-PR client-side refusal with no execute POST, then the new report is not a distinct post-PR provider failure."
  fix_rationale: "No fix will be applied; investigation must first identify the exact deployed revision and latest attempt boundary."
  blind_spots: "The latest execution ID, exact user timestamp, and post-PR revision are not yet correlated; cloud evidence must be queried read-only."
  candidate_causes:
    - "code: PR #262 changed the remediation submission or SRE adapter path."
    - "config: PR #262 deployed an API/web revision with changed effective SRE routing or auth configuration."
    - "data: the latest attempt was blocked by stale/expired approval or persisted an execution without provider submission."
  and_gate: "Unknown until the latest attempt and deployed revision are correlated; both a workflow gate and a deployment change could contribute."

bug_class: "Bohrbug pending correlation: deterministic deployed workflow or configuration mismatch."
hypothesis: "The new post-PR #262 report is caused by a deployed revision/source/config or latest execution-path change distinct from the previously diagnosed client-side approval snapshot mismatch."
test: "Identify PR #262 merge/deployment commit and exact live revisions, then correlate the latest remediation execution, API logs, and SRE provider evidence by timestamps and IDs."
expecting: "A distinct root cause will be established only if the latest attempt reaches or bypasses the known approval gate and shows a new failure boundary."
next_action: "Stop investigation and report the confirmed pre-submit approval snapshot mismatch; do not implement a fix."

reasoning_checkpoint:
  hypothesis: "A fresh browser resets an approved explicit patch subset to null/all, so its first workflow GET widens the execution snapshot, marks approval stale, and makes canRun false before remediationApi.execute; deployed blocker suppression obscures that refusal."
  confirming_evidence:
    - "Live default workflow GET returns patches [5122874,5123099], hash e409befb, approval.current=false, stale_evidence_snapshot."
    - "The same live GET with patch_id=5122874 returns hash 1e47ba23 matching both newest role approvals and approval.current=true."
    - "Authenticated Playwright browser-origin fetch reproduces the same default-vs-approved-subset differential."
    - "Deployed canRun requires approval.current and runPlan does not call execute when revalidation is stale."
  falsification_test: "If a fresh component render with a stale default response already re-requests the workflow using the latest same-action approved subset, or if the subset response remains stale, this hypothesis is false."
  fix_rationale: "Restore only the latest approved patch IDs when selection is initially null, staleness is snapshot-only, action versions match, and every approved ID remains available; the existing workflow refetch then lets the server re-establish currency without weakening approval gates."
  blind_spots: "A real interactive Entra UI session was unavailable; browser-origin authenticated fetch covered the deployed CORS/request contract. The fix must avoid restoring expired, action-version-stale, unavailable, or empty selections."
  candidate_causes:
    - "code: selectedPatchIds resets to null on plan/page initialization and is not reconstructed from approval.latest.execution_snapshot."
    - "data: a second currently available patch makes null/all differ from the one-patch approved snapshot."
    - "config/environment: SRE routing and thread creation were tested and are correct, so they are not contributing causes."
  and_gate: "Yes: the failure requires both a subset-bound approval and a later fresh UI state with a broader available-patch set; either condition alone avoids snapshot drift."

- bug_class: "Bohrbug: deterministic browser state/API contract mismatch."
- next_action: "After an authorized deployment, reload vm1 remediation and confirm the browser restores patch 5122874, projects approval.current=true, and offers the governed Run confirmation without recording a new approval."

## Evidence

- timestamp: "2026-09-21T00:01:00-07:00"
  checked: "Git working tree and origin/main lineage"
  found: "HEAD aa871d11 is eight commits ahead of its feature remote and the tree contains many unrelated modified/untracked files, including remediation UI and API-adjacent files; refreshed origin/main is 5c20b369."
  implication: "Local working-tree behavior is not valid deployed-source evidence; diagnosis must match deployed revision/image lineage before comparing source."

- timestamp: "2026-09-21T00:01:00-07:00"
  checked: ".planning/debug/knowledge-base.md"
  found: "No prior entry describes a missing SRE remediation trigger; the closest remediation entry concerns action-version drift before approval, not provider submission."
  implication: "Treat stale approval/versioning as one candidate only and gather deployed evidence rather than assuming the prior root cause."

- timestamp: "2026-09-21T00:09:00-07:00"
  checked: ".planning/STATE.md scope"
  found: "Completed remediation/reliability scope includes phases 03.2 through 03.6: stable execution identity, provider_submitted/failure_class classification, durable verification, approval/operate gating, workflow blockers, and deployed remediation E2E."
  implication: "Diagnosing and surgically correcting missing SRE provider triggering is within completed scope; unrelated active Exposure work is out of scope."

- timestamp: "2026-09-21T00:09:00-07:00"
  checked: "Azure Container Apps inventory"
  found: "The exact URL resolves to aiops-dev-web whose latest ready revision is aiops-dev-web--web9425d9d2; the paired aiops-dev-api latest ready revision is aiops-dev-api--default-05065b82-r1. Both report Succeeded."
  implication: "These two immutable revision templates are the deployed evidence baseline; local branch names and stale STATE deployment names cannot establish current source lineage."

- timestamp: "2026-09-21T00:18:00-07:00"
  checked: "Exact deployed revision templates and traffic"
  found: "Web revision web9425d9d2 is Healthy at 100% on image tag unified-release-9425d9d2-20260920T210344Z. API revision default-05065b82-r1 is Healthy at 100% on immutable digest sha256:ee530d25... and was created 2026-09-21T06:38:43Z."
  implication: "The web source lineage likely includes commit 9425d9d2; API lineage must be read from AIOPS_SOURCE_REVISION or image metadata rather than inferred from the revision suffix."

- timestamp: "2026-09-21T00:18:00-07:00"
  checked: "Deployed API SRE environment-key presence"
  found: "The API template includes AIOPS_PATCH_EXECUTION, secret-backed AIOPS_SRE_AGENT_TRIGGER_URL, and non-secret trigger ID/origin/endpoint/subscription/target-prefix/scope/thread-scope keys."
  implication: "The candidate that SRE integration is wholly absent from the deployed template is eliminated; value/readiness and routing behavior remain unproven."

- timestamp: "2026-09-21T00:27:00-07:00"
  checked: "Targeted deployed SRE routing values"
  found: "AIOPS_PATCH_EXECUTION is exactly `sre-agent`; trigger URL is secret-backed; endpoint/origin, trigger/thread scopes, target prefix, subscription, and trigger ID are populated. AIOPS_SOURCE_REVISION is exact commit 05065b82d267a3ddac99a3cc07ade5d1e76a2565."
  implication: "Provider routing is not falling back to Azure Update Manager because of a missing/incorrect selector. Exact deployed source can now be inspected independently of the dirty worktree."

- timestamp: "2026-09-21T00:27:00-07:00"
  checked: "Unauthenticated Chromium against exact deployed /remediation URL"
  found: "The page returns 200 but renders only the Entra `Sign in` gate and makes no XHR/fetch requests; no remediation controls or API evidence are available before authentication."
  implication: "This does not reproduce the user workflow and cannot support a UI conclusion; authenticated read-only inspection is still mandatory."

- timestamp: "2026-09-21T00:27:00-07:00"
  checked: "Recent API replica logs"
  found: "The latest 500 log lines contain no remediation/SRE/provider/trigger entries."
  implication: "Absence of recent matching logs neither proves nor disproves submission; persisted read APIs and older platform logs are needed."

- timestamp: "2026-09-21T00:36:00-07:00"
  checked: "Exact deployed web/API source lineage"
  found: "Web source is commit 9425d9d2097c3cfdbcc2f615affb1dd34553ec22 and API source is commit 05065b82d267a3ddac99a3cc07ade5d1e76a2565. Both commits are present locally and contained by origin/main."
  implication: "Structural conclusions can now use immutable deployed commits rather than the dirty worktree or newer origin/main."

- timestamp: "2026-09-21T00:36:00-07:00"
  checked: "Deployed auth mode and reusable browser state"
  found: "The API is in gateway auth mode with an Entra API audience; no existing Playwright storage state was found in the repository or session artifacts."
  implication: "Use the Azure CLI identity plus the exact gateway header contract for authenticated GET evidence; browser authentication may require constructing an ephemeral MSAL cache after the API state is known."

- timestamp: "2026-09-21T00:44:00-07:00"
  checked: "Authenticated GET /api/v1/remediation/plans using an in-process Azure CLI Entra token"
  found: "The deployed API returns exactly two plans. vm1 (`live-patch-32c8caf536ce9e7f`) is executable with no ineligibility reason. vm2 (`live-patch-d2fc1fb6eaed5721`) is non-executable with `stale_approval`."
  implication: "There is no global execution-provider outage at the list projection. vm2's first known divergence is before Run; vm1 requires workflow/execution inspection."

- timestamp: "2026-09-21T00:51:00-07:00"
  checked: "Initial authenticated vm1 workflow projection"
  found: "vm1 has action.can_operate=true and no preview error, but approval.current=false with approval.status=`stale`."
  implication: "The technically executable plan-list flag is not sufficient for Run; the current workflow diverges at approval currency before any new execution request can be submitted."

- timestamp: "2026-09-21T01:02:00-07:00"
  checked: "Bounded workflow and persisted execution summaries for both live plans"
  found: "vm1 latest execution RME-EE42F88F105C9A73 and vm2 latest execution RME-E0A6B0EBDB4B9D52 are both running with provider=`sre-agent`, provider_submitted=true, empty failure_class, and messages stating Azure SRE Agent accepted the operation. Each provider_job_id is an SRE `/api/v1/threads/{uuid}` URL. vm1 has 8 executions and vm2 has 5."
  implication: "The execution-provider boundary did not fail: the deployed workflow has triggered SRE Agent. Any reported absence is either current stale-approval gating for a new run, missing UI evidence, or a post-submission SRE thread/completion issue."

- timestamp: "2026-09-21T01:02:00-07:00"
  checked: "Workflow approval/run state"
  found: "vm1 approval is stale due to `stale_evidence_snapshot`; vm2 approval is expired. Both have historical latest executions, so the workflow marks Run complete and recommends Verify. vm1 action.can_operate is true."
  implication: "A new Run is correctly unavailable until fresh approval, but that is later than the already-proven historical SRE submissions and cannot explain those threads as never triggered."

- timestamp: "2026-09-21T01:02:00-07:00"
  checked: "Execution thread evidence projection"
  found: "The SRE thread URL is present in provider_job_id, while separate status_url and thread_id fields are absent/null in the API projection."
  implication: "A projection/UI observability gap is a concrete candidate for why an operator believes no SRE trigger occurred."

- timestamp: "2026-09-21T01:13:00-07:00"
  checked: "Read-only GET of both latest persisted SRE thread URLs"
  found: "Both URLs return HTTP 200 and identify HttpTrigger production threads, proving the handles exist. vm1's referenced thread was created 2026-09-17T06:19:52Z and last modified/evaluated 2026-09-17T07:01:59Z, days before the latest execution/approval activity on 2026-09-21."
  implication: "Provider submission truth (`202 Accepted` plus existing thread handle) diverges from current-run activation truth. A stale/reused thread can make provider_submitted=true while no new SRE activity occurs."

- timestamp: "2026-09-21T01:13:00-07:00"
  checked: "Exact deployed SRE adapter acceptance contract"
  found: "After POST, the adapter accepts status 202 when response.success is true and threadId is non-empty and <=256 characters; it persists only the derived thread URL. It does not validate that the thread is newly created/updated for this run or correlated to the submitted run ID/snapshot."
  implication: "The deployed code has a mechanism capable of producing the observed stale-success state; reuse across execution history must be proven before fixing."

- timestamp: "2026-09-21T01:24:00-07:00"
  checked: "All persisted execution creation times and SRE thread handles"
  found: "No SRE thread handle is reused across executions. vm1 execution RME-EE42F88F105C9A73 was created 2026-09-17T06:19:51Z and its thread was created one second later; vm2 execution RME-E0A6B0EBDB4B9D52 was created 2026-09-17T05:19:39Z and its thread was created one second later. September 21 timestamps are verifier polling updates only."
  implication: "The SRE provider correctly created unique threads for those runs. The report concerns a current workflow that never reaches a new submission, not stale provider handles."

- timestamp: "2026-09-21T01:24:00-07:00"
  checked: "Deployed remediation UI blocker rendering"
  found: "Commit 9425d9d2 defines `SHOW_WORKFLOW_BLOCKER_STATUS = false`, converts projected `blocked` step labels to `current`, suppresses the workflow-blockers banner, and suppresses per-step blocker echoes. ExecutionAudit also omits provider name/job/thread evidence."
  implication: "The deployed browser can hide the server's reason that a mutation is unavailable, making an approval-currency refusal look like Run failed to trigger SRE."

- timestamp: "2026-09-21T01:35:00-07:00"
  checked: "Current vm1 preview versus the two newest role approvals"
  found: "Current no-patch-filter preview contains `5122874` and `5123099` with hash e409befb..., while both September 21 approvals bind only `5122874` with hash 1e47ba23.... Target, target kind, operation, and action_version are identical."
  implication: "Approval staleness is caused solely by patch-selection widening after the UI loses the approved subset, not provider/config drift."

- timestamp: "2026-09-21T01:35:00-07:00"
  checked: "Deployed Run predicate and request path"
  found: "`canRun` requires workflow.approval.current and plan.executable. `runPlan` revalidates those conditions before calling remediationApi.execute; with stale approval, no execution POST is issued."
  implication: "The first divergence is before the SRE adapter: browser workflow state/request selection prevents execute from being called."

- timestamp: "2026-09-21T01:46:00-07:00"
  checked: "Live differential with no patch_id, each individual patch, and both patches"
  found: "Only patch_id=5122874 produces the approved hash and approval.current=true. No patch_id, both patches, or patch_id=5123099 produce stale_evidence_snapshot."
  implication: "The exact approved selection is both necessary and sufficient to restore Run eligibility; no backend/provider change is needed."

- timestamp: "2026-09-21T01:46:00-07:00"
  checked: "Authenticated Playwright browser-origin API fetch from the exact deployed /remediation page"
  found: "Browser fetch returned HTTP 200; default selection was stale for two patches and approved-subset selection was current for one patch."
  implication: "The first divergence is reproduced in a real browser request path, not only curl."

- timestamp: "2026-09-21T01:03:00-07:00"
  checked: "PR #262 metadata and initial Azure resource-group query"
  found: "PR #262 merged into main at 2026-09-21T07:38:23Z (2026-09-21T00:38:23-07:00) with merge commit 421f3f9e6e6608623899f4289674e69888cc06b6. The previously assumed resource group `rg-aiops-dev` does not exist in the active subscription."
  implication: "The new report post-dates the PR merge, but current deployment correlation is still pending; resource discovery must use the subscription's actual resource-group inventory."

- timestamp: "2026-09-21T01:06:00-07:00"
  checked: "Current Container Apps deployment and effective non-secret API configuration"
  found: "aiops-dev-api revision `aiops-dev-api--pr262-421f3f9e-r1` was created 2026-09-21T00:51:38-07:00, is Healthy, receives 100% traffic, and reports AIOPS_SOURCE_REVISION=421f3f9e6e6608623899f4289674e69888cc06b6. It reports AIOPS_PATCH_EXECUTION=sre-agent and populated SRE trigger ID/origin/endpoint/subscription/target-prefix/trigger-scope/thread-scope keys; the trigger URL remains secret-backed. The paired web revision `aiops-dev-web--0000243` was created 2026-09-21T00:55:03-07:00 and is Healthy."
  implication: "PR #262 is definitely live and SRE routing is configured; the new failure must be localized to workflow state, submission, cancellation/verification, or post-submission provider behavior rather than deployment absence."

- timestamp: "2026-09-21T01:08:00-07:00"
  checked: "Authenticated read-only live vm1 execution list and workflow"
  found: "The API returns 8 executions; the newest remains RME-EE42F88F105C9A73, created 2026-09-16T23:19:51-07:00, running, provider=sre-agent, provider_submitted=true, with SRE thread `752e837a-4cc6-4240-9bb4-985fe9593e61`. Its updated_at 2026-09-21T01:03:33-07:00 is verifier polling, not a new execution. The workflow currently reports approval.current=false, status=stale, stale_reasons=[stale_evidence_snapshot], preview hash e409befb..., available patches 5122874 and 5123099, and blocker code provider_not_cancellable."
  implication: "No post-PR execution or new provider thread exists. The current report is a pre-submit workflow refusal or an existing-running-execution blocker, not evidence that a new request reached and disappeared inside SRE Agent."

- timestamp: "2026-09-21T01:10:00-07:00"
  checked: "Persisted approval snapshots, current workflow projection, deployed Run predicate, and latest execution projection"
  found: "The latest post-deployment approver decision at 2026-09-21T00:58:38-07:00 is approved for action_version 38837016a9eb5fc1 and binds patch_ids=[5122874] with snapshot hash 1e47ba23.... The live default preview binds no explicit selection, includes [5122874,5123099], and hashes to e409befb.... The workflow is approval.current=false/stale_evidence_snapshot, its Run step is complete because an older execution exists, its Verify step is current, and its blocker is provider_not_cancellable. The deployed web `runPlan` checks `workflow.approval.current` before revalidation and execute; false returns without issuing an execute request."
  implication: "The latest user flow never crossed the API execute/provider boundary. The exact root cause is fresh UI/API state widening the approved patch subset after approval; the old running SRE execution is a secondary lifecycle blocker, not a missing new trigger."

## Eliminated

- hypothesis: "The deployed API revision has no SRE Agent integration configuration."
  evidence: "The immutable revision template contains the complete SRE trigger/readiness environment-key set and a Key Vault-backed trigger URL secret reference."
  timestamp: "2026-09-21T00:18:00-07:00"

- hypothesis: "The deployed API selects the Azure patch provider instead of SRE Agent."
  evidence: "The exact live revision has AIOPS_PATCH_EXECUTION=sre-agent and complete SRE routing values."
  timestamp: "2026-09-21T00:27:00-07:00"

- hypothesis: "The Run request reached the execution service but failed before SRE provider submission."
  evidence: "Both latest persisted attempts record provider=sre-agent, provider_submitted=true, empty failure_class, an SRE thread URL, and an accepted message."
  timestamp: "2026-09-21T01:02:00-07:00"

- hypothesis: "The latest persisted SRE success points to a stale/reused thread unrelated to that execution."
  evidence: "Execution creation and SRE thread creation differ by about one second for both latest records, and all persisted SRE thread URLs are unique across the two plans."
  timestamp: "2026-09-21T01:24:00-07:00"

## Resolution

- root_cause: "After PR #262 deployment, the approved vm1 snapshot remained explicitly scoped to patch 5122874 (hash 1e47ba23...), but the fresh live workflow request widened selection to all available patches 5122874 and 5123099 (hash e409befb...). The server therefore returned stale_evidence_snapshot and the deployed web runPlan refused to call execute because approval.current was false. No new SRE Agent trigger was created. The already-running 2026-09-16 execution additionally projected provider_not_cancellable because its polled SRE thread had no approval_pending/provider_operation evidence, but that is a secondary verify-state blocker."
- fix: "Not implemented per diagnosis-only request. Minimal next action: preserve/reconstruct the approved patch subset before the workflow revalidation, without weakening server approval or run gates."
- verification: "Root cause established by timestamped read-only live API state, immutable PR #262 deployment metadata, persisted approval snapshots, persisted execution history, and deployed source inspection. No cloud mutation, execution, retry, cancellation, approval, build, or source change was performed."
- files_changed: []
