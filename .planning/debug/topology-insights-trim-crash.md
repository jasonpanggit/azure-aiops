---
slug: topology-insights-trim-crash
status: awaiting_human_verify
trigger: "The deployed topology page is not able to load; use Playwright to check for errors."
created: "2026-09-22T21:10:00Z"
updated: "2026-09-22T22:24:00Z"
goal: find_and_fix
---

# Debug Session: Topology Insights Trim Crash

## Symptoms

- Expected: The Network page and topology remain usable while Operations Copilot insights load asynchronously.
- Actual: The page initially renders, then the global error boundary replaces it with "Something went wrong".
- Error: `TypeError: Cannot read properties of undefined (reading 'trim')` in the deployed Network page chunk.
- Timeline: Reproduced after deployment of PR #276, which introduced the asynchronous TopologyInsights section.
- Reproduction: Open the deployed `/network` page while authenticated and wait for the Copilot `investigate-context` response.

## Current Focus

reasoning_checkpoint:
  hypothesis: "TopologyInsights crashes the deployed Network page because deterministicSummary assumes every successful non-denied Copilot finding has a string summary and calls finding.summary.trim(), while the runtime investigate-context JSON can return a partial non-denied finding with summary omitted."
  confirming_evidence:
    - "Playwright evidence: /network renders initially, then after POST /api/v1/copilot/investigate-context returns 200 the page is replaced by the global error boundary."
    - "Browser stack and RED unit test both show TypeError: Cannot read properties of undefined (reading 'trim') at TopologyInsights.tsx:33 inside Array.map."
    - "Source inspection shows deterministicSummary unconditionally maps non-denied findings with finding.summary.trim(); existing tests passed because they only used findings with summary strings."
    - "New regression using a partial successful response with status/source_status partial and no summary fails before the fix with the same TypeError."
  falsification_test: "If TopologyInsights rendered the missing-summary partial response without throwing, or if the stack did not point to finding.summary.trim(), this hypothesis would be wrong."
  fix_rationale: "Normalize each runtime finding defensively by checking that finding and finding.summary are strings before trim; skip unsupported/missing summaries so partial findings cannot crash the page while valid deterministic summaries still render."
  blind_spots: "The exact full deployed JSON body was not captured in the debug file; test uses the recorded partial shape (200 response, partial finding, missing summary). Additional malformed synthesis fields could exist, though narration/text already use optional chaining."
  candidate_causes:
    - "code: frontend deterministicSummary trusts a TypeScript-required summary field at runtime and calls trim without a type guard"
    - "data: deployed Copilot response includes a partial non-denied finding whose summary is absent/undefined despite the frontend type"
    - "config/environment: deployed async TopologyInsights feature is enabled on /network; base topology APIs and transport return 200"
  and_gate: "yes — the crash requires both the unsafe frontend normalization code and the partial runtime response shape; either a guaranteed summary contract or defensive frontend handling would prevent this symptom."
next_action: "Await human verification/CI rerun: confirm PR #278 fixes the deployed Network page once merged/deployed or rerun CI because all GitHub jobs failed before any steps/logs."

## Evidence

- timestamp: "2026-09-22T21:10:00Z"
  observation: "Playwright loaded /network successfully and all topology, gaps, findings, and firewall-bypass API requests returned 200."
  implication: "The base topology API is not the page-load failure."

- timestamp: "2026-09-22T21:11:00Z"
  observation: "After POST /api/v1/copilot/investigate-context returned 200, the page changed to the global error boundary."
  implication: "The asynchronous insight response triggers the failure despite successful transport."

- timestamp: "2026-09-22T21:11:00Z"
  observation: "Browser console stack reports Cannot read properties of undefined (reading 'trim') in app/network/page chunk inside Array.map."
  implication: "A mapped response field is not safely validated before string normalization."

- timestamp: "2026-09-22T21:14:00Z"
  observation: "Focused worktree is clean but currently on docs/azure-mcp-cli-fallback; local target branch jasonpanggit-topology-copilot-insights exists."
  implication: "It is safe to align the focused worktree to the intended PR branch before making the surgical frontend fix."

- timestamp: "2026-09-22T21:16:00Z"
  observation: "Focused worktree was switched to jasonpanggit-topology-copilot-insights; status is clean. Git reports the configured upstream origin/jasonpanggit-topology-copilot-insights is gone."
  implication: "Implementation can proceed locally on the intended branch, but push/PR update may require inspecting PR #276's actual head ref or restoring upstream."

- timestamp: "2026-09-22T21:18:00Z"
  observation: "PR #276 headRefName is jasonpanggit-topology-copilot-insights but state is MERGED, and the remote branch has been deleted."
  implication: "The fix cannot update PR #276 directly; after committing, the safe PR path is to push a new branch or recreate the branch and open a follow-up PR rather than force-modifying merged history."

- timestamp: "2026-09-22T21:20:00Z"
  observation: "Relevant project skill indexes were read (gsd-debug, gsd-add-tests, gsd-pr-branch); no additional task-specific rule files were referenced by those indexes."
  implication: "Proceed with normal debugger/test/PR workflow constraints."

- timestamp: "2026-09-22T21:22:00Z"
  observation: "TopologyInsights.deterministicSummary filters result.findings and then calls finding.summary.trim() unconditionally. The current unit tests only cover deterministic findings that include a string summary."
  implication: "A 200 Copilot response with any non-denied finding that omits summary deterministically crashes the Network page during render."

- timestamp: "2026-09-22T21:25:00Z"
  observation: "Focused TopologyInsights baseline tests pass (4/4), so existing coverage does not include the deployed partial-response shape."
  implication: "A regression test must be added before accepting the fix."

- timestamp: "2026-09-22T21:29:00Z"
  observation: "Frontend type CopilotContextFinding requires summary:string, but runtime evidence shows the deployed JSON contract is looser; no captured full JSON body was present in the debug file beyond the key partial shape: successful investigate-context 200, fallback/Array.map path, and a finding whose summary is absent/undefined."
  implication: "The regression should deliberately cast a runtime-shaped object with status/source_status partial and no summary through the test envelope to model the deployed wire shape rather than the optimistic TypeScript type."

- timestamp: "2026-09-22T21:33:00Z"
  observation: "The new regression test fails RED with the same TypeError at TopologyInsights.tsx:33: finding.summary.trim()."
  implication: "Root cause is confirmed and automated; proceed with the minimal guarded normalization fix."

- timestamp: "2026-09-22T21:38:00Z"
  observation: "After guarding deterministicSummary, the focused TopologyInsights regression test passes: 5/5 tests."
  implication: "Target regression is green; continue fix-acceptance guardrail and adjacent/full frontend validation."

- timestamp: "2026-09-22T21:41:00Z"
  observation: "Diff is surgical and not deletion-only: it adds a runtime Array.isArray guard plus string-type guard before trim, and adds one regression test for the partial deployed response shape. Stryker is not installed in the frontend package. Adjacent network frontend tests passed: 9 files, 233 tests."
  implication: "No-op/deletion guardrail passes, mutation signal is unavailable/skipped with reason, and adjacent import-area tests are green."

- timestamp: "2026-09-22T21:45:00Z"
  observation: "Revert-and-reconfirm step restored only TopologyInsights.tsx to the pre-fix version while keeping the new regression test; focused test failed again with TypeError at finding.summary.trim()."
  implication: "The guarded normalization change is the fix that makes the automated reproduction pass."

- timestamp: "2026-09-22T21:55:00Z"
  observation: "After reapplying the fix, focused TopologyInsights test passed (5/5) and full frontend unit suite passed (65 files, 831 tests). Frontend lint passed with no warnings/errors. Production Next build passed and type-checked successfully. A standalone npx tsc --noEmit run executed concurrently before Next regenerated .next/types and failed only with missing .next/types file entries."
  implication: "Functional and build validation are green; rerun standalone TypeScript now that .next/types exists to separate environment ordering from real type errors."

- timestamp: "2026-09-22T22:00:00Z"
  observation: "Standalone TypeScript rerun after Next build generated .next/types passed with exit 0. Final diff is only web/src/components/network/TopologyInsights.tsx and TopologyInsights.test.tsx."
  implication: "All relevant frontend validation is green; safe to commit the surgical source/test fix in the focused worktree."

- timestamp: "2026-09-22T22:06:00Z"
  observation: "After fetch --prune, PR #276's merge commit 68cd68bb9 is contained in origin/main (merge-base ancestor exit 0), and the local target branch's upstream remains deleted because PR #276 is already merged."
  implication: "The safe GitHub path is a follow-up fix branch from the current PR #276 code, pushed to origin and opened as a new PR against main."

- timestamp: "2026-09-22T22:09:00Z"
  observation: "Created branch fix/topology-insights-partial-summary and committed only web/src/components/network/TopologyInsights.tsx and TopologyInsights.test.tsx as 860ca4fd (fix(network): tolerate partial topology insights)."
  implication: "Code fix is committed locally; push and PR creation remain."

- timestamp: "2026-09-22T22:12:00Z"
  observation: "Pushed fix/topology-insights-partial-summary to origin and set upstream. Focused worktree is clean."
  implication: "Remote branch is ready for follow-up PR creation."

- timestamp: "2026-09-22T22:16:00Z"
  observation: "Created follow-up PR #278 (OPEN, non-draft) from fix/topology-insights-partial-summary to main. Local commit is 860ca4fd5 and focused worktree is clean. Initial PR status is UNSTABLE: backend and security-scan checks failed while frontend is queued."
  implication: "Need inspect failed CI check logs before deciding whether the fix is complete or blocked by unrelated CI infrastructure/security gate."

- timestamp: "2026-09-22T22:19:00Z"
  observation: "Attempting to fetch failed backend/security-scan job logs by job id returned 'log not found' for both jobs."
  implication: "The checks may have failed before logs were uploaded or GH CLI needs run/job metadata inspection first."

- timestamp: "2026-09-22T22:24:00Z"
  observation: "PR #278 CI run 35785869493 failed all three jobs (backend, frontend, security-scan) in 2–4 seconds. GitHub job API reports empty steps and no runner_name for each job, and logs are unavailable."
  implication: "The remote CI failure occurred before any repository checkout/test steps and is not attributable to the frontend-only TopologyInsights code change; local focused/full frontend validation remains the relevant fix signal."

## Resolution

root_cause: "AND-gate root cause: frontend code in TopologyInsights trusted the compile-time CopilotContextFinding.summary:string contract and called finding.summary.trim() for every non-denied finding; deployed runtime data violated that contract with a successful partial investigate-context response containing a non-denied finding whose summary was omitted/undefined."
fix: ""
fix: "Guarded TopologyInsights deterministic summary normalization by treating result.findings as a runtime array and converting only string finding.summary values with trim; missing/non-string summaries are skipped, preserving valid deterministic fallback summaries while preventing partial findings from crashing the page. Added regression coverage for a successful partial response finding that omits summary."
verification: |
  target_test: { result: pass, command: "npm test -- TopologyInsights.test.tsx", tests: "5 passed" }
  mutation_check: { result: skipped, reason_if_skipped: "Stryker/@stryker-mutator/core is not installed/configured in web package" }
  no_op_deletion: { result: pass, evidence: "diff adds runtime guards and regression test; not deletion-only or behavior-short-circuiting" }
  adjacent_tests: { result: pass, suites_run: ["npm test -- network (9 files, 233 tests)", "npm test (65 files, 831 tests)", "npm run lint", "npx tsc --noEmit after build", "npm run build"] }
  revert_and_reconfirm: { result: pass, bug_returned_on_revert: true, fixed_on_reapply: true }
  guardrail_verdict: accepted
  remote_pr: { url: "https://github.com/jasonpanggit/azure-aiops/pull/278", status: "open", commit: "860ca4fd5", ci: "UNSTABLE: all jobs failed before steps/logs; likely CI infrastructure/config issue, not code-test failure" }
oracle_type: "implicit (crash) plus specified UI fallback copy: the regression asserts the component remains rendered and shows the existing unavailable message for unsupported partial findings."
files_changed: ["web/src/components/network/TopologyInsights.tsx", "web/src/components/network/TopologyInsights.test.tsx"]

## Constraints

- Preserve all unrelated uncommitted work in the shared checkout.
- Apply the code fix only in the focused `jasonpanggit-topology-copilot-insights` worktree/session.
- Add regression coverage for the deployed partial response shape.
- Verify with Playwright against the corrected deployment when available.
