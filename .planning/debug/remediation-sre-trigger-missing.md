---
status: awaiting_deployment
trigger: "Check the deployed remediation workflow and determine why it is not triggering the SRE Agent."
created: "2026-09-20T23:47:00-07:00"
updated: "2026-09-21T02:17:00-07:00"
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
  hypothesis: "RME-EE42F88F105C9A73 remains running because the verifier equates a reachable composite thread with blank incident status to provider_active forever; the SRE deadline branch deliberately preserves provider-active threads, and every resulting no-op poll is persisted. That stale active record then deduplicates a newly approved same-snapshot execute request before provider dispatch."
  confirming_evidence:
    - "2683 persisted verifier events occur after the durable deadline; all are running/In Progress and the dominant interval is 55-75 seconds."
    - "The real thread has not changed since 2026-09-17T07:01:59Z, has blank incident status, no action flags, no provider_operation, and zero approvals."
    - "The deployed verifier maps that exact shape to running/provider_active=true, and poll_verification preserves an active SRE thread after deadline."
    - "A fresh approval at 07:58:38Z exactly matches the old snapshot; execute returned 202 at 07:59:27Z, while create_or_get's active same-snapshot guard returned the old record and execute exits before dispatch."
  falsification_test: "The diagnosis would be false if the thread had typed pending/submitted/terminal evidence, if a post-deadline event terminalized the record, if the fresh approval snapshot differed, or if a new execution/thread existed after the 07:59Z POST; none is observed."
  fix_rationale: "A safe fix must distinguish provider reachability from recent typed activity, terminalize stale no-evidence threads through the existing timeout/unknown recovery path, and stop persisting unchanged polls; once terminal, the existing fresh-approval identity path can create a new request without weakening active-execution safety."
  blind_spots: "The provider contract does not expose an explicit generic terminal state for this blank-status shape; the exact inactivity threshold and use of modified/evaluated timestamps require product-policy confirmation. No mutation was performed to prove the post-terminal retry path live."
  candidate_causes:
    - "code: verifier treats blank composite status as active forever, deadline preserves provider_active threads, transitions append unchanged polls, and active same-snapshot dedup returns the old record."
    - "data: the SRE thread is reachable but quiescent with no typed terminal, pending approval, or submitted-operation evidence."
    - "environment: one process-local coordinator polls against durable state; current replica count is one, so replica multiplication is eliminated as primary."
  and_gate: "Yes for the missing 07:59Z request: stale provider data plus the verifier's unbounded active classification keeps the record active, and the active same-snapshot dedup then suppresses dispatch. Cancel absence follows independently from missing approval_pending evidence; event growth additionally requires unconditional transition persistence."

bug_class: "Bohrbug: deterministic state-machine/liveness classification defect with deterministic poll amplification."
hypothesis: "Confirmed: stale blank-status SRE liveness is preserved indefinitely, amplifies no-op history, and blocks same-snapshot dispatch."
test: "Completed against immutable deployed source, full persisted state, replica logs, deployment scale, and live SRE read model."
expecting: "Satisfied: all observations match the code path and competing provider/config/multi-replica explanations are eliminated."
next_action: "Apply the focused SRE verifier/lifecycle patch on a branch that contains deployed commit 05065b82 (for example origin/fix/sre-request-cancellation); the active feat/kb-finding-title checkout predates all SRE implementation files and cannot safely receive this patch."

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

- timestamp: "2026-09-21T01:15:00-07:00"
  checked: "User-provided screenshot of RME-EE42F88F105C9A73"
  found: "The execution is Running on Attempt 1 with provider state In Progress, Pending outcome, 2 attempts remaining, 1 submitted attempt, expired verification deadline 2026-09-16 23:49:52 local, next automatic check `this minute`, 2691 collapsed events, and no visible Cancel request control."
  implication: "The continuation must distinguish an overdue lifecycle/transition-amplification defect and cancellation projection from the already-confirmed absence of a new execute request."

- timestamp: "2026-09-21T01:24:00-07:00"
  checked: "Exact deployed PR #262 `poll_verification` and SRE verifier source"
  found: "The nominal deadline-first branch explicitly excludes every running SRE execution with a provider_job_id. After polling, deadline expiry terminalizes only when the provider is unavailable or does not prove `provider_active`; a valid composite nonterminal status maps to running/In Progress with provider_active=true and therefore remains running indefinitely."
  implication: "The expired deadline is not ignored by parsing or reset; deployed code deliberately converts it from a hard SRE deadline into a liveness-dependent deadline, allowing a reachable but stale In Progress thread to survive forever."

- timestamp: "2026-09-21T01:24:00-07:00"
  checked: "Exact deployed state-store transition and coordinator scheduling source"
  found: "Every transition call appends an immutable history event and increments the record revision even when status remains running. Each still-running verifier result calls running→running transition, updates verified_state/evidence/attempt count/next_verification_at, and uses capped 60-second backoff. Every API process starts its own 10-second process-local coordinator, while due eligibility is durable in next_verification_at and writes use file-lock plus revision/status CAS."
  implication: "One unchanged poll necessarily creates one event. Durable scheduling limits ordinary success to roughly one accepted write per minute, but every replica independently scans and request-path polling may add extra CAS winners."

- timestamp: "2026-09-21T01:24:00-07:00"
  checked: "Exact deployed cancellation eligibility and UI contract"
  found: "A running SRE execution is cancellable only when persisted verification_evidence has approval_pending=true and no provider_operation. Composite In Progress has neither, so execution_view sets cancellable=false and ineligibility_reason=provider_not_cancellable; the UI only renders Cancel request when cancellable is true."
  implication: "The absent Cancel control is a deterministic server-derived consequence of the provider read model, not a missing button rendering defect."

- timestamp: "2026-09-21T01:31:00-07:00"
  checked: "Exact deployed workflow route and browser polling source"
  found: "Every GET `/plans/{plan_id}/workflow` synchronously calls `poll_verification` whenever the latest execution is running, regardless of durable `next_verification_at`. The browser's bounded automatic loop uses GET `/executions/{id}` instead, which only reads; workflow GETs occur on selection/refresh/revalidation and can therefore append out-of-cadence events."
  implication: "Transition amplification has two writers: due background coordinators and any workflow projection read. The workflow GET violates read-only projection semantics and can amplify lifecycle history beyond the durable scheduler."

- timestamp: "2026-09-21T01:31:00-07:00"
  checked: "Exact deployed create-or-get and new-run eligibility source"
  found: "Execution identity includes plan, snapshot hash, action version, and approval decision ID, but a second guard returns an existing related record when the same approved snapshot has any queued/running/retrying execution. The UI also withholds Start a new run for running records, and running records are not supersedable."
  implication: "The stale running execution independently prevents a same-snapshot new execution even if a fresh approval gets past the UI. It does not explain the observed zero execute request, which was already caused by stale_evidence_snapshot, but it would become the next blocker for the exact old snapshot."

- timestamp: "2026-09-21T01:45:00-07:00"
  checked: "Full live persisted state for RME-EE42F88F105C9A73"
  found: "The record has revision 2719/2720 history events, 2717 verifier attempts at capture, one attempt containing the entire history, status running, verified_state In Progress, deadline 2026-09-17T06:49:52Z, and 2683 events after that deadline. Exactly 2717 events are actor execution-verifier and In Progress; no terminal event exists."
  implication: "The 2691-event screenshot is deterministic poll-transition amplification, not thousands of provider actions. Each no-op verification poll is persisted as a full audit event."

- timestamp: "2026-09-21T01:45:00-07:00"
  checked: "Persisted event timing distribution"
  found: "2719 verifier events span 97.88 hours. The last 24 hours contain 1406 events (58.58/hour); 2541 inter-event gaps are 55-75 seconds, matching the 60-second durable cap. Only 100 gaps are under 30 seconds and 145 under 55 seconds, consistent with extra workflow-GET polls/restarts around the base scheduler. The active deployment has exactly one API replica, ruling out current multi-replica multiplication."
  implication: "Primary amplification is one persisted no-op per minute indefinitely. Read-triggered workflow polls and restarts account for bounded extra events; current replica concurrency is not the principal cause."

- timestamp: "2026-09-21T01:45:00-07:00"
  checked: "Actual SRE thread and approval read models"
  found: "Thread 752e837a-4cc6-4240-9bb4-985fe9593e61 was created 2026-09-17T06:19:52Z and last modified/evaluated 2026-09-17T07:01:59Z. It has lastMessage.isComplete=true, blank incident status, no critical/warning actions, no provider_operation, no wait reason/deadline, and GET approvals returns an empty list."
  implication: "The provider is reachable but has been quiescent for roughly four days. The verifier incorrectly treats structural reachability plus an empty nonterminal incident status as proof of ongoing activity."

- timestamp: "2026-09-21T01:45:00-07:00"
  checked: "Current API replica access logs after PR #262"
  found: "At 07:58:38Z a new approval decision was POSTed; at 07:59:27Z the browser POSTed `/remediation/plans/live-patch-32c8caf536ce9e7f/execute` and received 202. No API errors occurred. The execution list still contains only the prior 8 records and no new SRE thread."
  implication: "The latest run did cross the execute API boundary. The earlier conclusion that all post-PR attempts stopped client-side is disproven for this 07:59Z attempt."

- timestamp: "2026-09-21T01:45:00-07:00"
  checked: "Old execution snapshot versus latest post-PR approval"
  found: "The old running execution binds approval RMD-61FC68304A621087 from 2026-09-17, snapshot hash 1e47ba23..., patch_ids=[5122874], action_version 38837016a9eb5fc1. The 2026-09-21T07:58:38Z approval has a new decision ID but the exact same snapshot hash, patch set, and action version."
  implication: "The deployed `_blocks_new_approval_execution` same-snapshot active guard necessarily returned RME-EE42F88F105C9A73 with claimed=false; `execute` then returned it before provider dispatch. This stale execution directly explains the missing new SRE request for the 07:59Z run."

- timestamp: "2026-09-21T01:53:00-07:00"
  checked: "Deployed regression tests for SRE deadline/liveness and active dedup"
  found: "Tests explicitly require any provider_active SRE review thread to remain running past the local deadline and require a message-complete, blank-incident-status composite to set provider_active=true. Separate tests require a fresh same-snapshot approval to return the existing queued/running/retrying execution and not submit again."
  implication: "The failure is an uncovered boundary between individually intentional rules: blank status is treated as active without freshness, active status bypasses timeout, and active dedup suppresses the new request. No test covers a reachable but unchanged blank-status thread days past deadline."

- timestamp: "2026-09-21T01:53:00-07:00"
  checked: "Next automatic check UI projection"
  found: "Each running poll writes next_verification_at=now+60s; the UI renders this durable timestamp through minute-rounded relative time. Therefore a continuously refreshed record naturally displays `this minute` on every view."
  implication: "The label is not process-local scheduler state; it truthfully reflects a durable timestamp that is perpetually advanced by the defective running loop."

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

- hypothesis: "The screenshot's thousands of events were caused primarily by multiple API replicas racing."
  evidence: "The live revision has maxReplicas=1 and exactly one ready replica; 2541 event intervals are 55-75 seconds, matching one coordinator's 60-second capped backoff."
  timestamp: "2026-09-21T01:45:00-07:00"

- hypothesis: "No post-PR execute request reached the API."
  evidence: "Replica access logs show POST execute returned 202 at 2026-09-21T07:59:27Z immediately after the fresh approval."
  timestamp: "2026-09-21T01:45:00-07:00"

- timestamp: "2026-09-21T02:17:00-07:00"
  checked: "Active checkout against the immutable deployed source lineage and the candidate SRE maintenance branch"
  found: "feat/kb-finding-title is 60 commits ahead and 526 commits behind deployed commit 05065b82, with merge base 2f29bea3. It does not contain src/intelligence/remediation/sre_agent_verifier.py, src/operations/patching/sre_agent_adapter.py, or tests/test_sre_agent_execution_verifier.py. origin/fix/sre-request-cancellation contains deployed commit 05065b82 and the affected SRE lifecycle files."
  implication: "Adding the requested red/green tests or a local lifecycle patch here would require backporting the entire unrelated SRE feature and its runtime wiring into a dirty user-owned branch. That is not a minimal safe fix and would not validate the deployed code path."

- timestamp: "2026-09-21T02:17:00-07:00"
  checked: "Deployed remediation routes and lifecycle implementation at commit 05065b82"
  found: "GET /remediation/executions/{execution_id} invokes the governed poll_verification operation for running records. After the lifecycle patch is deployed, this operation will terminalize RME-EE42F88F105C9A73 as failed/unknown with failure_class=verification_timed_out when the only thread evidence remains last_message_complete=true and blank incident status. POST /executions/{id}/retry is the governed bounded retry path; POST /executions/{id}/supersede is reserved for exhausted non-ambiguous records."
  implication: "Recovery must use the deployed service/API and its audit trail, never direct execution-store JSON edits. A fresh approval with the same snapshot becomes claimable after the old record is terminal; the standard POST /plans/{plan_id}/execute may then create and dispatch a new execution."

- timestamp: "2026-09-21T01:23:34-07:00"
  checked: "PR #260 ancestry and approved-subset implementation on current origin/main"
  found: "PR #260 is merged as current origin/main commit 7ca1f0b6e90b1e53124e41fe39b276db0bf5463d (`fix(remediation): restore approved patch selection`). Its production logic restores the latest approved patch IDs without widening and the existing focused positive test passes. Current main therefore needs neither a PR #260 cherry-pick nor a duplicate production patch."
  implication: "Unified handoff should be based on current main and add only the independently missing stale-execution fix plus refusal-edge coverage."

- timestamp: "2026-09-21T01:23:34-07:00"
  checked: "Unified clean-branch implementation and focused validation"
  found: "Branch fix/unified-remediation-sre-recovery was created from origin/main 7ca1f0b6. Commit b60e6a416 adds typed-activity deadline handling and unchanged-poll transition suppression; commit 90f5c3d9d adds missing approved-subset refusal tests. Both lifecycle tests were red on current main and green after the fix. Adjacent Python suites, ruff, and the 82-test remediation page suite passed; git diff --check is clean."
  implication: "One clean branch now contains PR #260's already-merged subset restoration plus the independently required lifecycle correction and all three requested regression dimensions."

## Resolution

- root_cause: "(A) Stale lifecycle: the SRE verifier maps a reachable message-complete composite with blank incident status and no action/submission evidence to running/provider_active=true. `poll_verification` deliberately exempts provider-active SRE threads from the expired deadline, so this quiescent thread can never terminalize; every poll calls running→running transition and appends an immutable event. (B) Cancel absence: cancellation is deliberately eligible only for typed approval_pending=true with no provider_operation. This thread has zero approvals and no pending-action flags, so the server projects provider_not_cancellable and the UI correctly omits Cancel. (C) Missing new request: the fresh 07:58Z approval exactly matches the old execution snapshot; the 07:59Z execute POST reached the API, but `create_or_get` returned the still-running related execution with claimed=false and `execute` returned before provider dispatch. Thus A directly caused C for that attempt. Separately, fresh default UI state can still widen patch selection and cause stale_evidence_snapshot before execute, as previously established."
- fix: "Unified handoff is commit 90f5c3d9de8ca02a4e3f607bda6ddd3868e6f750 on branch fix/unified-remediation-sre-recovery, based on current origin/main 7ca1f0b6. PR #260's exact approved-subset restoration is already the base. Added source changes permit deadline extension only for typed SRE activity (approval_pending, provider_operation, nonblank incident status, or critical/warning actions) and suppress duplicate immutable transitions when only scheduler state changes. Added fail-closed subset refusal coverage for non-snapshot staleness and empty approved IDs. Not deployed."
- verification: "Approved-subset focused suite passes 82 tests, including restoration without widening plus action-version mismatch, unavailable-ID, non-snapshot-staleness, and empty-selection refusal edges. Both new lifecycle tests failed on current main before source changes and passed after. Adjacent execution/verifier/coordinator/scheduling/retry/supersede/review-fix suites and ruff passed; git diff --check is clean. No Azure call or mutation was performed."
- files_changed:
  - "src/intelligence/remediation/execution_service.py"
  - "src/intelligence/remediation/execution_store.py"
  - "tests/test_remediation_verification_review_fixes.py"
  - "web/src/app/remediation/page.test.tsx"
- source_fix_commit: "90f5c3d9de8ca02a4e3f607bda6ddd3868e6f750"
- source_fix_branch: "fix/unified-remediation-sre-recovery"
- source_fix_base: "7ca1f0b6e90b1e53124e41fe39b276db0bf5463d"
- deployment_status: "not deployed"
- recovery_runbook: "After the focused patch is deployed and its regression suite is green: (1) precondition: capture the execution ID, revision/history count, thread ID, approval decision ID, snapshot hash, and current read-only thread/approval evidence; confirm the thread still has no typed terminal, approval_pending, or provider_operation signal. (2) Using an authorized read principal, call GET /remediation/executions/RME-EE42F88F105C9A73 (or allow the durable verification coordinator to poll once); this governed service operation must append exactly one terminal transition with status=failed, outcome=unknown, failure_class=verification_timed_out, verified_state=verification_deadline_exceeded, and the stale-thread failure detail. (3) read the execution again and preserve its audit event; do not edit execution-store JSON. (4) verify the old record is no longer queued/running/retrying and that the same-snapshot active guard no longer returns it. (5) create or confirm a current governed approval for the intended exact patch snapshot, then use POST /remediation/plans/live-patch-32c8caf536ce9e7f/execute under the ordinary operate authorization. Expected result: a fresh execution ID is created and claimable/provider-dispatched; verify its distinct provider thread/evidence through GET /executions/{new_id}. If no governed deployment exposes the GET polling route, ship a bounded, audited admin migration command that accepts exactly one execution ID, requires a dry-run and expected revision/status, verifies the stale typed-evidence predicate, performs the same service transition, emits the normal immutable audit event, and refuses every other record."
- deferred_items: "Return explicit reused_active_execution/claimed=false semantics from POST execute rather than a generic 202; remove lifecycle mutation from GET /plans/{plan_id}/workflow and retain it only in the durable coordinator; separately decide whether schedule-only changes are audit-significant enough to retain as poll telemetry rather than immutable execution transitions."
