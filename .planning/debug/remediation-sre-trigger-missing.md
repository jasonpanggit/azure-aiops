---
status: resolved
trigger: "Check the deployed remediation workflow and determine why it is not triggering the SRE Agent."
created: "2026-09-20T23:47:00-07:00"
updated: "2026-09-21T03:03:00-07:00"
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
  hypothesis: "Fresh SRE thread 601b494d-d62e-4ad3-a645-c717971bd984 blocked because the repo submitted an SRE install envelope based on vulnerability/open-finding evidence, while the only layer enforcing Azure Update Manager patch-assessment freshness is the downstream SRE read skill. The repo's live patch acquisition reads softwarePatch rows and normalizes their provider lastModifiedDateTime into vulnerability observed_at, but planning/available-patch projection drops the parent patchAssessmentResults/latest timestamp/activity/reboot evidence; approval snapshots hash only target_id, patch_ids, target_kind, operation, and action_version; execute revalidates the same incomplete snapshot and dispatches to SRE. Therefore a >24h AUM assessment can remain approvable/executable until SRE blocks."
  confirming_evidence:
    - "Live API accepted POST /execute at 2026-09-21T08:28:41Z and persisted new execution RME-D09A275607546DDE with provider=sre-agent, provider_submitted=true, thread 601b494d-d62e-4ad3-a645-c717971bd984, target Arc vm1, patch_ids=[5122874], snapshot hash 1e47ba23."
    - "SRE thread 601b... lastMessage at 2026-09-21T08:29:45Z is blocked_no_action: KB5122874 assessment is 405,313 seconds old, exceeds 24h, no install command presented/submitted; provider_operation and approval are null."
    - "SRE read skill source defines maximum_age_seconds=86400 and computes age_seconds from PatchAssessmentResources parent assessment_last_modified_at; this policy is in infra/sre-agent/skills/aiops-read-patch-applicability-v1/SKILL.md, not this repo's planner/execute code."
    - "Source trace: collect_live_patch_snapshot queries only /softwarepatches rows; normalization preserves provider lastModifiedDateTime as finding observed_at, but VulnerabilityIntelligenceService.asset_exposures does not project assessment timestamp/activity/reboot fields; PatchingService falls back to AvailablePatch(source='derived:open-findings'); build_execution_snapshot includes available_patches but snapshot_hash excludes them and approval/execute gates do not validate assessment freshness."
  falsification_test: "The diagnosis would be false if preview/workflow/approval/execute had a blocker using parent PatchAssessmentResources/latest lastModifiedDateTime/activity/reboot_pending <=24h, or if the submitted execution snapshot carried fresh authoritative assessment evidence. Source and live payloads show neither."
  fix_rationale: "The minimal safe fix is to carry authoritative assessment freshness evidence from acquisition into PatchTarget/AvailablePatch and enforce a fail-closed blocker before approval and again at execute-time from a fresh snapshot. This prevents SRE submission on stale evidence and avoids TOCTOU between approval and execute."
  blind_spots: "The SRE service does not expose the full structured read-skill JSON through the thread summary read; the exact stale parent timestamp is inferred from the SRE message time minus 405,313s (~2026-09-16T15:54:32Z) and the locked read-skill query semantics. I did not mutate Azure or source."
  candidate_causes:
    - "code: repo loses/ignores AUM assessment parent timestamp/activity/reboot freshness between ARG acquisition and remediation planning/approval/execute."
    - "data: vm1 had an applicable KB5122874 open finding, but its parent AUM assessment evidence was older than SRE's PT24H policy when dispatched."
    - "environment/provider: SRE read skill correctly blocks stale PatchAssessmentResources evidence; current Azure now shows an Arc assessment InProgress after 08:31Z, but that started after the 08:28Z execute/08:29Z SRE block and does not retroactively validate the submitted run."
  and_gate: "Yes: the stale Azure assessment alone is safe if the repo gates it; the repo's missing freshness gate alone is latent until assessment age exceeds 24h. The live failure required both stale parent evidence and missing repo-side defense-in-depth."

bug_class: "Bohrbug: deterministic stale-evidence gating failure; the fresh SRE read skill blocks on an explicit 24h assessment-age rule while remediation planning/execution previously treated vulnerability-observation freshness as sufficient."
hypothesis: "Confirmed: planning/approval/execute submitted SRE based on selected-KB open-finding evidence without a repo-side AUM assessment-freshness gate; SRE enforced PT24H and blocked."
test: "Completed against Unified source, deployed env/logs, live API execution RME-D09A275607546DDE, SRE thread 601b494d-d62e-4ad3-a645-c717971bd984, ARG/az read-only data, and installed az help."
expecting: "Satisfied: the first authoritative timestamp layer is AUM PatchAssessmentResources/latest in the SRE read skill query; every repo layer before SRE either drops or ignores it."
next_action: "Implement proposed source fix on a clean branch only after approval: add patch assessment metadata/freshness projection and enforce stale_patch_assessment blockers at planner/list/workflow, preview/approval snapshot, and execute-time revalidation; add focused tests listed in Resolution.latest_tests."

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

- timestamp: "2026-09-21T02:35:00-07:00"
  checked: "Scope against .planning/STATE.md and current worktrees"
  found: "Phase 03.2-03.6 remediation identity/governance/execution work is completed scope in STATE.md, and this continuation is read-only diagnosis plus fix design for a live remediation governance defect. Primary checkout is dirty and intentionally not touched for source; Unified comparison branch /private/tmp/azure-aiops-unified-remediation-sre-recovery is clean enough for source reads and is at fix/unified-remediation-sre-recovery."
  implication: "Proceeding with debug-file updates and read-only source/Azure inspection is in scope; source mutation is deferred."

- timestamp: "2026-09-21T02:39:00-07:00"
  checked: "Unified source: live patch evidence acquisition and normalization"
  found: "`src/semantic/live_operations.py` collects request-time ARG `patchassessmentresources` rows only where `type endswith '/softwarepatches'` and projects `observed_at=now()`; `_patch_finding` normalizes each softwarePatch row. `src/intelligence/vulnerability/normalization.py` maps `properties.lastModifiedDateTime` to `provider_event_time`/`observed_at` for the normalized exposure row."
  implication: "The first repo layer that can see provider-owned patch row timestamps is acquisition/normalization, but it is child softwarePatch evidence, not the parent `patchAssessmentResults/latest` assessment freshness SRE later requires."

- timestamp: "2026-09-21T02:41:00-07:00"
  checked: "Unified source: vulnerability asset exposure and patch target projection"
  found: "`VulnerabilityIntelligenceService.asset_exposures()` groups active findings by server and projects `missing_kbs`, CVEs, scores, and finding IDs, but does not project AUM parent assessment timestamp, assessmentActivityId, rebootPending, or assessment status. `PatchingService._available_patches()` therefore either uses injected `patch_assessments` rows when provided, or falls back to `AvailablePatch(source='derived:open-findings')` from `missing_kbs`; live runtime path supplies no parent assessment rows."
  implication: "Authoritative assessment freshness is lost before remediation candidate/available-patch derivation. The current execution snapshot's `available_patches[].source='derived:open-findings'` confirms the live path executed on derived vulnerability evidence rather than observed fresh assessment evidence."

- timestamp: "2026-09-21T02:43:00-07:00"
  checked: "Unified source: approval snapshot, workflow, and execute gates"
  found: "`build_execution_snapshot()` includes `target_id`, `patch_ids`, `target_kind`, `operation`, `action_version`, and `available_patches`, but `execution_snapshot_hash()` hashes only target_id/patch_ids/target_kind/operation/action_version. `preview_plan()` and `plan_workflow()` call the snapshot builder and approval gate without an assessment freshness blocker. `execute_plan()` delegates to `RemediationExecutionService.execute()`, which revalidates the same approval/snapshot and then calls `PatchingService.trigger()`; neither layer checks assessment age before SRE submission."
  implication: "Planning/list projection, preview/approval snapshot, and execute-time revalidation all currently allow a stale patch assessment through if the selected KB is still present as an open finding."

- timestamp: "2026-09-21T02:45:00-07:00"
  checked: "SRE contract and 24h policy source"
  found: "`src/operations/patching/sre_agent_adapter.py` declares `SRE_PATCH_APPLICABILITY_MAXIMUM_AGE = 'PT24H'` and includes it in the outbound skill contract. `infra/sre-agent/skills/aiops-read-patch-applicability-v1/SKILL.md` line 91 sets `maximum_age_seconds = 86400`, line 92 computes `age_seconds` from `observed_at` and `assessment_last_modified_at`, line 93 returns `blocked_stale` when age is outside 0..86400, and lines 116-120 require PT24H freshness. The trigger definition repeats PT24H freshness and no-action-on-stale policy."
  implication: "The exact 24h policy is SRE read-skill/trigger contract, not a planner policy in the repo. The `405,313 seconds` value is computed by the SRE read skill's fixed KQL/result handling, not by remediation planner/execute code."

- timestamp: "2026-09-21T02:47:00-07:00"
  checked: "Live deployment and logs"
  found: "aiops-dev-api receives 100% traffic on revision `aiops-dev-api--pr262-421f3f9e-r1`, `AIOPS_SOURCE_REVISION=421f3f9e6...`, `AIOPS_PATCH_EXECUTION=sre-agent`, SRE endpoint/trigger/subscription/target-prefix populated. Logs show GET workflow for `live-patch-32c8caf536ce9e7f?patch_id=5122874`, then `POST /api/v1/remediation/plans/live-patch-32c8caf536ce9e7f/execute` returned 202 at 2026-09-21T08:28:41Z, followed by GETs for `RME-D09A275607546DDE`."
  implication: "This new failure is not a client-side or approval-only refusal; the API submitted a fresh SRE execution and accepted it as provider-submitted."

- timestamp: "2026-09-21T02:49:00-07:00"
  checked: "Live execution RME-D09A275607546DDE via API"
  found: "Execution is running, provider=sre-agent, provider_submitted=true, provider_job_id points to SRE thread `601b494d-d62e-4ad3-a645-c717971bd984`, created 2026-09-21T08:28:36.979Z. Snapshot binds Arc-enabled vm1, patch_ids=[5122874], action_version 38837016a9eb5fc1, snapshot_hash 1e47ba23..., but `available_patches` entries are `source='derived:open-findings'` and have empty `published_at`; no assessment_last_modified_at, assessment_activity_id, reboot_pending, or assessment_fresh_until field is present."
  implication: "The persisted provider submission proves stale assessment evidence passed every repo-side gate. The snapshot shape proves the missing fields needed to defend against SRE's stale-assessment block."

- timestamp: "2026-09-21T02:50:00-07:00"
  checked: "SRE thread 601b494d-d62e-4ad3-a645-c717971bd984"
  found: "Thread read returns lastMessage by SREAgent at 2026-09-21T08:29:45.5898024Z: `blocked_no_action` — KB `5122874` assessment is stale: 405,313 seconds old, exceeding the 24-hour limit. No patch installation command was presented or submitted. `approval`, `provider_operation`, and tool execution fields are null; lastMessage.isComplete=true."
  implication: "SRE behaved correctly and did not execute a mutating install. 405,313 seconds before the message time is approximately 2026-09-16T15:54:32Z, confirming the failure is stale assessment freshness, not stale vulnerability-observation freshness."

- timestamp: "2026-09-21T02:51:00-07:00"
  checked: "Read-only Azure resource and patch assessment state"
  found: "ARG shows both Compute VM1 and HybridCompute vm1; the target used by the execution is `/subscriptions/a87a8e64-a52a-4aa8-a760-5e8919d23cd1/resourcegroups/aiops-demo-rg/providers/microsoft.hybridcompute/machines/vm1`, and the HybridCompute machine is Connected/Succeeded. ARG now shows `.../Microsoft.HybridCompute/machines/vm1/patchAssessmentResults/latest` status InProgress with lastModifiedDateTime 2026-09-21T08:31:40.729Z; this is after the 08:28 execute and 08:29 SRE stale block."
  implication: "A refresh/assessment was started by some other actor after the failed SRE run; it does not validate the run. It does show the current governed Azure API state and that vm1 resource group/subscription are `aiops-demo-rg` / `a87a8e64-a52a-4aa8-a760-5e8919d23cd1`."

- timestamp: "2026-09-21T02:52:00-07:00"
  checked: "Installed az CLI help for Arc assessment command"
  found: "`az connectedmachine assess-patches` exists and is described as `Assess patches on an Azure Arc-Enabled Server`; help accepts `--ids` or `--resource-group --name --subscription`, plus optional `--no-wait`. `az connectedmachine install-patches` is the separate mutating install path and requires maximum duration/reboot/windows parameters."
  implication: "The governed Azure command to trigger a fresh assessment without installing is `az connectedmachine assess-patches`, but it is still a mutating command and was not run."

- timestamp: "2026-09-21T02:53:00-07:00"
  checked: "Repo search for governed assessment refresh endpoint/job"
  found: "No API endpoint or job exposes a governed `assess-patches`/fresh-assessment operation. Existing repo references are the SRE read skill, query catalog/onboarding read validation, and patch assessment read models; mutation endpoints cover remediation execute/retry/cancel/supersede and patch install via SRE, not assessment refresh."
  implication: "There is no safer in-repo governed refresh mechanism to prefer today. The runbook must label raw `az connectedmachine assess-patches` as MUTATING / DO NOT RUN unless an authorized writer session executes it."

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

- hypothesis: "The fresh 601b SRE failure was caused by a missing SRE trigger or SRE provider outage."
  evidence: "Execution RME-D09A275607546DDE persisted provider=sre-agent, provider_submitted=true, and SRE thread 601b... exists/readable. SRE produced a precise blocked_no_action message and no provider_operation."
  timestamp: "2026-09-21T02:54:00-07:00"

- hypothesis: "The repo already has a governed refresh/assessment endpoint or job that should have been used instead of raw Azure CLI."
  evidence: "Search found SRE read skill/query catalog/read validation and install execution paths, but no API route/job for `assess-patches` or HybridCompute patchAssessmentResults beginAssessment."
  timestamp: "2026-09-21T02:54:00-07:00"

- hypothesis: "The 405,313-second stale age was computed by remediation planner/approval/execute code."
  evidence: "The only code containing the PT24H/86400 age computation is the SRE read skill fixed KQL and trigger contract; repo planner/execute persisted no assessment timestamp fields and does not compute assessment age."
  timestamp: "2026-09-21T02:54:00-07:00"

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
- latest_root_cause: "Fresh live failure 601b494d-d62e-4ad3-a645-c717971bd984: remediation planning/approval/execute gates treat vulnerability/open-finding freshness as sufficient and lose/ignore Azure Update Manager parent assessment freshness. The authoritative AUM parent assessment timestamp/activity/reboot data first exists in PatchAssessmentResources/latest as used by the SRE read skill, but the repo's live acquisition only feeds softwarePatch findings into vulnerability exposure; `asset_exposures` and `PatchingService` project `AvailablePatch(source='derived:open-findings')` without assessment_last_modified_at/assessment_activity_id/reboot_pending/fresh_until; `execution_snapshot_hash` ignores available_patches; preview/workflow/approval/execute have no stale-assessment blocker; execute submitted to SRE. SRE correctly enforced PT24H and blocked_no_action with age 405,313 seconds, no install command."
- latest_fix_design: "Add defense-in-depth assessment freshness gating before SRE submission. Minimal safe source shape: carry AUM parent assessment evidence into the patch target/read model (`assessment_last_modified_at`, `assessment_activity_id`, `assessment_status`, `reboot_pending`, `assessment_age_seconds` or `assessment_fresh_until`, source='azure_update_manager_assessment') and distinguish it from vulnerability observation freshness. Add a closed blocker code such as `stale_patch_assessment` (or `patch_assessment_stale`) plus details `{target_id, patch_ids, assessment_last_modified_at, maximum_age_seconds: 86400, age_seconds, refresh_command_hint}`. Gate in three layers: (1) planner/list/workflow projection marks the plan non-executable and adds blocker when selected/all candidate patches lack a fresh parent assessment; (2) preview/approval snapshot includes immutable assessment freshness fields and refuses approval when stale/missing, so approved snapshots cannot omit the freshness proof; (3) `RemediationExecutionService.execute()` rebuilds the current snapshot and refuses with the same blocker immediately before `PatchingService.trigger()` to avoid approval-to-execute TOCTOU. Keep SRE read skill as final defense."
- latest_command_runbook: "Read-only inspect latest Arc assessment: `az graph query -q \"PatchAssessmentResources | where id =~ '/subscriptions/a87a8e64-a52a-4aa8-a760-5e8919d23cd1/resourceGroups/aiops-demo-rg/providers/Microsoft.HybridCompute/machines/vm1/patchAssessmentResults/latest' or id startswith '/subscriptions/a87a8e64-a52a-4aa8-a760-5e8919d23cd1/resourceGroups/aiops-demo-rg/providers/Microsoft.HybridCompute/machines/vm1/patchAssessmentResults/latest/softwarePatches' | project id,name,type,properties | order by type asc, id asc\" --subscriptions a87a8e64-a52a-4aa8-a760-5e8919d23cd1 -o json --only-show-errors`. MUTATING / DO NOT RUN without explicit approval: `az connectedmachine assess-patches --ids /subscriptions/a87a8e64-a52a-4aa8-a760-5e8919d23cd1/resourceGroups/aiops-demo-rg/providers/Microsoft.HybridCompute/machines/vm1 --no-wait true --only-show-errors -o json`. Equivalent mutating syntax from az help: `az connectedmachine assess-patches --resource-group aiops-demo-rg --name vm1 --subscription a87a8e64-a52a-4aa8-a760-5e8919d23cd1 --no-wait true --only-show-errors -o json`."
- latest_tests: "Add backend tests before source change: (1) `tests/test_api_remediation_approvals.py` or new `tests/test_remediation_patch_assessment_freshness.py`: stale assessment metadata (>86400s) makes preview/workflow return conflict/blocker `stale_patch_assessment`, approval.current false/refused, no decision snapshot can be recorded. (2) Same file: fresh assessment metadata (<=86400s, matching activity/timestamps, reboot_pending=false) permits preview and snapshot includes assessment fields; snapshot hash changes when assessment generation/timestamp changes enough to affect freshness proof. (3) `tests/test_api_remediation_execution.py` / `tests/test_remediation_execution_service.py`: execute revalidates after approval; if target assessment becomes stale between approval and execute, provider adapter is not called, execution fails/pre-submit with provider_submitted=false and failure_class=target_precondition/internal_validation plus blocker reason. (4) `tests/test_api_remediation_router.py`: plan list/workflow projects non-executable/degradation/blockers for stale assessment separately from vulnerability evidence freshness. (5) Extend `tests/test_patching_sre_agent_adapter.py`/`tests/test_sre_agent_patch_skills.py` only to assert contract constant alignment (`PT24H`/86400) remains the final SRE defense; do not move SRE-only policy out of skill tests. (6) Web `web/src/app/remediation/page.test.tsx`: stale_patch_assessment blocker renders refresh guidance and Run is unavailable."
- latest_files_involved:
  - "src/semantic/live_operations.py:185-194 and 213-220 — collects softwarePatch rows for findings; parent PatchAssessmentResources/latest freshness is not carried into remediation planner."
  - "src/intelligence/vulnerability/normalization.py:327-337 — normalizes row lastModifiedDateTime into exposure observed_at, conflating child/vulnerability evidence freshness with parent assessment freshness."
  - "src/intelligence/vulnerability/service.py:540-610 — `asset_exposures()` drops assessment timestamp/activity/reboot fields."
  - "src/operations/patching/service.py:84-175 — `PatchingService` can accept patch_assessments but live path falls back to derived open findings; no freshness gate."
  - "src/operations/patching/models.py:70-170 — `AvailablePatch`/`PatchTarget` lack assessment freshness fields."
  - "src/intelligence/remediation/approval_decisions.py:21-37 and 92-150 — snapshot hash excludes `available_patches`; snapshot lacks freshness proof contract."
  - "src/api/routers/remediation.py:435-520, 711-930, 1066-1092 — preview/workflow/execute do not gate stale patch assessment."
  - "src/operations/patching/sre_agent_adapter.py:34-53, 80-145, 500-650 — SRE payload declares PT24H read-skill contract but cannot prevent repo-side stale submissions until downstream SRE blocks."
  - "infra/sre-agent/skills/aiops-read-patch-applicability-v1/SKILL.md:63-96 and 116-120 — authoritative fixed query computes `age_seconds` and blocks >86400s."
  - "infra/sre-agent/patch-trigger.v1.json:43 — trigger prompt requires PT24H freshness and blocked_no_action on stale evidence."
- latest_verification: "Diagnosis-only. Ran read-only source inspection, az help, ARG/resource/log/API/SRE GETs. Did not run assessment/install/deployment/source mutation. Azure mutation command identified but not executed."
- abandon_fix_status: "Implemented on the same clean unified branch, not deployed. Adds an explicit self-service `Abandon request` recovery action for a running Azure SRE Agent execution that is quiescent/blocked_no_action with no pending approvals and no typed provider operation, so a demo record never requires manual Unified store repair. Preserves the prior approved-subset, stale-deadline, and no-op transition fixes (source_fix_commit 90f5c3d9d... remains the base)."
- abandon_root_cause_context: "Once a thread reaches blocked_no_action (SRE-side, e.g. PT24H staleness) with zero approvals/provider_operation, `cancel()` deliberately refuses (only approval_pending is cancellable) and `poll_verification()` correctly never terminalizes a provider_active=true thread. Operators therefore had no governed way to end local tracking of a safe, quiescent thread without direct execution-store repair, even though nothing was actually pending server-side."
- abandon_fix: "New `RemediationExecutionService.abandon(execution_id, requested_by=...)`: fail-closed eligibility chain requires status=running, provider=sre-agent, provider_job_id present; a FRESH `verifier.verify(record)` call (never trusts stored evidence); refuses on verifiable=False, terminal outcome (succeeded/failed/cancelled), approval_pending=True, provider_operation present, or typed active incident/action (via new shared `_sre_evidence_has_typed_activity` helper); then a new `SreAgentExecutionVerifier.read_approvals()` read-only capability lists every approval row (any status, including decided/rejected/expired) and refuses if any exist -- required because `verify()`'s composite evidence only ever surfaces a currently-pending approval, not a decided one. On success, a CAS-guarded `store.transition()` moves the record to status=failed, outcome=unknown, failure_class=operator_abandoned_without_provider_cancellation, verified_state=operator_abandoned (deliberately distinct from cancel()'s status=cancelled contract, which implies provider-side cancellation) -- preserves provider_job_id, clears scheduling via the normal transition path, and the resulting record no longer blocks a fresh same-snapshot execute (existing `_blocks_new_approval_execution`/`_needs_verification_pass` dedup logic naturally excludes this failure_class). `execution_view()` now projects `can_abandon`/`abandon_ineligibility_reason` independently of `can_cancel`, backed by a shared static `_abandon_eligibility` read-side check. New `POST /executions/{execution_id}/abandon` router endpoint mirrors `cancel_execution`'s authorization/audit/error-mapping pattern (audit event `remediation.execution_abandon_requested`, newly allow-listed in `EXPOSURE_AUDIT_EVENT_TYPES`); 7 new refusal reason codes (`execution_not_abandonable`, `execution_already_terminal`, `approval_pending`, `provider_operation_exists`, `typed_active_action_exists`, `approval_exists`, `verification_unavailable`) map to the `verify` workflow step server-side (`BLOCKER_STEP_BY_CODE`) and client-side (`BLOCKER_VOCABULARY`). API response returns `abandoned=true`, `provider_cancelled=false`, terminal status, execution ID, and preserved `provider_job_id`; refusals map to HTTP 409 with `details.reason`. UI adds a distinct `Abandon request` button + confirmation dialog (never reuses Cancel's copy) stating it only stops local tracking, does not cancel provider work, and is only offered when no provider action/approval exists; on success it refetches the workflow and `Start a new run` appears via the existing unmodified `canStartNewApprovalRun` projection."
- abandon_source_fix_commits:
  - "2b3179184 -- feat(remediation): add operator abandon recovery for quiescent SRE requests (backend/API)"
  - "e07d503cb -- feat(remediation-ui): add Abandon request self-service control (web UI)"
- abandon_source_fix_branch: "fix/unified-remediation-sre-recovery"
- abandon_source_fix_base: "90f5c3d9de8ca02a4e3f607bda6ddd3868e6f750"
- abandon_files_changed:
  - "src/intelligence/remediation/sre_agent_verifier.py -- new read_approvals() read-only capability"
  - "src/intelligence/remediation/execution_service.py -- abandon(), _abandon_eligibility(), _sre_evidence_has_typed_activity() shared helper (refactored from _sre_outcome_has_deadline_extending_activity), _record_has_typed_active_sre_evidence(), execution_view() can_abandon/abandon_ineligibility_reason projection"
  - "src/api/routers/remediation.py -- POST /executions/{execution_id}/abandon endpoint, 7 new BLOCKER_STEP_BY_CODE entries"
  - "src/intelligence/governance/audit.py -- registers remediation.execution_abandon_requested as an allowed audit event type"
  - "tests/test_sre_agent_execution_verifier.py -- 6 new read_approvals tests"
  - "tests/test_remediation_execution_abandon.py (new) -- 23 backend tests (success, all unsafe-refusal cases, race-safety, dedup, execution_view projection)"
  - "tests/test_api_remediation_execution.py -- 5 new router-level tests (mounted endpoint, success over HTTP, refusal mapped to 409, fail-closed without configured verifier, out-of-scope 404)"
  - "web/src/lib/services.ts -- can_abandon/abandon_ineligibility_reason/abandoned/provider_cancelled fields, remediationApi.abandon() client method"
  - "web/src/app/remediation/blockers.ts -- 7 new BLOCKER_VOCABULARY entries"
  - "web/src/app/remediation/page.tsx -- abandonExecution handler, RecoveryControls Abandon request button + confirmation dialog"
  - "web/src/app/remediation/page.test.tsx -- 3 new UI tests (confirm flow + required copy, hidden when ineligible, Start a new run after success)"
- abandon_verification: "TDD red-then-green throughout: 6 verifier tests, 23 abandon service/store tests, and 5 router tests were all confirmed red (missing methods/endpoint) before implementation, all green after. Full adjacent backend regression (tests/test_remediation_execution_abandon.py, _retry.py, _supersede.py, _verifier.py, test_remediation_verification_review_fixes.py, _coordinator.py, _scheduling.py, test_sre_agent_execution_verifier.py, test_remediation_execution_service.py, test_api_remediation_execution.py, test_api_remediation_router.py) = 292 passed, no regressions. ruff check and ruff format --check clean on every touched Python file (pre-existing HEAD formatting drift in unrelated code was deliberately left untouched to avoid unrelated diffs -- confirmed by diffing against HEAD before/after). Web: `vitest run src/app/remediation/page.test.tsx` = 85 passed; `eslint` clean; `tsc --noEmit` clean; `next build` succeeds. No lockfile changes. No Azure/live-data operations were performed at any point -- all verifiers and approval readers exercised in tests are in-test fakes/mocks; git worktree is clean after both commits."
- abandon_residual_risks: "(1) `read_approvals` is treated as a MANDATORY capability for abandon (fails closed with verification_unavailable if the configured verifier lacks it) -- any future SreAgentExecutionVerifier substitute wired for abandon must implement both `.verify()` and `.read_approvals()`, or abandon will always refuse for that provider. This was a deliberate fail-closed judgment call per the constraints (uncertain evidence must refuse), not an oversight. (2) The UI's post-abandon `setWorkflowRefresh` refetch relies on the real `/remediation/plans/{id}/workflow` endpoint returning the freshly-terminalized record; this is exercised by mocks in the web test but not by a live integration test against the real API route in this session. (3) Feature is implemented but NOT deployed; recovery_runbook style operational rollout steps were not authored for abandon specifically (unlike the deadline-extension fix's earlier runbook) since this is a purely additive self-service control with no existing-record migration implications."
- abandon_rebase: "Rebased the abandon feature onto current origin/main ac7ecb9b51e48eeb5ea4b5ea45ae6236e0561d8f. Upstream already contains the approved-subset and stale-timeout/no-op-dedup fixes, so their old topic commits were deduplicated. Final branch is ahead 2, behind 0, and clean."
- abandon_final_commits:
  - "67ce5e39cb04e1ce8ba72816247a8a54444a9251 -- feat(remediation): add operator abandon recovery for quiescent SRE requests"
  - "645ff2202984f609f57d0bf736ef6ba873ed11ed -- feat(remediation-ui): add Abandon request self-service control"
- abandon_final_validation: "After rebase: focused abandon/API/verifier/stale-lifecycle tests 178 passed; remediation router tests 36 passed; Ruff passed; remediation page Vitest 85 passed; ESLint passed; tsc --noEmit passed; next build succeeded. Diff from current main: 11 files, 1427 insertions, 10 deletions. No Azure or live-data mutation."
- abandon_routing_fix: "Live cycle 1 initially failed closed with HTTP 409 verification_unavailable because `_RoutingExecutionVerifier` did not delegate the concrete SRE verifier's `read_approvals()` capability. PR #265 added persisted-provider-aware delegation plus runtime regression coverage. It merged at 051342521e9ff0827df422032f0840cf5806271b and deployed as API revision aiops-dev-api--pr265-05134252-r1, digest sha256:4167a24d12737b1f5821708b55204d912b935ffdbb41dfdd9113f1cf69bac814, at 100% traffic."
- live_e2e_validation: "Passed twice with authenticated Playwright on 2026-09-21. Cycle 1: RME-B688F676E157A291, SRE thread c35d349e-09e1-4668-8cd0-658d530c2a5d, exact KB 5122874, abandon HTTP 200, persisted failed/unknown/operator_abandoned with failure_class=operator_abandoned_without_provider_cancellation and 5 stable events. Cycle 2: RME-43F1F0D2F0BA429B, SRE thread 508f7a14-d5f3-4e86-b734-a87643f61ce7, exact install_patches: 5122874, abandon HTTP 200 with provider_cancelled=false, persisted failed/unknown/operator_abandoned and 5 stable events after the scheduled verifier timestamp and a full reload. Both preserved provider thread IDs and restored Start a new run."
- live_e2e_non_blocking_gaps: "Terminal abandon payloads retain a stale future next_verification_at even though terminal status stops polling and history growth. After a full reload, the workflow breadcrumb can show Verify while the body initially shows Review impact until Verify is clicked. These are cleanup issues, not blockers for safe recovery or a new governed run."
