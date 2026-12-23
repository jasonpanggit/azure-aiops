# Phase 3 Conditional Closeout

- **Disposition:** Conditional implementation closeout only
- **Decision date:** 2026-12-22
- **Basis:** The project owner requested that Phase 3 be reviewed and, if evidence is missing, documented as conditionally closed so work can move to Phase 4.

## Completed

- All six Phase 3 plans are executed.
- The canonical verification report records 19/19 automated must-haves verified.
- The implementation and automated verification work may be treated as conditionally closed for reporting; Phase 3 remains canonically open pending live verification.

## Deferred verification and limits

- `.planning/phases/03-safe-remediation-execution/03-VERIFICATION.md` remains `human_needed`.
- `.planning/phases/03-safe-remediation-execution/03-UAT.md` remains partial; UAT test 4 remains blocked.
- The required live test is a real, authorized, least-privileged operator workflow: preview and approve the exact scoped plan, execute once, observe the running state, verify the provider-sourced terminal outcome, and inspect the complete audit history.
- At conditional closeout, the available target did not match the previously authorized `vm1` scope, and no active connection was available for that authorized target. No live preview, approval, execution, Azure mutation, or role change was performed in that closeout review.
- In the subsequent dev follow-up, the replacement Arc fixture showed a patch plan but business evidence was incomplete. With separate owner authorization, its demo application and ownership tags were set and verified, and one existing inventory publication job was started. It was still running at the last status check on 2026-12-22. Publication and propagation to a fresh preview are not yet verified. No patch approval or execution occurred; the original target and patch authorization does not transfer to the replacement.
- Fixture walkthrough evidence is not live Azure, ARM, identity, authorization, or provider-polling evidence. It does not satisfy the human verification item.
- On 2026-12-23, the authenticated dev Workbench showed the Arc `vm1` six-patch preview with 2/2 approval roles satisfied. Run was refused because the requester matched an approver. The dev patch executor was last observed disabled. No provider submission, terminal outcome, or live signoff was verified. See [UAT test 4](03-UAT.md#4-preview-approve-execute-and-observe-a-controlled-patch-remediation).

## Single-operator execution and evidence export

The Workbench flow is **Review exact change → Confirm run → Track outcome**. Where the server reports `allow_self_approval` and the operator has both existing `operate` and `approve` authorization, one operator can confirm one exact run without a separate pre-run approval step or per-role approval clicks. The server rechecks scope, eligibility, current preview/hash, and policy; it atomically records any required self-approval facts with a server-owned short expiry. These records disclose the acting identity and policy and are not represented as independent approvals. Policy remains default-off. A UI confirmation is not a bypass for any server gate.

| Gate | Required evidence and pass condition |
|---|---|
| Before submission | Show the current exact target, selected patches/operation, full preview hash, authorization rationale, and provider readiness. The server accepts only the confirmed preview under the operator's effective scope and policy. Missing, expired, used, or changed preview bindings block submission. |
| Functional verification | Automated recording-adapter tests cover server policy and RBAC enforcement, stale/mismatched previews, atomic all-role self-approval, server-owned expiry, failure atomicity, and duplicate-submit protection. This is functional evidence only. |
| Evidence export | Export the exact preview and hash, run mode and self-approval disclosure, rationale, approval facts, execution/provider identifiers, lifecycle/attempt history, verification/failure details, rollback guidance, and timestamps. The manifest's SHA-256 must recompute from the canonical UTF-8 payload bytes. |
| Live Azure verification | Separately, an authorized live run must record the exact preview, caller, provider operation ID, provider responses, running state, provider-sourced terminal outcome, complete audit history, and post-run patch evidence. Correlate target and provider ID with Azure operation history. Missing/conflicting evidence stays unverified; terminal failure is a failure, not a UAT pass. |
| Phase closeout | Phase 3 closes on actual authorized provider evidence from a live run plus the owner's recorded sign-off. A pending package alone does not close the live gate. |

These are offline implementation and follow-up criteria, not evidence that the policy is enabled in a deployment, that any live run occurred, or that Phase 3 has passed. No execution policy, verification status, live authorization, or deployment changes here.

## GSD and sequencing

This is a conditional implementation closeout, **not** canonical GSD phase completion or a passing verification result. It does not change the verification status, UAT result, Phase 3 roadmap checkbox, or GSD transition predicates. No completion transition was invoked.

The owner initially lifted the Phase 4 hold for planning and design and then authorized offline implementation after the outstanding Git integration. This does not establish live readiness, satisfy live evidence entry gates, or authorize deployment or any Azure, Fabric, Foundry, or Entra mutation. Keep live-system verification and any required operator approval as separate gates.

## Owner sign-off (2026-12-23)

- **Owner decision:** the requirement for a separate, read-only reviewer session to write `03-EVIDENCE-REVIEW.md` is **removed**. The owner judged it unnecessary once the Workbench itself records a clean reconciliation backed by Azure's own result. Any earlier text in this file, [03-UAT.md](03-UAT.md) or other planning notes that required that review is superseded by this decision.
- **Owner sign-off:** the project owner signed off Phase 3 live verification on 2026-12-23 on the basis of execution `RME-A89147F763C6CF3C` (dev, Arc `vm1`, KB 5007651 only), with the deferred items below tracked.
- **Evidence:** Azure Update Manager run `28553b5d-608f-4fed-9d9c-584241359667` Succeeded (installed 1, failed 0, no reboot, finished 15:26:03Z); the Workbench provider verification matched the same operation id; reconciliation went from pending to `reconciled_clean` once post-install evidence was ingested; rollback guidance was recorded; Patch execution was on only for the run and is Disabled again. Details are in [03-UAT.md](03-UAT.md) test 4.
- **Earlier live runs:** `RME-F5A3AFB9B56653B2` (KB 2267602) succeeded at the provider but recorded `reconciled_incomplete` before the install finished and had no rollback guidance. `RME-716C997931F6321E` (KB 890830) succeeded and recorded rollback guidance but still recorded a false `reconciled_incomplete`; the pre-fix verifier in older API revisions that were still active is the most likely cause, and those revisions were deactivated before run 3. Both records are immutable.
- **Not changed here:** no execution policy, role grant, or deployment is changed by this record. This is the owner's sign-off of the live verification gate; it does not by itself run the GSD phase-completion transition or edit `STATE.md` or `ROADMAP.md`.

## Deferred items accepted at sign-off

Status after the follow-up fix change (2026-12-24):

1. **Verifier races across API revisions (fixed going forward).** The background verifier runs in every replica of every active API revision against one shared store, so an older revision could write a stale reconciliation (this produced run 2's false `reconciled_incomplete`). New executions now carry `reconciliation_rule` and the current code stamps every reconciliation it writes; a terminal clean/incomplete verdict without the stamp on such an execution is treated as stale and re-judged by the current rule. Executions created before the rule, including runs 1 and 2, are left exactly as recorded. Operational mitigation still applies for any older revision: deactivate it before a live run.
2. **Self-approval decision records (fixed where it was a defect).** `approver_roles` is now populated with the role slot the self-approval fills. The empty `scope` (unrestricted operator scope) and `approval_policy_version` (the live patch plan has no catalog policy version) were correct values, not defects.
3. **Duplicate terminal transitions and stale control flags (partly fixed).** A succeeded execution now reports `supersede_ineligibility_reason: execution_succeeded` instead of `execution_active`, and the page no longer shows "Attempts remaining" for a succeeded run. The reconciliation is still recorded as a second `succeeded` transition; that is an intentional audit event.
4. **Plan versus preview `action_version` (not reproducible).** In run 3 the plan, the preview and the approval decisions carry the same `action_version`.
5. **Optional coverage, not required (owner decision 2026-12-24).** A reboot-required patch, a live failure path, and a least-privilege assessment of the executing identity were not exercised. They are not requirements for the Phase 3 sign-off, which rests on the single-patch run; they are only candidates for later hardening and would each need their own authorized live run.
6. **Inert review artifacts (fixed).** The `review_status` field and the review-report validator were removed from the web export.
