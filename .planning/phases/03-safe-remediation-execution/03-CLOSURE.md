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

## Single-operator execution and independent artifact review

The Workbench flow is **Review exact change → Confirm run → Track outcome**. Where the server reports `allow_self_approval` and the operator has both existing `operate` and `approve` authorization, one operator can confirm one exact run without a separate pre-run approval step or per-role approval clicks. The server rechecks scope, eligibility, current preview/hash, and policy; it atomically records any required self-approval facts with a server-owned short expiry. These records disclose the acting identity and policy and are not represented as independent approvals. Policy remains default-off. A UI confirmation is not a bypass for any server gate.

| Gate | Required evidence and pass condition |
|---|---|
| Before submission | Show the current exact target, selected patches/operation, full preview hash, authorization rationale, and provider readiness. The server accepts only the confirmed preview under the operator's effective scope and policy. Missing, expired, used, or changed preview bindings block submission. |
| Functional verification | Automated recording-adapter tests cover server policy and RBAC enforcement, stale/mismatched previews, atomic all-role self-approval, server-owned expiry, failure atomicity, and duplicate-submit protection. This is functional evidence only. |
| Evidence export | Export the exact preview and hash, run mode and self-approval disclosure, rationale, approval facts, execution/provider identifiers, lifecycle/attempt history, verification/failure details, rollback guidance, timestamps, and `review_status: pending`. The manifest's SHA-256 must recompute from the canonical UTF-8 payload bytes. Workbench has no control or route to promote review status. |
| Independent artifact review | A later, separate, read-only GSD verifier/reviewer session inspects the exported artifact without Workbench sign-in and creates `.planning/phases/03-safe-remediation-execution/03-EVIDENCE-REVIEW.md`. The report records the execution-author session identity, a distinct reviewer session/agent identity, the recomputed exact package digest, review criteria, and verdict. It must bind to that digest and cannot be authored by the execution-author session. Artifact review does not establish live Azure proof. |
| Live Azure verification | Separately, an authorized live run must record the exact preview, caller, provider operation ID, provider responses, running state, provider-sourced terminal outcome, complete audit history, and post-run patch evidence. Correlate target and provider ID with Azure operation history. Missing/conflicting evidence stays unverified; terminal failure is a failure, not a UAT pass. |
| Phase closeout | Keep Phase 3 `human_needed` until both actual authorized provider evidence and the distinct-session independent review artifact exist. A pending package or a passing artifact-only review alone does not close the live gate. |

These are offline implementation and follow-up criteria, not evidence that the policy is enabled in a deployment, that any live run occurred, or that Phase 3 has passed. No execution policy, verification status, live authorization, or deployment changes here.

## GSD and sequencing

This is a conditional implementation closeout, **not** canonical GSD phase completion or a passing verification result. It does not change the verification status, UAT result, Phase 3 roadmap checkbox, or GSD transition predicates. No completion transition was invoked.

The owner initially lifted the Phase 4 hold for planning and design and then authorized offline implementation after the outstanding Git integration. This does not establish live readiness, satisfy live evidence entry gates, or authorize deployment or any Azure, Fabric, Foundry, or Entra mutation. Keep live-system verification and any required operator approval as separate gates.

## Remaining owner/operator action

Before another live run, the release owner must confirm the target, exact patch selection, maintenance and reboot window, effective scope, deployed policy, and scoped provider readiness. The operator must hold the required effective authorization, explicitly confirm the exact current preview, and capture the running state, provider-sourced terminal transition, and complete audit evidence. A separate read-only reviewer must then create the digest-bound review artifact under a distinct session identity. Until live signoff and that report are both recorded, Phase 3 remains canonically `human_needed`.
