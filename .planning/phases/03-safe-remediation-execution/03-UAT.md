---
status: partial
phase: 03-safe-remediation-execution
source: 03-01-SUMMARY.md, 03-02-SUMMARY.md, 03-03-SUMMARY.md, 03-04-SUMMARY.md, 03-05-SUMMARY.md, 03-06-SUMMARY.md
started: 2026-09-01T16:02:55Z
updated: 2026-12-23
---

## Current Test

[testing paused — test 4 reached Run in dev, but requester–approver separation blocked submission and the dev patch adapter was last observed disabled. No provider outcome was verified.]

## Tests

### 1. Deployed remediation page loads
expected: The production web remediation page responds successfully and can initialize the operator workspace.
result: pass
observed: `GET https://aiops-dev-web.greenpond-732382e3.australiaeast.azurecontainerapps.io/remediation` returned HTTP 200.

### 2. Deployed API readiness and remediation provider health
expected: The deployed API is healthy and reports remediation, patching, vulnerability, semantic, and required runtime providers ready.
result: pass
observed: `GET https://aiops-dev-api.greenpond-732382e3.australiaeast.azurecontainerapps.io/health` returned `status: ok`, `readiness: ready`, and `remediation`, `patching`, `vulnerability`, `semantic`, and `semantic_graph` providers in `ready` state.

### 3. Least-privileged authenticated remediation plan read
expected: A bearer token for the deployed API audience can read the scoped remediation plan list.
result: pass
observed: `GET /api/v1/remediation/plans` with an Entra access token for `api://306c1437-0e7d-43bd-940b-79b878166331` returned HTTP 200 and an evidence-wrapped response.

### 4. Preview, approve, execute, and observe a controlled patch remediation
expected: A least-privileged operator with the required effective `operate` and (when policy-gated self-approval is used) `approve` authorization selects a subscription-scoped `controlled-patch-recovery` plan, reviews the exact current target/patch snapshot and full preview hash, provides a rationale, confirms once, and polls until ARM/provider verification supplies the terminal outcome and audit history. The server revalidates scope, policy, and preview and atomically persists any self-approval facts with server-owned expiry; no separate pre-run approval step is required for this mode.
result: blocked
blocked_by: server
observed: On 2026-12-23, the authenticated dev Workbench showed a preview for the Arc `aiops-dev-rg/vm1` target in subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, with patches `2267602`, `4052623`, `5007651`, `5137282`, `5143580`, and `890830`. The UI showed both required approval roles satisfied for that preview. The user's Run attempt returned `The approver must be someone other than the requester`. The run was rejected before provider submission; no running state or provider terminal outcome was observed.
reason: The deployed Workbench observation on this date rejected the run because its requester matched an approver. A prior read-only configuration check separately found the dev patch executor disabled; the Run attempt did not reach it. This is a historical observation of the then-deployed workflow, not evidence that the offline single-operator implementation has been deployed or verified live. The release owner still needs to confirm a fresh exact operation, maintenance window, effective scope, deployed policy, and scoped provider readiness. The UI's role count does not establish independent execution or complete audit evidence.

Earlier observation: The previously authorized patch set was `4589210`, `5120236`, `5120418`, and `890830`. At that check the available plan was `live-patch-4fbe971799931701` (`Patch migrate-repl-01`), and the read for vm1's previously recorded scope returned HTTP 400 (`No active connection matches the requested subscription scope`, correlation `5818c8c8bcc348d4a05143e1962597b6`). No approval or execution occurred in that check. Authorization for the older patch set does not transfer to the current preview.

## Summary

total: 4
passed: 3
issues: 0
pending: 0
skipped: 0
blocked: 1

## 2026-12-20 fixture follow-up

Test 4 remains blocked for the live target. The standalone fixture has no active scoped connection (plan list HTTP 400). A separate checked-in TestClient fixture listed and previewed a `sub-1` controlled-patch-recovery plan (HTTP 200 each) and recorded two role-separated approvals bound to the exact preview (HTTP 201 each). These decisions satisfy only their two fixture role rows, not the complete policy; no execute call or cloud change occurred. See [the verification receipt](03-VERIFICATION.md#2026-12-20-fixture-re-verification). A release owner and a least-privileged operator still need to complete the separately authorized live workflow and capture ARM polling and audit evidence.

## Gaps

- Test 4: effective authorization, configured scoped patch execution, provider-verified result, complete execution audit, and live signoff remain outstanding.

## Required follow-up after any authorized live run

1. Export the standalone canonical evidence package. Recompute the manifest SHA-256 from the exact canonical UTF-8 payload; the package must retain `review_status: pending`.
2. In a separate, read-only GSD verifier/reviewer session with no Workbench sign-in, inspect the package and write `.planning/phases/03-safe-remediation-execution/03-EVIDENCE-REVIEW.md`.
3. Record the execution-author session identity, the distinct reviewer session/agent identity, the exact recomputed package digest, review criteria, and verdict. Reject a digest mismatch or shared author/reviewer session identity.
4. Treat the report as offline artifact review only. It does not substitute for Azure/provider operation history, terminal-state verification, or live signoff.

Provider success cannot update independent-review status, and the Workbench has no review-completion control. Phase 3 remains `human_needed` until actual authorized provider evidence and the separate digest-bound reviewer artifact both exist.
