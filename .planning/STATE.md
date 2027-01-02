---
gsd_state_version: "1.0"
milestone: v1.0
current_plan: Phase 4 milestone target; Phase 03.7 dev work closed, release gates open
status: in_progress
stopped_at: Phase 4 context captured; offline implementation authorized after verified Git integration. Phase 3 remains human_needed for live UAT.
last_updated: "2026-12-31T13:35:39.597Z"
last_activity: 2026-12-31
last_activity_desc: "Completed quick task 260920-f9f: required-first provider startup ordering with fail-closed readiness"
state_head: 8c61cfeff6537ad3ffaf51571f720da9729a200c
progress:
  total_phases: 24
  completed_phases: 11
  total_plans: 212
  completed_plans: 167
milestone_name: milestone
current_phase_name: Domain Coverage and Operational Twin
---

# Phase 4: Domain Coverage and Operational Twin

## Current delivery checkpoint (2026-12-01)

**Milestone position:** integrated domain coverage and operational-twin
validation (Phase 4), followed by controlled pilot readiness (Phase 5).
**Engineering work at this checkpoint:** the Fabric publication/read-path prerequisite
repair referred to as Phase 03.7 in the older working branch. These are not
claims that Phase 4 or the pilot is complete.

**Phase 03.7 disposition (2026-12-27):** Dev work closed at the operator's
direction; formal release and production gates remain open. See the
[closeout record](phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-RECONCILIATION.md#dev-only-closeout-2026-12-27).
This does not advance Phase 4 or satisfy its entry gates.

**Phase 03.7/03.8 closure decision (2026-12-29):** the owner chose to keep 03.7
open. Phase 03.8 proceeds offline only (2 of 39 plans have summaries: 01 and 15;
no VERIFICATION file). Its final gate needs Phases 03.7, 11 and 13 each with an
unqualified `status: passed` verification; none has one today, and no waiver
covers the final gate. Live 03.8 steps need a separately authorized, scoped and
signed owner exception per verb and saved plan. See the 03.8 entry in `ROADMAP.md`.

**Phase 03.8 dev closure decision (2026-12-31):** close for dev with the native graph
and the Data Agent under user sign-in. The 37 unexecuted plans were replaced by slices
S1-S5 and archived; this replaces the two paragraphs above for dev slices that change no
cloud infrastructure. See [03.8 context](phases/03.8-native-fabric-iq-adoption/03.8-CONTEXT.md).

**Phase 03.8 handoff (2027-01-01):** plans 40 (native graph) and 41 (Data Agent under
user sign-in) are done and on in dev; see their summaries. Next is `03.8-42-PLAN.md`
(measure Data Agent answers, then tune), in a new session: the owner chose one session
per plan. Dev: API `aiops-dev-api--0000040` (`sha256:6b91b29a…`), web
`aiops-dev-web--0000042` (`sha256:0541e67b…`); the main checkout's tfvars digests match.

**Plan 44 added (owner, 2027-01-01):** relationships are hand-written per type and only 38 of 151 dev resources have a
recognised type; the owner requires all Azure resources. Draft in `03.8-44-PLAN.md`, to be planned and run in its own
session.

**Plan 42 state (2027-01-01): done.** The owner accepted the scores and deferred the follow-ups. Detail and limits
are in `03.8-42-SUMMARY.md`.
- Twelve frozen questions, groundedness / completeness / tool correctness (scored by the coding agent from abridged
  answers, strict rule): Copilot with Fabric IQ off 0.08 / 0.08 / 0.08; Data Agent before tuning 0.82 / 0.71 / 0.75;
  latest full run 0.97 / 0.89 / 0.97, then the `vm1` path question correct 3 of 3 after the last change.
- Four publishes to the dev Data Agent, each approved by name: relationship guidance, exposure tables, path tracing,
  path wording. Reverts `data-agent-revert-{1,3,5,7}.json` are in the plan-42 session files, not in the repo, used
  with `--restore <file> --publish` (the script has no Azure CLI sign-in mode; supply it at run time).
- Question 12's expected answer was corrected before it was asked; the owner accepted it.
- Answers take about 45 s (path questions about 70 s); the data queries are about 1 s of that.
- Rubber-duck review of scores and warnings (2027-01-01): completeness scored strictly; WR-18 and WR-19 fixed
  (`518463a71`); deferred items in `todos/pending/2027-01-01-data-agent-grounding-follow-ups.md`.
- Merged (#683, `4eacc49d5`) and deployed to dev, web only: `aiops-dev-web--0000043` (`sha256:38a2d7fe…`), healthy
  with 100% traffic; rollback `sha256:0541e67b…`. The API is unchanged. The main checkout's tfvars digest matches.
- Checked in the deployed app under the owner's sign-in: the Data Agent card is full width and linked from the section
  nav, the setting text is the final wording, and the `vm1` path question was answered correctly in 111 s (one run,
  slower than the earlier 70 s; server-side request time 109.5 s).

**Plan 43 state (2027-01-02): done.** The owner set thresholds before the run, accepted the scores, and **enabled both**
the Data Agent (passed) and the native graph (failed six of seven thresholds; owner override). Both switches are on in
dev, as before; nothing was published or deployed. Detail and limits are in `03.8-43-SUMMARY.md`.
- Next, in a new session (owner, 2027-01-02), in this order: **(1) make the Data Agent and graph model accurate;
  (2) build a semantic model of Azure resource relationships for the ontology, replacing hand-coded links (draft
  `03.8-44-PLAN.md` is the discovery input); (3) explore other Fabric features** (Fabric IQ items, Real-Time
  Intelligence and others). Start from the graph gaps. See "Scope direction" in `03.8-CONTEXT.md`. Then one session
  per plan.
- Before Phase 03.8 closes: the 2026-12-31 review-warnings and telemetry todo. Graph gaps are in
  `todos/pending/2027-01-02-native-graph-gaps.md`.

**Step 1 planned (2027-01-02):** execute `03.8-45-PLAN.md` (graph) in a new session, then `03.8-46-PLAN.md` (Data
Agent) in another; `03.8-44-PLAN.md` follows as step 2. Nothing was changed in Azure or Fabric. Main finding (read-only,
dev): the API queries a graph model that is never refreshed (subnets 4 of 10, resources 26 of 94); the publication job
refreshes a different one. Owner: no run schedule in development; Copilot chat integration later; no new code flags.

**Plan 45 state (2027-01-02): Tasks 1 to 5 done and merged (#687, `08ebec699`); Task 6 waits for the owner.** No
`03.8-45-SUMMARY.md` yet: the plan is not complete. Nothing was built, deployed or published.
- Owner-authorized at Task 2: one refresh of the queried graph (699 to 33,935 nodes). Arm `refresh_only` in
  `results-graph-v2.json` is agent-scored, not yet accepted by the owner.
- Owner decisions: the `lineage_json` fix is in this plan; the 31 unbound relationship shapes (cost links among
  them) are deferred ([todo](todos/pending/2027-01-02-native-graph-gaps.md)).
- Needs the owner's approval by name: (1) `build-and-push.sh --only api,mcp-server`, then set
  `inventory_publication_image_digest` to the new API digest in the local tfvars; (2) `deploy.sh` apply of a saved
  plan targeted at `azurerm_container_app.api`, `azurerm_container_app.mcp_server` and
  `azurerm_container_app_job.inventory_publication`, which is also the execution-hold exception for that plan; (3)
  one manual run of `aiops-dev-inventory-publication`. Also open: ask the graph questions through the deployed app
  under the owner's sign-in (recommended) or from a session with the CLI sign-in.
- Baseline read-only plan with the current images: the targeted plan changes only the API source revision and the
  job's graph settings. A full plan would also move the patch and both exposure jobs to another image and rewrite
  APIM MCP objects, so do not apply it untargeted.
- Before deploying: copy the tfvars afresh from the main checkout, set
  `AIOPS_TF_STATE_PATH=~/.aiops/terraform/dev/terraform.tfstate` and `AIOPS_ENV_FILE` to its `web/.env.local`, and
  carry new digests back. Rollback: API `sha256:6b91b29a…`, MCP server `sha256:5dc52e0a…`, job `sha256:53ffe666…`.
- After the publication: check both graph refreshes and the node counts, commit the expected facts with the run id,
  then run the 11 old and the graph-routed "tune" questions; leave "holdout" for plan 46.

For plan 42:
- "What does vm1 depend on?" answered correctly once (NIC `vm1791`) and wrongly once
  (no dependency). `vm1` is both an Azure VM and an Arc machine.
- The native graph returned relationships for `vm1791`, `aiops-dev-api`, `aiops-dev-web`,
  `aiops-dev-vnet`, `aiops-dev-kv-pe`, `aiops-dev-cae`, `aiopsdevacr7h0ih3`,
  `sre-agent-egress-nat` and `vm1_OsDisk_…`; none for `aiops-pub-dev-blob-pe`,
  `aiops-dev-validation-aks`, `aks-vnet-19182039` or `aiops-dev-vnet-bastion`. The first
  call after a capacity resume timed out.
- Needs the owner: confirm the question set, run or authorize the runs, and approve any
  change to the Data Agent item before it is published. The capacity is paused nightly;
  never resume or pause it without authorization.
- Follow-up due before the phase closes: `todos/pending/2026-12-31-fabric-iq-review-warnings-and-telemetry.md`.

**Phase 03.7 closed for dev (2026-12-31):** code review clean, verification `passed`
with a deferred verdict, completion gate passed. It does not satisfy the 03.7
prerequisite of 03.8 or 13.1 live work; release checks are carried over to Phase 5.

**Stale Exposure findings (2026-12-29):** the owner accepted UAT 11 for dev and
archived 03.7 plans 17, 18, 22, 23 and 24. 121 of 29,525 open image findings were
stale, and 1,532 reported findings were not yet published because the publication
job is parked. See the
[disposition](archive/unexecuted/03.7-17-18-22-23-24-DISPOSITION.md). 03.7 plans
14, 16 and 21 remain without summaries.

**Autonomous execution readiness (2026-12-30): not established.** Quick tasks
[261230-mom](quick/261230-mom-enforce-independent-review-receipts-for-/261230-mom-SUMMARY.md)
added review gates, and `main` now requires a pull request and passing CI (GitHub ruleset
30888597). One isolated `gsd-autonomous --only 1` trial on a made-up one-plan phase, run
with the owner's exception to the dispatch hold, stopped at its `blocking-human`
checkpoint without approving it, receipted its independent review and ended with the
phase incomplete. Two earlier launches refused to start. A retest session loaded
`gsd-quick` before editing. Open: nothing technically proves a person approved a
checkpoint; one single-phase trial does not show that a blocker stops only the affected
work. The `aiops-autoloop` dispatch hold stays.

**Closure (owner, 2026-12-30):** this work is not closed on offline results. The patch
closure fix (261230-kbu) and the cost figure fix (quick task 261230-szu) still need to be
built, deployed and tested in Azure, with the results bound to the deployed image and
revision. This records the requirement only; it authorizes no live action.

**Live result (2026-12-31):** built from `main` at `17ac116e6` and deployed to dev: the
publication job and API (`sha256:53ffe666…`, API revision `aiops-dev-api--0000033` at
100%, `0000032` kept at 0% for rollback) and the web app (`sha256:cbe84534…`). Publication
run `aiops-dev-inventory-publication-povu473` succeeded, the first since 22 December. The
rebuilt Exposure view holds the 2 pending server updates, with none extra or missing; the
cost table holds 5,196 rows to 30 December with no duplicates; the live API lists no
repeated update. Not checked: any page in a signed-in browser, and cost figures in the API
or web. Older API revisions `0000031`, `0000030` and `f-6d4aded` are deactivated.

**Publication refresh (2026-12-30, closed):** inventory is current (151 of 151
resources served) and the Exposure history is current (14 reported image findings
unpublished). The Exposure view was **not** rebuilt. The code fix that closes patch
findings which left the latest complete patch scan is done and verified offline only
([quick task 261230-kbu](quick/261230-kbu-close-patch-findings-that-left-the-lates/261230-kbu-SUMMARY.md)).
**Next:** build and deploy a publication image with it, then run publication once;
each needs owner authorization. That the two dev keys have the fixed cause is an
inference until that run. Details and other open items:
[03.7-PUBLICATION-REFRESH-2026-12-30.md](phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-PUBLICATION-REFRESH-2026-12-30.md).

**Dev deployment (2026-12-30):** dev runs API source revision `5d69dcd60` (revision
`aiops-dev-api--0000032` at 100%, three earlier revisions kept at 0%) and the
publication job image from `76e9fac02`; the web app and the other jobs run older
builds. The git-ignored Terraform variables in the operator's previous checkout are
stale and would roll this back. Earlier checks and their limits are in
[03.7-LIVE-CHECKS-2026-12-29.md](phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-LIVE-CHECKS-2026-12-29.md).
No phase was closed.

| Work item | Confirmed state | Completion condition |
|---|---|---|
| Publisher recovery | Deployed and manually run successfully: inventory, 204 broad-domain tables, shared-home Gold activation, and graph refresh completed. | Achieved for that execution, not a general scale qualification. |
| Gold hashing memory | Published to `main` as `460ebd87a`; canonical identity is unchanged and the publisher regression suite passes. | Achieved for the narrow memory fix. |
| Governance source reader | Published as `3a3a4d1c`; deployed revision `aiops-dev-api--govagg-20261201-01` serves 100%. The explicit registry root, bounded aggregate reader and managed provider resolve real aggregate/scoped HTTP 503 responses to HTTP 200. | Achieved for this reader repair; rollback revisions remain healthy. |
| Delta compatibility | Published as `85699f841`: streaming history and required-schema replay repair for pre-existing Delta 1.7 failures. The 324-test scoped selection passes on Delta 1.7.0 and 1.6.2; full main CI run `46673125734` passed. | Achieved for the demonstrated compatibility failures. |
| Inventory SQL read path | Staged integration `82b6f441f` has green full CI `46692499134`; documentation receipt `73eae4214` has green CI `46713869765`. Main SQL matches all 132 observations and page/filter metadata; main default remains off. Serving-compatible candidate `invsql-20261201-02` is healthy at 100% ingress and passes the fresh seven-path serving probe. Subscription resource pages select Fabric SQL and return the expected 131 IDs/pinned generation. Unsupported connection/business scopes and other inventory operations remain legacy; connection-only `demo` returns zero and is not a parity oracle. F8 is active after the explicitly approved resume. | Migrate and qualify remaining inventory operations/scopes, then complete scale/rollback qualification before compatibility retirement. |
| Compatibility retirement | Not complete. | Migrate remaining consumers before disabling mapping or retiring aliases; preserve domain outputs. |

**Planned follow-on phases (2026-12-03, not started):** Phase 14 Fabric-native read model (materialized lake views plus SQL endpoint
views), Phase 15 transactional state on a SQL database in Fabric, Phase 16 legacy inventory retirement and an API Fabric-access guard.
See `ROADMAP.md` and `docs/FABRIC_NATIVE_READ_MODEL_PLAN.md`. The software-groups SQL-native reader (branch
`feat/inventory-fabric-readmodel-software`, default-off setting `AIOPS_INVENTORY_SOFTWARE_READER`) is the first slice of Phase 14.

The user-owned working checkout was 998 commits behind and 66 commits
divergent from current `main` before this repair. Completed fixes are being
ported narrowly onto current `main`, not delivered by merging that checkout
or overwriting newer source. The historical phase/plan counters below have
not been recomputed and must not be presented as a current completion
percentage. Older deployment and permission claims require current behavior
evidence; they are not automatically outstanding blockers.

## Historical Phase 4 handoff

**Active Phase:** Phase 4 (Domain Coverage and Operational Twin)
**Wave:** Planning<br>
**Current Plan:** Not planned
**Status:** Ready for Phase 4 planning — Phase 03.1 is closed with 23 plans executed and Plans 19-20 accepted with explicit Phase 4 deferrals; all 25 summaries are present. Gold publication and the authenticated Exposure page are live; exact supported digest-to-workload traversal, the qualified 100k benchmark, and the canary/rollback exercise remain Phase 4 entry gates.

## Phase 13 prerequisite repair handoff (2026-10-19)

The user directed unified deployment to integrate the Ontology lane's ordered
selection-history, partial-resume and process-identity repairs. Only actual
dirty hunks were copied from its older checkout; newer native publication,
runtime and operations documentation remain intact.

Completed selections retain ordered cursor/attempt/outcome/worker/authorization
receipts in durable epoch state. The collector exports closed fields and hashes.
Resume validation requires an exact history prefix and replays from cursor zero;
aggregate attempts, revisions or worker sets cannot substitute for ordering.
Legacy epochs load without invented history. Default CLI owners are unique
hostname:UUID values; explicit overrides are passed unchanged and must not be
fixed when qualifying restart evidence.

This is implementation evidence only. Plan 20 deployed lifecycle remains FAIL
at `coordinator_retry_rotation_unavailable`; Plan 21 and Phases 03.7/03.8 remain
gated. Deployment does not close acceptance: use fresh governed fixed-template
lifecycle evidence, never backfill historical epochs. The handoff's existing
coordinator/collector target is distinct from the Insights deployment environment.
No native Fabric definition, schedule, active pointer or gate was changed.

## Completed Plans (This Session)

- **13-19** COMPLETE — Exact production API/coordinator/publisher roots, fixed coordinator-UAI fixture Jobs, isolated Fabric capabilities, immutable integrated images, zero-destroy apply, and sanitized live template/RBAC proof
- **13-18** COMPLETE — Four-root read-only API, immutable run/rollback/maintenance intake, distinct maintenance RBAC, and reconstructed API/coordinator/publisher topology
- **13-16** COMPLETE — OneLake-backed production coordinator with reauthorized command intake, fair restart-safe eligible epochs, durable reconciliation parity, hard-shadow Foundry curation, and publisher dispatch
- **13-15** COMPLETE — Exact alert coverage and credentialed shadow validation with durable sanitized evidence, zero authoritative model edges, deterministic rollback, and every pair BLOCKED/PENDING
- **13-14** COMPLETE — Proxy-locked Promptfoo/Phoenix evaluation, durable BLOCKED/PENDING snapshots, and loopback-only sanitized lifecycle trace inspection
- **13-13** COMPLETE — Scoped `/connections` ontology automation workspace with independent durable lifecycle sections, server-owned eligibility/concurrency, and fail-closed EvaluationSnapshot freshness
- **13-12** COMPLETE — Scope-first durable lifecycle, proposal, generation/publication, rollback, and EvaluationSnapshot APIs with server-owned eligibility and no API publisher authority
- **13-10** COMPLETE — Manual and scheduled durable runs share one identity-bound publisher path, with restart-safe Sync/health compatibility and no API-owned authoritative writer
- **13-09** COMPLETE — Service-enforced ETag CAS, immutable audited deterministic generations, hard shadow exclusion, five-family consumer cutover, stale-writer fencing, and rollback
- **13-08** COMPLETE — Approved pointer cutover and publisher RBAC from executed evidence; retained the proposal-only prompt-agent runtime
- **13-07** COMPLETE — Scheduled finite ontology Job, proposal-only Foundry curator, isolated Fabric state/canary workspaces, and live publisher separation evidence
- **13-06** COMPLETE — Generation resolver and five-family consumer cutover compatibility with old/new/rollback contract coverage
- **13-05** COMPLETE — Durable proposal lifecycle and hard shadow admission that excludes all model edges from authoritative candidates
- **13-04** COMPLETE — Bounded proposal-only curator and exactly four scoped read-only ontology evidence tools
- **13-02** COMPLETE — Durable run identity, CAS claims, renewable leases/fences, bounded lifecycle controls, enqueue-only Manual Sync, and finite run-once CLI
- **13-03** COMPLETE — Five-way incremental discovery, exact 50/200/40 evidence bounds, and restart-durable pending edges and batches
- **13-11** COMPLETE — Content-addressed immutable EvaluationSnapshots, CAS latest pointer, and fail-closed freshness reconstruction
- **13-01** COMPLETE — Independent Phase 10/12 evidence preflight, non-authoritative shadow/fenced-pointer tracer, and 35-scenario synthetic Wave 0 corpus
- **12-01..12-11** COMPLETE — Scope-safe topology projection, private-link/Fabric/Foundry semantics, bounded summary/detail contracts, policy refresh, truthful provenance, accessible graph/drawer/export UX, downstream compatibility, representative scale gates, and final review remediation
- **03.1-01** COMPLETE — Wave 0 deterministic Exposure fixture, explicit backend/web pending gates, 100k correctness harness, and exhaustive fail-closed Fabric SQL readiness probe
- **03.1-21** COMPLETE — Approved ontology v2 contract and production scope-first tracer through typed ontology, review-only container remediation, and Copilot parity
- **03.1-04** COMPLETE — Pinned pyodbc/ODBC Driver 18 runtime, fail-closed Fabric SQL readiness, and managed dual-key cursor rotation
- **03.1-05** COMPLETE — Frozen paged ARG outcomes, rowless sanitized failures, and shared live/persisted AUM normalization with distinct Defender provenance
- **03.1-06** COMPLETE — Fixed bounded Container Insights acquisition, exact digest/time workload deployment evidence, and versioned connection/workspace/family LKG checkpoints
- **03.1-07** COMPLETE — Atomic source-family LKG activation, isolated multi-connection completeness, and exact typed freshness thresholds
- **03.1-08** COMPLETE — Versioned immutable observations, deterministic family-safe replay, generation-qualified current state, and provider-time-only resumable backfill
- **03.1-09** COMPLETE — Generation-pinned temporal compatibility findings, provider-only nullable SLA semantics, and projection-owned runtime state with legacy rollback
- **03.1-10** COMPLETE — Versioned registry/logical-image/digest/CVE evidence, exact workload impact, honest unknown coverage, and fail-closed container target typing
- **03.1-23** COMPLETE — Durable per-item MSRC/NVD/EPSS/KEV refresh, bounded scheduled/manual trigger, and provider-call-free API reads
- **03.1-12** COMPLETE — Scoped generation-pinned Gold facts/facets/summaries/evidence, exact pre-activation reconciliation, and retained-pointer rollback
- **03.1-13** COMPLETE — Scope-first Fabric SQL queries, managed signed cursors, authenticated Exposure APIs, and the duplicate-free 100k gate
- **03.1-14** COMPLETE — Unified authenticated Exposure consumers, handoff-only container policy, and evidence-bound immutable audit
- **03.1-15** COMPLETE — Scope-safe canonical Exposure query state, typed cursor APIs, same-query LKG retention, abort/race protection, and accessible independent source states
- **03.1-16** COMPLETE — Independently recoverable Defender sections, exact allowlisted portal handoffs, weighted secure score, truthful asset labels, and review-only container governance
- **03.1-22** COMPLETE — Native Exposure navigation, lean Overview composition, six independent source states, conservative completeness, and unknown-safe metrics
- **03.1-18** COMPLETE — Low-cardinality Exposure telemetry, one-cycle Azure Monitor alerts, and generation-bound semantic shadow reconciliation
- **03.1-24** COMPLETE — Conservative shared evidence primitives, opaque cursor pagination, and governed Fluent UI risk-exception feedback
- **03.1-25** COMPLETE — Independent CVE/KB detail states, canonical origin/query/row/scroll continuity, and governed risk-exception feedback
- **03.1-19** COMPLETE WITH PHASE 4 DEFERRALS — Durable exact-generation replay published 458/458 tables and activated Gold; API revision 0000293 is ready on Consumption with zero replica restarts. The qualified 100k benchmark, exact supported digest-to-workload traversal, and live canary/rollback remain retained Phase 4 entry gates.
- **03.1-20** COMPLETE — Authenticated operator confirmed the Exposure page loads and directed Phase 03.1 closeout against Gold generation `exposure-gold-4d85d1e59c660c2636edf8ce`; no container execution capability was introduced.
- **03.6-01** COMPLETE — `execution.failure_details` authoritative on every terminal-failure transition (both `verification_timed_out` branches, `submission_unconfirmed`), plus an exhaustive regression test
- **03.6-02** COMPLETE — `plan_workflow` gains `blockers[]`/`degradation[]` arrays and an honest `verify` step status; `live_operations.py`'s two hardcoded `"current"` freshness literals replaced with real `classify_freshness()` computation
- **03.6-03** COMPLETE — Fail-safe `selectedPatchIds: string[] | null` patch-selection model (fixes CR-07 deselect-all-then-widens-to-all bug) and bounded/backoff client polling (`usePollingBackoff`, capped at 40 requests or 600000ms) with independently-testable ceilings
- **03.6-04** COMPLETE — `WorkflowBlockers`/`WorkflowDegradation` components render the full locked blocker vocabulary (with safe fallback + one-time telemetry for unrecognized codes) and degradation panel; Verify-step failure sentences read `execution.failure_details` through the locked pre-/post-submission templates with closed empty-value fallbacks
- **03.6-05** COMPLETE — `RecoveryControls` (Cancel/Retry/Supersede, each independently gated by its own server boolean), `ReconciliationSummary`, and Lineage rendering wired into `ExecutionAudit`; always-visible remaining/submitted attempts, verification deadline, and next-check facts
- **03.6-06** COMPLETE — Playwright 1.58.2 E2E infrastructure (`playwright.config.ts`, `web/e2e/remediation-workflow-safety.spec.ts`, 4 passing real-Chromium tests against a mocked backend) and the three UI-SPEC-required Manual QA backstop items genuinely performed and recorded (`03.6-MANUAL-QA.md` + evidence screenshots/ARIA snapshots)
- **03.5-01** COMPLETE — Shared evidence-sensitive `action_version_for()` helper, `ApprovalEngine.policy_version`, and durable decision-store `approver_roles`/`self_approved`/`self_approval_policy_id` facts with safe legacy defaults
- **03.5-02** COMPLETE — Distinct `approve` RBAC action/role/dependency, deliberately excluded from `operate` and vice versa
- **03.5-03** COMPLETE — Shared `requirement_satisfaction()`/`latest_decision_status()` evaluation engine (single staleness predicate) used by both the execution gate and read routes
- **03.5-04** COMPLETE — Live patch/Defender planners emit `action_version_for()`-derived versions and `ApprovalEngine.requirements()`-shaped `approval_requirements`
- **03.5-05** COMPLETE — `_check_approval_gate` enforces per-role requirement satisfaction and cross-family self-approval SoD for both patch and Defender configuration, with `PatchingService`'s own check preserved as defense in depth
- **03.5-06** COMPLETE — `record_remediation_decision` requires `approve`; `plan_workflow`/`plan_approvals` project the shared satisfaction/staleness functions plus RBAC-derived `can_approve`/`can_operate`
- **03.5-07** COMPLETE — Web Approve/Run/Verify steps render requirement satisfaction, demo self-approval disclosure, approve/operate gating, and stale-approval state
- **03.4-01** COMPLETE — Durable verification scheduling/deadline fields on the execution store, plus deep nested Azure patch-result parsing in the verifier
- **03.4-02** COMPLETE — Deadline-enforced poll_verification, selected-KB evidence reconciliation, and submission-ambiguous reconciliation, safe under concurrent callers
- **03.4-03** COMPLETE — Bounded background verification coordinator wired into API startup/shutdown, backed by the live vulnerability evidence path, with restart-recovery and browser-independence tests
- **03.3-01** COMPLETE — Provider failure classification (provider_submitted/failure_class) at the Azure patch and Defender-configuration adapter boundary
- **03.3-02** COMPLETE — Submitted-attempt counting: only proven provider submissions consume the retry budget, with conservative legacy-compatible defaults
- **03.3-03** COMPLETE — Audited POST supersede endpoint with bidirectional lineage and API/web contract projections
- **03.2-01** COMPLETE — Stable plan identity end-to-end with scope-attribute-authorized execution reads, fail-closed repository guards, and orphaned-execution diagnostics
- **03.2-02** COMPLETE — One planner/repository view per request via TTL-cached hybrid_remediation resolution
- **10-09** COMPLETE — Gold/Silver restoration, staged rollout, and disposition classification
- **10-10** COMPLETE — Direct Lake semantic model manager
- **10-11** COMPLETE — Gold-grounding Data Agent client, contract, and guardrails
- **10-12** COMPLETE — Gold-grounding specialist wiring and evaluation dataset
- **10-13** COMPLETE — Fabric medallion health and capabilities API
- **10-14** COMPLETE — Web "Fabric medallion" tab on `/connections`
- **10-15** COMPLETE — Live rollout validation and evaluation baseline

## Work Completed This Session

- Completed the live Phase 03.6 remediation E2E against Hybrid Compute `vm1`:
  equivalent plans approved without false staleness, the disconnected first
  attempt failed truthfully, the connected retry completed in Azure Update
  Manager with one patch installed and zero failed/pending patches, and the
  deployed API now projects successful retry state without leaking the earlier
  failure. Release `remediation-final-20260905-0035` is healthy on all four
  Container Apps; Terraform applied four in-place image updates with no
  additions or destructions.

- Closed Phase 03 deep-review Recommendation 5 (CR-07, WR-01–04, WR-11) — the final Phase 03 remediation-hardening recommendation. All six Phase 03.6 plans executed: (1) `execution.failure_details` made authoritative on every terminal-failure transition in `execution_service.py` (both `verification_timed_out` branches in `poll_verification`, plus `reconcile_ambiguous_submission`'s `submission_unconfirmed` branch), closing the last gap the Verify-step honesty sentences depend on, with a new exhaustive parametrized regression test (`tests/test_remediation_failure_details_authoritative.py`). (2) `plan_workflow` (`src/api/routers/remediation.py`) gained server-computed `blockers[]` (via `_collect_blockers`/`BLOCKER_STEP_BY_CODE`, synthesizing the `workflow.preview_error` row per the locked synthesis rule, excluding `already_succeeded`) and `degradation[]` (via `_collect_degradation`, reading `business_decision.source_family_status` and, defensively, `context.provider_runtime.health(refresh=False)`) arrays, plus an honest `verify` step status computed from `execution.status`/`evidence_reconciliation.status`/`remaining_attempts` (never `"complete"` for a failed/cancelled/unreconciled-succeeded/exhausted execution); `src/semantic/live_operations.py`'s two hardcoded `"freshness": "current"` literals replaced with real `classify_freshness()` computation. (3) The web patch-selection state model was retyped `string[] | null` (fixing CR-07's deselect-all-then-silently-reselects-all bug) with a locked refusal/mode-line/evidence-refresh-reconciliation interaction, and the unbounded 1500ms polling loop replaced with a bounded, deterministic backoff hook (`usePollingBackoff` in a new `web/src/app/remediation/polling.ts`) capped at 40 requests or 600000ms elapsed, both ceilings independently provable via an injectable clock. (4) New `WorkflowBlockers`/`WorkflowDegradation` components (backed by a new `web/src/app/remediation/blockers.ts` holding the locked Blocker Vocabulary table and `blockerCopy()` resolver, extracted there because a Next.js page route file cannot export arbitrary named exports) render every blocker/degradation row with safe fallback copy and one-time telemetry for unrecognized codes; the Verify step's failure sentence now reads `execution.failure_details` through the locked pre-/post-submission templates with closed empty-value fallbacks (never dangling punctuation). (5) `RecoveryControls` (Cancel/Retry/Supersede, each independently rendered from its own server boolean, never shown-disabled), `ReconciliationSummary`, and Lineage rendering wired into `ExecutionAudit`, plus always-visible remaining/submitted-attempts, verification-deadline, and next-check facts; a race-refused Supersede reuses the same shared `blockerCopy` vocabulary lookup. (6) Playwright 1.58.2 (Microsoft's official package, matching the version already trusted-installed in this environment) added as a `web` devDependency with `playwright.config.ts` and `web/e2e/remediation-workflow-safety.spec.ts` (4 tests, real Chromium, fully mocked backend via `page.route()`); the three UI-SPEC-required Manual QA backstop items (KB-list overflow, 375px responsive layout, screen-reader reading order) were genuinely performed via automated browser capture and recorded in a new `03.6-MANUAL-QA.md` with screenshot/ARIA-snapshot evidence — one honest caveat recorded: a pre-existing, out-of-phase-scope Fluent UI dev-mode banner doesn't wrap at 375px, but the Phase 03.6 blocker/degradation/recovery-control elements themselves do stack correctly (isolated element-width measurements confirm this). 6 plans, ~20 files touched across backend/frontend (4 new: `blockers.ts`, `polling.ts`, `playwright.config.ts`, `test_remediation_failure_details_authoritative.py`, plus the new `web/e2e/` directory and `03.6-MANUAL-QA.md`); full Python suite (~2500+ tests) passed cleanly; full web suite (34 files, 235 tests) passed cleanly; 4/4 Playwright E2E tests passed against real Chromium; `ruff check`, `tsc --noEmit`, and `eslint` all clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 4 (CR-04, CR-05): one evidence-sensitive approval policy now governs both patch and Defender configuration action families end-to-end. A single `action_version_for()` helper (`src/intelligence/remediation/action_version.py`) replaces three previously-divergent inline hash formulas (Fabric/catalog generator, live patch planner, live Defender-configuration planner) with one deterministic, wall-clock-blind, evidence-content-sensitive digest. `ApprovalEngine.policy_version` and `RemediationDecisionStore` schema 1.1.0 add durable `approver_roles`/`approval_policy_version` (written by `append()`) and `self_approved`/`self_approval_policy_id` (written only by the new CAS-guarded `record_self_approval()`), with safe legacy defaults for pre-existing decisions. A new `src/api/rbac.py` `approve` action/`ROLE_APPROVER` is deliberately excluded from `operate` and vice versa, closing the "approving and executing are the same permission" gap. `src/intelligence/remediation/approval_gate.py` provides one shared, pure `requirement_satisfaction()`/`latest_decision_status()` pair (single internal staleness predicate) so a two-role plan can never execute on one wrong-role decision, and the execution gate and read-side workflow route can never disagree about staleness. `RemediationExecutionService._check_approval_gate` now evaluates per-role `approval_requirements` satisfaction and enforces requester-vs-approver self-approval for BOTH families identically (previously Defender configuration had zero SoD protection at all) — `PatchingService`'s own pre-existing self-approval check remains as a working defense-in-depth backstop, sharing the same `is_self_approval()` definition. `record_remediation_decision` now requires `approve` (not `operate`) and records server-derived `approver_roles`/`approval_policy_version`; `plan_workflow`/`plan_approvals` project the shared satisfaction/staleness functions plus RBAC-derived `can_approve`/`can_operate` fields, closing a real pre-existing bug where the read-side staleness definition (snapshot-hash-only) never checked `action_version` at all. The web `/remediation` Approve/Run/Verify steps render per-row satisfied/unmet requirement badges, the locked demo self-approval disclosure (policy banner + audit badge), independent approve/operate disabled-reason text, and the five-status stale-approval line — replacing the prior raw JSON-dump paragraph. 7 plans, ~35 files touched (11 new: `action_version.py`, `approval_gate.py`, plus 9 new/extended test files), ~140 new/adjusted tests; full repo suite (2501 tests) passed cleanly; full web suite (34 files, 206 tests) passed cleanly; `ruff check` and `tsc --noEmit` both clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 3 (CR-03, WR-11): remediation verification is now a bounded, autonomous server-side lifecycle that does not depend on an open browser. `RemediationExecutionStore` gained durable `verification_deadline_at`/`next_verification_at`/`verification_attempts`/`verification_evidence`/`evidence_reconciliation` fields (schema 2.2.0, safe legacy defaults) and a `list_due_for_verification` query answering "what needs a pass right now" from disk alone. `ExecutionVerifier` now parses ARM's nested `properties.status`/patch counts/error details, so a `CompletedWithWarnings` or partial-failure result is never misread as a clean envelope-level success. `RemediationExecutionService.poll_verification` checks the deadline before ever touching the verifier — an execution can no longer stay "running" forever — and gained `reconcile_evidence` (compares a verified-succeeded patch execution's immutable selected KBs against freshly refreshed live target evidence, never reporting "clean" while KBs remain, while still preserving Azure's own provider-level success separately) and `reconcile_ambiguous_submission` (the first honest exit from a previously-permanent `submission_ambiguous` dead end: proven success, or a bounded reclassification to an ordinary retryable failure). A new `RemediationVerificationCoordinator` — plain, FastAPI/HTTP-free, dispatching purely by record shape with per-record error isolation — is wired into `src/api/app.py`'s startup/shutdown lifecycle exactly like the existing provider-refresh thread, backed by a live `hybrid_vulnerability`-sourced evidence refresher in `src/api/runtime.py`. 40 new tests added across 4 files (1 new: `tests/test_remediation_verification_scheduling.py`, `tests/test_remediation_evidence_reconciliation.py`, `tests/test_remediation_verification_coordinator.py`, plus additions to 3 existing files); targeted suite across all three plans 134 passed; full repo suite (~2425 tests) completed cleanly with zero failure markers; `ruff check` and `tsc --noEmit` both clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 2 (CR-02, WR-05): `PatchExecutionUnavailable`/`DefenderConfigurationUnavailable` now carry `provider_submitted`/`failure_class` classified at every raise site in both real Azure-calling adapters, using a single shared `classify_azure_response_failure(status_code)` helper; `RemediationExecutionStore`/`RemediationExecutionService` now count only proven-or-ambiguous provider submissions (`submitted_attempt_count`) against `MAX_EXECUTION_ATTEMPTS`, with `claim_retry`'s own CAS gate using the same function as the read-side `execution_view` projection; pre-existing execution records without the new fields read back with a conservative legacy default (provider_job_id present, or an ambiguity marker in failure text, proves submission); a new `POST /api/v1/remediation/executions/{execution_id}/supersede` route lets an operator close out an exhausted-but-non-ambiguous execution with a freshly-approved, freshly-identified replacement execution, atomically recording bidirectional `supersedes`/`superseded_by` lineage without ever mutating the old execution's audit trail; `web/src/lib/services.ts` projects every new field with no UI wiring (deferred to Phase 03.6). The exact live-evidence regression scenario (repeated submitted failures exhaust the budget → retry refused → external blocker fixed → supersede → new execution succeeds → old history provably untouched → bidirectional lineage) passes as a single automated test. 34 new/adjusted tests added across 5 files; targeted suite 180 passed, remediation-wide suite 331 passed, full repo suite completed cleanly (~2383 tests, up from 2351), `ruff check` and `tsc --noEmit` both clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 1 (CR-01, CR-06, WR-07 request-consistency half): live remediation plan identity is now derived from canonical target + subscription + governed action family only, never from mutable `missing_kbs` evidence; execution reads/retries/cancels authorize from the execution record's own immutable scope attributes instead of the originating plan's continued existence; `execute`/`retry`/`plan_eligibility` fail closed with a typed `plan_repository_unavailable` reason instead of raising `AttributeError`; a new `GET /api/v1/remediation/diagnostics/executions` route reports orphaned/legacy execution records; `hybrid_remediation` now resolves one `LiveRemediationPlanner`/`PlanRepository` per `(root, subscription-set)` key within the existing 30s TTL window shared with `hybrid_vulnerability`/`hybrid_network`.
- Fixed all 5 Critical/Warning findings from Phase 03.2's own deep code review (`03.2-REVIEW.md`): the new diagnostics route now narrows to the caller's effective operate scope instead of unconditionally serving system-wide orphaned-execution data (CR-01); `PlanRepository` gained a `threading.RLock()` around `replace_generation()`/`list()`/`get()` so the now-TTL-shared repository instance no longer races across concurrent requests (WR-01); the new runtime test isolates `AIOPS_HOME` to a unique `tmp_path` so it can no longer pollute the shared hybrid_remediation cache across tests (WR-02); the stable-identity hash now casefolds `subscription_id` so differently-cased upstream GUIDs can't mint a new `plan_id` (WR-03); the `controlled-patch-recovery` action-family literal is now a single shared `PATCH_RECOVERY_ACTION_FAMILY` constant in `action_catalog.py` referenced by all four call sites (WR-04). 3 new/adjusted tests added; targeted suite 114 passed, full repo suite 2351 passed, `ruff check` clean on all touched files. No commits made (working-tree-only fix pass).
- Live Fabric lakehouse reconciliation confirmed 444 tables present, 0 present-unknown tables, 13 code-declared missing tables, and 0 undispositioned expected-missing tables.
- Runtime Fabric capacity metadata and Reader access were added so `/api/v1/fabric-medallion/capabilities` reports the real `aiopsdevcapg6ludc` capacity as healthy.
- Medallion API fallback reads now use live Delta metadata tables when connection-generation JSON metadata is empty.
- API-triggered refresh now uses the resolved combined generation and remote filesystem handoff for OneLake-backed snapshots.
- Fabric sync publishes `metadata_source_status` from actual table datasets before slower ontology/catalog steps, making live Bronze/Silver layer status visible even when refresh streams time out.
- API readiness now depends only on core semantic providers; optional provider failures remain visible without preventing Container Apps routing.
- Deployed image `fix-ontology-sync-publish-20260902-024618` is active and healthy for API/web/MCP services.
- `.planning/eval/gold-grounding-baseline.json` now contains a real 23-case live baseline: 0 errors, 0 timeouts, routing rate 0.87, groundedness mean 0.283, tool correctness mean 1.0.
- Deployed `/connections` Fabric medallion web gate was approved by the user.

## Technical Notes

- **Medallion data:** Live layer counts are Bronze 18/18 healthy, Silver 21/21 healthy, Gold 0/0; the absence of Gold rows is explicit and evidence-backed, not a silent metadata failure.
- **Capabilities:** Capacity is healthy/F4; lineage has 358 dataset entries; semantic readiness remains `deployment-blocked`; Data Agent readiness remains `unknown` until `FABRIC_GOLD_GROUNDING_AGENT_ID` and `FABRIC_DELEGATED_TOKEN` are configured.
- **Evaluation baseline:** The baseline intentionally records degraded narration/Data Agent behavior rather than fabricating a pass.
- **Operational recovery:** Long synchronous inventory refresh can still exceed HTTP stream timeouts; the Phase 10 fix ensures medallion source-status rows publish early and API readiness remains routable.
- **Scope preservation:** Existing unrelated Phase 3/remediation working-tree changes were preserved and not reverted.
- **Remediation schema:** `RemediationExecutionStore._SCHEMA_VERSION` is now `2.2.0` (verification scheduling/deadline/evidence-reconciliation fields); `RemediationDecisionStore._SCHEMA_VERSION` is now `1.1.0` (approver_roles/approval_policy_version/self_approved/self_approval_policy_id); legacy pre-bump records are read back with conservative defaults, never migrated in place.
- **Autonomous verification:** A background `RemediationVerificationCoordinator` thread now runs alongside the provider-refresh thread inside the API process, driving every due execution to a terminal outcome independent of any browser session.
- **Approval governance:** `_check_approval_gate`'s per-role/self-approval checks use a documented interim simplification for `current_snapshot_hash`/`policy_version` (empty/decision-sourced respectively, since the gate cannot yet independently reach a fresh preview snapshot or the originating `ApprovalEngine.policy_version` without new plumbing) — a named follow-up for a future phase to thread the real values through.
- **Role vocabulary:** `approval_requirements` rows carry organizational-policy role names (e.g. "Change Manager", "Stage Gate Approver") from `ApprovalEngine` policies, while `approver_roles` recorded via the API route are RBAC capacity names (`approver`/`admin`). A decision only satisfies a requirement row when its `approver_roles` literally contains that row's role (casefolded) — for deployments whose `ApprovalEngine` policies use RBAC-shaped role names this matches directly; for richer organizational role catalogs, satisfying a requirement currently requires a decision explicitly recorded with matching role strings (as the live-planner default single-policy engines do). Documented as a known limitation for a future phase to potentially bridge with a directory-backed role-claim model.

## Next Steps

1. Phase 03.6 is complete — this was the final remediation-hardening phase (per 03.6-CONTEXT.md's "Deferred Ideas: None"). Plan and execute the next roadmap phase (Phase 11: Cross-Page Operations Copilot Orchestration, or Phase 12: Network Topology Integrity and Scale — both already researched/planned this session per commits above).
2. Configure Fabric Gold-grounding Data Agent credentials if full narrated Gold grounding is required.
3. Optional follow-up (noted, not blocking): the pre-existing Fluent UI "Development mode" `MessageBarBody` banner does not wrap at narrow (375px) viewports, causing whole-page horizontal overflow unrelated to any Phase 03.6 component — see `03.6-MANUAL-QA.md` item 2's caveat.

### Quick Tasks Completed

| # | Description | Date | Commit | Status | Directory |
|---|-------------|------|--------|--------|-----------|
| 260903-rkn | Add detailed sync progress reporting for Fabric table writes, including written count out of total and useful in-progress status when a sync remains active | 2026-09-03 | ca708add |  | [260903-rkn-add-detailed-sync-progress-reporting-for](./quick/260903-rkn-add-detailed-sync-progress-reporting-for/) |
| 260909-032 | Add stage-level progress logging and bounded heartbeats to long-running activation and Fabric publication | 2026-09-09 | f34fde19b | Verified | [260909-032-add-stage-level-progress-logging-and-bou](./quick/260909-032-add-stage-level-progress-logging-and-bou/) |
| 260910-f2h | Persist combined activation snapshots in OneLake and replay one exact generation without upstream discovery | 2026-09-10 | 89fcb0102 | Verified | [260910-f2h-persist-combined-activation-snapshots-in](./quick/260910-f2h-persist-combined-activation-snapshots-in/) |
| 260920-cvi | Load the resource-health page before live metrics by fetching each resource card health asynchronously with bounded concurrency and isolated loading/error states | 2026-09-20 | 01860673 | Verified | [260920-cvi-load-the-resource-health-page-before-liv](./quick/260920-cvi-load-the-resource-health-page-before-liv/) |
| 260920-f9f | Prioritize scheduled required providers before optional providers in ProviderRuntime startup refresh while preserving stable order, with readiness fail-closed tests and focused validation | 2026-09-20 | 4b4e95cb | Verified | [260920-f9f-prioritize-scheduled-required-providers-](./quick/260920-f9f-prioritize-scheduled-required-providers-/) |
| 261223-lh8 | Implemented preview-bound single-operator remediation with durable rationale and an offline evidence-review package; visual review and live verification remain pending. | 2026-12-23 | 353c458fa | Needs Review | [261223-lh8-implement-single-operator-remediation-wi](./quick/261223-lh8-implement-single-operator-remediation-wi/) |
| 261230-kbu | Close patch findings that left the latest complete patch scan in the Exposure projection (offline; live publication pending owner authorization) | 2026-12-30 | 53e235fa7 | Needs Review | [261230-kbu-close-patch-findings-that-left-the-lates](./quick/261230-kbu-close-patch-findings-that-left-the-lates/) |
| 261230-mom | Require a receipted independent review before a quick task is listed (offline) | 2026-12-30 | 2e51c8bbe | Verified | [261230-mom-enforce-independent-review-receipts-for-](./quick/261230-mom-enforce-independent-review-receipts-for-/) |
| 261230-szu | Stop dropping cost figures on inventory publication (offline; not run live) | 2026-12-30 | 2054760bb | Needs Review | [261230-szu-fix-cost-figures-dropped-on-inventory-pu](./quick/261230-szu-fix-cost-figures-dropped-on-inventory-pu/) |
| 261231-c12 | Run the backend CI suite in twelve shards and fix an expired web test date | 2026-12-31 | 0f3281012 | Needs Review | [261231-c12-speed-up-backend-ci](./quick/261231-c12-speed-up-backend-ci/) |
| 261231-m4t | Run the two Exposure memory tests in their own backend CI matrix entry | 2026-12-31 | 8309b16f0 | Needs Review | [261231-m4t-run-memory-tests-in-own-ci-entry](./quick/261231-m4t-run-memory-tests-in-own-ci-entry/) |
| 261231-oue | Require graphify commands in project policy, enable GSD graphify, keep the index local | 2026-12-31 | 194ede355 | complete | [261231-oue-graphify-knowledge-graph-policy-and-loca](./quick/261231-oue-graphify-knowledge-graph-policy-and-loca/) |
| 261231-mlc | Fabric IQ switches moved to Settings, with out-of-scope graph rows (CR-02) and MCP loop blocking (WR-06) fixed | 2026-12-31 | 696186d6c | — | [261231-mlc-fabric-iq-settings-switches-with-cr-02-a](./quick/261231-mlc-fabric-iq-settings-switches-with-cr-02-a/) |
| 261231-p7c | Record product and design context and require the impeccable skill for UI work | 2026-12-31 | f8cbc981f | complete | [261231-p7c-impeccable-ui-design-policy](./quick/261231-p7c-impeccable-ui-design-policy/) |
| 13 | Say on the Settings page that Data Agent grounding is not working yet | 2026-12-31 | bc3592b9c | — | — |
| 261231-q9r | Copilot answers keyed questions, uses the graph for inventory resources, and the projection fallback looks up the subject | 2026-12-31 | 9961ef68d | complete | [261231-q9r-copilot-answers-and-uses-the-graph-fabri](./quick/261231-q9r-copilot-answers-and-uses-the-graph-fabri/) |
| 261231-qvm | Narrow pull request CI to what changed and add build-and-push --only | 2026-12-31 | 8c61cfeff | — | [261231-qvm-change-based-ci-runs-and-a-selective-ima](./quick/261231-qvm-change-based-ci-runs-and-a-selective-ima/) |

Last activity: 2026-12-31 - Completed quick task 261231-mlc: Fabric IQ switches moved to Settings, CR-02 and WR-06 fixed (offline; not deployed)

## Performance Metrics

| Plan | Duration | Tasks | Files |
|------|----------|-------|-------|
| Phase 10 P09 | 30min | 3 tasks | 4 files |
| Phase 10 P10 | 4min | 3 tasks | 2 files |
| Phase 10 P11 | 4min | 3 tasks | 5 files |
| Phase 10 P12 | 7min | 4 tasks | 5 files |
| Phase 10 P13 | 9min | 3 tasks | 3 files |
| Phase 10 P14 | 12min | 3 tasks | 6 files |
| Phase 10 P15 | live validation | 3 tasks | 10+ files |
| Phase 03.3 P01 | ~35min | 3 tasks | 5 files |
| Phase 03.3 P02 | ~25min | 3 tasks | 4 files |
| Phase 03.3 P03 | ~40min | 3 tasks | 7 files |
| Phase 03.4 P01 | ~30min | 3 tasks | 4 files |
| Phase 03.4 P02 | ~50min | 3 tasks | 4 files |
| Phase 03.4 P03 | ~35min | 3 tasks | 5 files |
| Phase 03.1 P01 | 9min | 3 tasks | 10 files |
| Phase 03.1 P21 | 19min | 3 tasks | 12 files |
| Phase 03.1 P04 | 3min | 3 tasks | 11 files |
| Phase 03.1 P05 | 16min | 2 tasks | 12 files |
| Phase 03.1 P06 | 15 min | 3 tasks | 8 files |
| Phase 03.1 P07 | 18 min | 3 tasks | 9 files |
| Phase 03.1 P08 | 17min | 3 tasks | 10 files |
| Phase 03.1 P09 | 101m | 2 tasks | 6 files |
| Phase 03.1 P10 | 19min | 3 tasks | 9 files |
| Phase 03.1 P11 | 1h 57m | 2 tasks | 7 files |
| Phase 03.1 P23 | 28min | 2 tasks | 14 files |
| Phase 03.1 P12 | 31min | 2 tasks | 6 files |
| Phase 03.1 P13 | 26 min | 3 tasks | 9 files |
| Phase 13 P01 | 18min | 2 tasks | 6 files |
| Phase 13 P02 | 9min | 2 tasks | 10 files |
| Phase 13 P03 | 7min | 2 tasks | 8 files |
| Phase 13 P11 | 7min | 2 tasks | 3 files |
| Phase 13 P15 | 38min | 2 tasks | 17 files |
| Phase 03.1 P14 | 41 min | 3 tasks | 17 files |
| Phase 03.1 P18 | 22min | 3 tasks | 10 files |
| Phase 03.1 P24 | 10 min | 3 tasks | 9 files |
| Phase 03.1 P15 | 18 min | 2 tasks | 10 files |
| Phase 03.1 P16 | 15min | 2 tasks | 7 files |
| Phase 03.1 P17 | 41 min | 2 tasks | 9 files |
| Phase 03.1 P22 | 10min | 2 tasks | 9 files |
| Phase 03.1 P25 | 25 min | 3 tasks | 13 files |
| Phase 13 P16 | 15min | 3 tasks | 9 files |
| Phase 13 P17 | 16min | 3 tasks | 9 files |
| Phase 13 P18 | 12min | 3 tasks | 12 files |
| Phase 13 P19 | 2h10m | 3 tasks | 14 files |

## Decisions

- [Quick 260910-f2h]: Preserve semantic contentHash for change detection; require separate canonical full-content artifact and manifest integrityHash values for exact activation replay.
- [Quick 260910-f2h]: Remote DatasetStore generations are retained until a separately governed retention operation exists; only local test/development roots retain automatic three-generation cleanup.
- [Phase 03]: Only approved controlled-patch-recovery decisions carry an execution snapshot; non-approved decisions carry none.
- [Phase 03]: Execution validates snapshot integrity and availability but never widens the approved patch selection.
- [Phase 03]: The public patching router is read-only; mutations route only through approved remediation execution.
- [Phase 03]: The durable pre-submit claim is the idempotency boundary because supported Azure patch operations expose no idempotency token.
- [Phase 03]: Only failed or cancelled records may append a retry attempt; execute returns the permanent matching execution identity.
- [Phase 03]: Provider work is never reported cancelled without a proven provider cancellation API.
- [Phase 03]: The browser treats server-projected execution, retry, and cancellation eligibility as authoritative.
- [Phase 03]: Approval is bound to the current preview hash and stale previews require explicit review.
- [Phase 03]: Patch inventory is read-only and hands context into governed remediation.
- [Phase 03.4]: A verification deadline produces an explicit terminal unknown/verification_timed_out outcome, never indefinite running, before the verifier is ever consulted.
- [Phase 03.4]: Evidence reconciliation never overwrites Azure's own provider-level success; it records a separate reconciled_clean/reconciled_incomplete/unreconciled fact alongside it.
- [Phase 03.4]: A submission-ambiguous failure is retry/supersede-refused only until proven success or its own bounded reconciliation deadline passes, never permanently.
- [Phase 03.4]: The background verification coordinator's own execution service is constructed with no plan repository or patching service, so it can structurally only observe/reconcile durable records, never execute/retry/supersede a plan.
- [Phase 10]: Treat LeaseAlreadyPresent as stale ingestion lock and auto-break/reacquire once in OneLake sync lock to unblock staged MED-02 rollouts safely.
- [Phase 10]: Backfill MED-02 expected-missing table dispositions in publication manifest as dormant so validator distinguishes explicit lifecycle gaps from unknown omissions.
- [Phase 10]: MED-05 semantic model deployment now uses deterministic code-authored definitions and explicit deployment-blocked reason mapping for documented Fabric semantic-model errors.
- [Phase 10]: Gold grounding retrieval now fails closed via GoldGroundingUnavailable and caller degradation instead of fabricated evidence.
- [Phase 10]: Gold-grounding contract enforces citation presence and `/subscriptions/` ARM resource-id shape at model-construction time.
- [Phase 10]: Gold grounding telemetry records only low-cardinality degraded attributes with 40-char reason truncation.
- [Phase 10]: Gold-grounding evidence remains a qualifying layer in the existing narration context; no second prompt/orchestrator path was introduced.
- [Phase 10]: Inventory read-port is authoritative for identity/lifecycle; citation conflicts are surfaced explicitly and counted per citation.
- [Phase 10]: Gold-grounding baseline artifact is committed as an empty scaffold and populated only by live scheduled evaluation runs.
- [Phase 10]: Fabric medallion visibility stays inside the existing Data & Integrations page, with independent section degradation and distinct healthy-empty/unavailable copy.
- [Phase 10]: Fabric medallion router remains GET-only and exposes data-access roles as read-only summaries.
- [Phase 10]: Capabilities response includes both internal lineage summaries and native Fabric lineage deep links.
- [Phase 10]: Semantic readiness defaults to deployment-blocked when no durable deployment result is recorded.
- [Phase 10]: Live medallion API falls back to Delta metadata tables when JSON generation metadata is empty.
- [Phase 10]: Source-status rows publish early from actual table datasets so medallion layer health remains observable during long refreshes.
- [Phase 10]: Container Apps readiness is gated on core semantic providers only; optional provider failures are surfaced in health without blocking routing.
- [Phase 03.3]: Provider work only ever consumes the Azure submission retry budget when it is proven (or ambiguously) submitted; validation/authorization/target-precondition refusals never consume it.
- [Phase 03.3]: Failure classification uses a closed, machine-readable six-value vocabulary (provider_authorization, target_precondition, provider_transient, provider_rejected, submission_ambiguous, internal_validation), keyed identically across the patch and Defender-configuration adapters via one shared classifier.
- [Phase 03.3]: A transport failure during the mutating call always fails closed as submission-ambiguous, since the request may already have crossed the mutation boundary before the transport failed.
- [Phase 03.3]: Pre-existing execution records without the new fields read back with a conservative legacy default (provider_job_id present, or an ambiguity marker in stored failure text, proves submission; otherwise pre-submission).
- [Phase 03.3]: Supersession is explicit, authorized, and audited; it never mutates or deletes the old execution's history, requires a fresh currently-approved plan snapshot and re-run eligibility, and records bidirectional immutable lineage plus an operator-supplied bounded reason.
- [Phase 03.3]: Supersede is refused for active executions or submission-ambiguous attempts that could still be running against the provider.
- [Phase 03.5]: One shared `action_version_for()` helper is used by the Fabric/catalog, live patch, and live Defender-configuration planners; it never reads wall-clock time and is sensitive to evidence citation content and action-family scope only.
- [Phase 03.5]: `approve` and `operate` are distinct RBAC actions; `ROLE_OPERATOR` does not satisfy `approve` and `ROLE_APPROVER` does not satisfy `operate` (only `admin` satisfies both).
- [Phase 03.5]: A plan's `approval_requirements` rows are independently evaluated per role; one decision can never satisfy two distinct required roles.
- [Phase 03.5]: Requester-vs-approver self-approval is refused by the shared execution gate for both patch and Defender-configuration families identically, unless `allow_self_approval()` is explicitly enabled; `PatchingService`'s own pre-existing check remains as a working defense-in-depth backstop sharing the same `is_self_approval()` definition.
- [Phase 03.5]: An allowed self-approval is durably recorded on the decision (`self_approved`/`self_approval_policy_id`) exactly once via a CAS-guarded `record_self_approval()`, never inferred at read time.
- [Phase 03.5]: `requirement_satisfaction()`/`latest_decision_status()` share one internal staleness predicate so the execution gate and the read-side workflow route can never compute a different stale/current answer for the same inputs.
- [Phase 03.5]: `can_approve`/`can_operate` are computed server-side from RBAC and rendered as informational, non-authoritative signals; the real enforcement stays in the route-level RBAC dependency and the execution-service gate.
- [Phase 03.5]: `approval_requirements` role names are organizational-policy strings (e.g. "Change Manager") while API-recorded `approver_roles` are RBAC capacity names (`approver`/`admin`); a decision satisfies a requirement row only on literal (casefolded) match — documented as a known limitation for richer organizational-role catalogs pending a future directory-backed role-claim model.
- [Phase 03.1]: Accepted the version 2 typed-image ontology contract; future identity changes require additive versioning, retained-generation migration/backfill, dual-reader compatibility, relationship regeneration, and active-generation pointer rollback. — The user explicitly selected accept-ontology-contract before the first ontology publication.
- [Phase 03.1]: Keep pyodbc in a dedicated pinned fabric-sql extra while installing Microsoft ODBC Driver 18 only in the production runtime image. — Local and test installs remain optional while the deployed adapter is reproducible.
- [Phase 03.1]: Production Exposure fails closed on any Fabric SQL prerequisite; Delta remains available only when Exposure is disabled or explicit rollback mode is selected. — Production cannot silently switch to an unbounded or uncertified adapter.
- [Phase 03.1]: Cursor key material stays in Key Vault and mode-0600 temporary files; Container Apps receives managed-identity references and non-secret active/previous kids. — Rotation and rollback preserve overlap without placing secret values in source, logs, Terraform, or artifacts.
- [Phase 03.1]: Use separate frozen AcquisitionSuccess and AcquisitionFailure types so failures have no rows and cannot cross normalization.
- [Phase 03.1]: Keep QuerySpec provider-table metadata separate from semantic source-family provenance.
- [Phase 03.1]: Fail legacy ingestion closed on typed acquisition failure until Plan 03.1-07 adds partition LKG carry-forward.
- [Phase 03.1]: Preserve provider KB and status values while carrying canonical values separately.
- [Phase 03.1]: Accepted the additive versioned connection/workspace/family checkpoint key and exact immutable digest deployment identity; later identity changes require migration/backfill, dual-reader compatibility, and generation-pointer rollback. — Prevents retained workload evidence from being reinterpreted by code rollback alone.
- [Phase 03.1]: Persist deployments only for exact Defender-authoritative sha256 and observation-time matches; repository/tag-only, malformed, stale, conflicting, or unavailable evidence remains typed unknown. — Prevents spoofed runtime impact and preserves the Phase 4 evidence gate.
- [Phase 03.1]: A failed workload source family may carry only an already-proven deployment LKG with its original effective generation; stale component evidence cannot synthesize a new deployment. — Keeps connection/workspace/family failure isolation from manufacturing domain facts.
- [Phase 03.1]: Key source partitions by normalized connection, semantic family, and authorized scope; activate only after staged row/status validation. — Prevents failed or invalid attempts from false-clearing another partition or changing the active generation.
- [Phase 03.1]: Treat mixed live connections as partial with explicit represented/expected counts, reserving unavailable for zero usable connections. — Preserves authorized healthy results without overstating tenant completeness.
- [Phase 03.1]: Use five canonical freshness families with inclusive exact thresholds and explicit applied-policy metadata. — Makes stale decisions deterministic and auditable per source family.
- [Phase 03.1]: Accepted the v1 immutable Exposure observation/current identity and deterministic provider-time precedence contract; future changes require additive migration/backfill, dual-reader compatibility, and generation-pointer rollback.
- [Phase 03.1]: Keep AUM and Defender active evidence family-specific, preserve first-ever provider-time detection, and leave unknown historical detection null rather than substituting ingestion or publication time.
- [Phase 03.1]: Null or non-provider first detection remains indeterminate; publication and ingestion timestamps never substitute for SLA age.
- [Phase 03.1]: Enabled temporal serving treats generation-pinned gold_exposure_current as the sole active-state authority while retaining explicit legacy rollback.
- [Phase 03.1]: Phase 03.2-03.6 remediation cache, stores, observed-target reconciliation, and no-planner/no-patching coordinator contracts remain unchanged.
- [Phase 03.1]: Accepted the additive versioned container contract: registry, logical image, immutable digest, per-CVE observation, and exact workload deployment identities require backfill, dual readers, ontology regeneration, and generation-pointer rollback for future changes.
- [Phase 03.1]: Treat registry-plus-repository as logical image identity and canonical sha256 as digest identity; tags are mutable aliases only.
- [Phase 03.1]: Use only exact observed digest deployments for container impact; unavailable evidence remains explicit unknown and never fabricates deployment or service context.
- [Phase 03.1]: Container findings retain target_kind=container_image and server_patch_eligible=false.
- [Phase 03.1]: Plan 03.1-11 keeps ontology vocabulary v2 and derives typed identities from scoped durable Fabric keys while retaining exact source rows for reverse mapping.
- [Phase 03.1]: Container CVE traversal requires exact typed observation-digest-deployment evidence plus complete non-carried-forward checkpoints; unknown evidence is excluded with reason counts.
- [Phase 03.1]: Failed ontology definition updates restore and verify the prior active definition unless the requested update is already observably active.
- [Phase 03.1]: Plan 03.1-23: Exposure API joins only worker-owned durable enrichment records; environment CVE routes perform no live enrichment lookup.
- [Phase 03.1]: Plan 03.1-23: Scheduled enrichment reuses the API image and app managed identity as an additive Container Apps Job, preserving Phase 11 activation and rollback resources.
- [Phase 03.1]: Plan 03.1-12: Gold fact identity includes connection/scope, target, weakness, source family, state, and generation while scope identity remains generation-independent.
- [Phase 03.1]: Plan 03.1-12: Secure score is sum(current)/sum(max)*100 over authorized subscription scopes; unknown deployment impact remains excluded from represented counts.
- [Phase 03.1]: Plan 03.1-12: Only validated Plan 23 durable enrichment enters Gold; malformed items are isolated and no provider calls occur in projection or publication.
- [Phase 03.1]: Plan 03.1-12: Exact reconciliation gates a CAS-readable generation pointer; retained generation rows support pointer-only rollback.
- [Phase 03.1]: Exposure authorization is resolved server-side and must exactly match the authenticated principal and effective request scope before SQL compilation.
- [Phase 03.1]: Exposure cursors use canonical HMAC-SHA256 payloads with a 15-minute TTL and managed previous-key verification limited to the 30-minute overlap.
- [Phase 03.1]: The deterministic SQL-contract benchmark remains distinct from live Fabric certification; the live canary requires readiness and explicit benchmark scope.
- [Phase 13]: Dependency authorization requires roadmap, requirements, complete summaries, Nyquist validation, and passed verification; STATE.md alone is never sufficient.
- [Phase 13]: Wave 0 remains test-only and non-authoritative; reviewed model edges are excluded in shadow mode and pointer changes require fresh fences.
- [Phase 13]: Phase 13 state and RBAC targets must be explicit or come from canonical Terraform state; production Fabric connection IDs are never shadow-state defaults.
- [Phase 13]: A passing shadow gate deliberately leaves every predicate/type pair BLOCKED/PENDING until 30 consecutive days and 200 expert-adjudicated eligible proposals are durably proven.
- [Phase 13]: Credentialed evidence reports retain only statuses, bounded counts, timestamps, hashes, and closed reason codes; raw IDs, prompts, scope values, credentials, and errors are excluded.
- [Phase 13]: Initial OneLake documents use guarded DFS create/append/flush; subsequent mutable pointers retain ETag conditional replacement.
- [Phase 03.1]: Use a nested versioned Exposure semantic contract while retaining legacy response aliases during shadow rollout.
- [Phase 03.1]: Derive Fabric SQL tenant and connection authorization only from authenticated principal scope and active connection metadata.
- [Phase 03.1]: Container findings may create only evidence-qualified non-executable review handoffs or no_safe_action outcomes.
- [Phase 03.1]: Sensitive Exposure transitions must append an immutable evidence-bound audit event before acceptance.
- [Phase 03.1]: Plan 03.1-18: Exposure metrics accept only finite low-cardinality dimensions and values; scoped identities, queries, cursors, vulnerability IDs, URLs, and raw errors are rejected rather than hashed.
- [Phase 03.1]: Plan 03.1-18: Shadow comparison is symmetric and generation-bound; default cutover tolerance is zero, with only explicitly documented time-varying enrichment changes treated as expected.
- [Phase 03.1]: Plan 03.1-18: Exposure alerts use exactly one configurable ingestion-cycle window, evaluate no slower than ingestion, and fire after one failing period.
- [Phase 03.1]: Only explicit complete/current PageHeader evidence renders a live signal; omitted evidence makes no live claim.
- [Phase 03.1]: Cursor tokens remain parent-owned; TablePagination receives only exact server facts and validated history availability.
- [Phase 03.1]: Risk exception mutations pass the full existing remediation governance objects through unchanged.
- [Phase 03.1]: Missing per-item revoke outcomes are treated as not attempted and remain selected for retry.
- [Phase 03.1]: URL scope remains observational and may only narrow the current authorized browser scope. — This prevents forged or stale deep links from broadening Exposure API authority.
- [Phase 03.1]: Exposure request identity is separate from its LKG retention boundary. — Cursor moves retain current rows while scope, filter, sort, page-size, or generation changes clear them immediately.
- [Phase 03.1]: Healthy-empty requires explicit successful source evidence. — Unknown zero-row responses must remain unavailable instead of becoming false proof of no exposure.
- [Phase 03.1]: Plan 03.1-16: Never construct Azure portal destinations in the browser; validate complete backend-issued URLs against closed action, route, and authorized ARM identity rules.
- [Phase 03.1]: Plan 03.1-16: Pair each independent Defender row source with the canonical URL-scoped Exposure overview contract for shared generation, freshness, completeness, and evidence.
- [Phase 03.1]: Plan 03.1-16: Reject container eligible outcomes in the browser; only review_handoff and no_safe_action are valid container governance states.
- [Phase 03.1]: Plan 03.1-16: Compute aggregate secure score from summed current and maximum points across authorized subscriptions.
- [Phase 03.1]: Patch priority and inventory views use the common server-backed Exposure query and opaque cursor contract instead of legacy client aggregates.
- [Phase 03.1]: Exposure return URLs are restricted to canonical internal Exposure paths and revalidated against the current authorized scope.
- [Phase 03.1]: Container findings remain non-executable: only explicit review_handoff or no_safe_action server outcomes are rendered, and handoff responses must confirm no execution transition.
- [Phase 03.1]: Existing governed server execution is revalidated immediately before execute while can_operate, approval, snapshot, polling, recovery, reconciliation, and lineage contracts remain authoritative.
- [Phase 03.1]: Plan 03.1-22: Only exact canonical Defender/Patch paths may select a detail parent; invalid or absent origins fall back to Patch priorities.
- [Phase 03.1]: Plan 03.1-22: Each Overview source owns an independent common-contract and source request so failures and retries cannot gate healthy siblings.
- [Phase 03.1]: Plan 03.1-22: Common completeness owns trust and connection coverage while source envelopes own loaded and total item counts.
- [Phase 03.1]: Plan 03.1-22: Whole-page unavailability appears only when all six authorized sections are unavailable.
- [Phase 03.1]: Keep existing CVE and KB [id] routes; exact internal origin allowlisting and authorized query parsing govern every detail return. — Prevents open redirects and URL-based scope widening while preserving collection context.
- [Phase 03.1]: Use canonical Exposure item pages for detail finding totals and durable enrichment source records for local NVD, EPSS, KEV, and MSRC trust states. — Keeps pagination and completeness server-owned while allowing enrichment sections to fail independently.
- [Phase 03.1]: Treat absent durable enrichment status as unavailable rather than rendering compatibility defaults as observed zero. — Avoids false healthy or zero claims when a feed has no proven result.
- [Phase 03.1]: Use authenticated session identity in the shared risk dialog and expose revoke only when the server projects can_revoke. — Keeps attribution and transition authority out of browser-entered fields.
- [Phase 13]: Coordinator authority uses only explicit distinct connection, command, state, and dispatch roots; publication authority is structurally absent.
- [Phase 13]: Eligible-set membership is immutable within an epoch and advances by durable round-robin cursor across retries, duplicates, and exclusions.
- [Phase 13]: Reconciliation watermarks advance only after durable dispatch; full reconstruction is authoritative when parity detects drift.
- [Phase 13]: Plan 13-17: Fabric materialization completes before publisher pointer CAS, with five-family staged and post-CAS checks.
- [Phase 13]: Plan 13-17: rollback intake is reauthorized under publisher identity and post-check failures restore the predecessor under a newer fence.
- [Phase 13]: Plan 13-17: publisher Fabric auth always replaces shared YAML identity with AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID.
- [Phase 13]: API ontology authority is limited to four explicit roots: connection read, state read, publication read, and command create/read/status; dispatch and publisher capabilities remain absent.
- [Phase 13]: Ontology maintenance is a non-inherited grant; only the coordinator may reauthorize the command and CAS the reconciliation cadence.
- [Phase 13]: Validation changes only the coordinator environment and ConnectionRegistry root; fixed fixture Jobs reuse the coordinator UAI without runtime Job-start grants.

## Session

**Last session:** 2026-12-22T08:06:03.447Z
**Stopped at:** Phase 4 context captured; offline implementation authorized after verified Git integration. Phase 3 remains human_needed for live UAT.
**Resume file:** .planning/phases/04-domain-coverage-and-operational-twin/04-CONTEXT.md

## Accumulated Context

### Roadmap Evolution

- Phase 17 added: Persona-Based Workbench (owner, 2026-12-31: persona support is not built yet)
- Phase 13 added: Autonomous Ontology Discovery and Fabric Synchronization
- Phase 12 added: Network Topology Integrity and Scale
- Phase 11 added: Cross-Page Operations Copilot Orchestration and Specialist Parity
- Phase 03.1 inserted after Phase 3: Exposure Reliability and Scale (URGENT)
- Phase 03.2 inserted after Phase 3: Durable Remediation Identity and Audit Continuity (URGENT)
- Phase 03.3 inserted after Phase 3: Recoverable Remediation Attempts and Supersession (URGENT)
- Phase 03.4 inserted after Phase 3: Autonomous Remediation Verification and Evidence Reconciliation (URGENT)
- Phase 03.5 inserted after Phase 3: Unified Remediation Approval Governance (URGENT)
- Phase 03.6 inserted after Phase 3: Remediation Workflow Safety and Operator Guidance (URGENT)

### Blockers

- Phase 4 entry gate: exact supported Defender digest to Container Insights workload round trip is unavailable. The qualified 100k benchmark and canary/rollback exercise remain coupled closeout evidence for that gate.

### Pending Todos

- 1 pending.
