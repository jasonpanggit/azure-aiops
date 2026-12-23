---
phase: quick-261223-lh8
plan: "01"
subsystem: remediation
tags: [remediation, execution, self-approval, evidence]
requires: [EXEC-01, EXEC-02, EXEC-03, EXEC-04, EXEC-05, EXEC-06]
provides:
  - Preview-bound execute request with durable rationale
  - Policy-gated atomic self-approval with server-owned expiry
  - Canonical pending evidence export for independent review
affects: [Phase 3 remediation UAT, Phase 4 active work]
tech-stack:
  added: []
  patterns:
    - Request-body execute confirmation bound to a freshly revalidated preview
    - Canonical UTF-8 JSON payload with SHA-256 manifest digest
key-files:
  created:
    - web/src/lib/remediation-services.test.ts
  modified:
    - src/api/routers/remediation.py
    - src/intelligence/remediation/approval_decisions.py
    - src/intelligence/remediation/execution_service.py
    - src/intelligence/remediation/execution_store.py
    - tests/test_api_remediation_execution.py
    - web/src/app/remediation/page.tsx
    - web/src/app/remediation/page.test.tsx
    - web/src/lib/services.ts
    - .planning/phases/03-safe-remediation-execution/03-CLOSURE.md
    - .planning/phases/03-safe-remediation-execution/03-UAT.md
decisions:
  - Keep allow_self_approval default-off and require existing operate plus approve authorization.
  - Persist multi-role self-approval facts atomically against the exact scoped preview with server-owned expiry.
  - Keep provider outcome and independent reviewer disposition separate; Phase 3 remains human_needed.
metrics:
  duration: 36m
  completed: 2026-12-23
  tasks: 3
  commits: 6
status: complete
plan_head_before: faa2ff5597e66528dcac0d4cad48629faf8f3ff8
plan_head_after: 9db1c95aaf04de2fc91be94e9218d304ff28709f
commits: 6
actuals:
  tokens: 32697.5
  tasks: 3
  commits: 6
---

# Quick Task 261223-lh8 Summary

Implemented a single-operator remediation run that is explicitly policy-gated, bound to the exact server-recomputed preview, and durably records its rationale and self-approval facts. The Workbench exports canonical evidence with a recomputable digest while keeping independent review pending and separate from provider status.

## Completed Tasks

1. **Confirmed execution contract:** The execute endpoint receives the preview hash, bounded rationale, and run mode in the request body. It rechecks the authorized scoped preview before creating/claiming execution or calling a provider, and persists the rationale.
2. **Atomic self-approval:** When explicitly enabled, existing `operate` and `approve` authorization is required. The server atomically records all required self-approval facts for the same operator, scope, policy, and snapshot with a server-generated expiry. The default remains off; self-approval is not projected as independent approval.
3. **Confirmed-run UI and evidence:** The operator sees the exact target, selected patches/operation, full preview hash, and rationale before confirmation. A synchronous ref lock prevents duplicate submits. Execute values are posted in the body. The downloadable canonical UTF-8 JSON package includes the execution/audit evidence and `review_status: pending`; the SHA-256 digest is outside the hashed payload. The UI has no control to complete independent review.

The Phase 3 closure and UAT docs now specify the later, separate, read-only GSD reviewer session and digest-bound `03-EVIDENCE-REVIEW.md` artifact. No such report was fabricated: there is no new live execution package to review. Phase 3 remains `human_needed`, Phase 4 remains active, and no Azure operation, deployment, or live verification was performed.

## Verification

- `PYTHONPATH=src:tests pytest -q tests/test_api_remediation_execution.py tests/test_api_remediation_approvals.py` — passed.
- `ruff check src/api/routers/remediation.py src/intelligence/remediation/execution_service.py src/intelligence/remediation/approval_decisions.py tests/test_api_remediation_execution.py` — passed.
- `npm --prefix web test -- src/app/remediation/page.test.tsx src/lib/remediation-services.test.ts` — passed (144 tests).
- `./web/node_modules/.bin/tsc --noEmit -p web/tsconfig.json` — passed.
- `npm --prefix web run lint` — passed.
- `git diff --check` — passed.

## Deviations from Plan

**1. Added an execute-transport regression test** in `web/src/lib/remediation-services.test.ts` to verify the real API service serializes confirmation values in the POST body and never in the query string. The page tests mock this service, so they cannot prove the transport boundary on their own.

**2. Corrected a test-authenticator fixture** after the focused backend suite found a 401: an existing Defender snapshot test used an approver-only token that was not registered in its shared fixture. The fixture now registers that identity; the suite passes.

## Deferred Live Evidence

The separate reviewer artifact must be created only after an authorized run produces its exact evidence package. It must record distinct execution-author and reviewer session identities, the recomputed exact digest, review criteria, and verdict. Artifact-only review is not live Azure proof.

## Commit Ledger

- `8e8a9fb4f` — `test(261223-lh8): add confirmed remediation execution regressions`
- `ebdd6f96c` — `feat(261223-lh8): bind remediation execution to confirmed preview`
- `854dca2a4` — `test(261223-lh8): add server-bound self-approval regressions`
- `ad9b7c91f` — `test(261223-lh8): cover self-approval failure atomicity`
- `e11645e6e` — `feat(261223-lh8): add atomic server-bound self-approval`
- `9db1c95aa` — `feat(261223-lh8): add confirmed run and evidence export`

## Known Stubs

None introduced by this plan.

## Self-Check: PASSED

- Summary file exists at the planned quick-task path.
- All six task commits are ancestors of `plan_head_after`.
- The existing unrelated `.azure/deployment-plan.md` change remains unstaged and uncommitted.
