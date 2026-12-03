---
status: awaiting_human_verify
trigger: "There is no add subscription connection button on https://aiops-dev-web.lemonsmoke-9a8cb5be.australiaeast.azurecontainerapps.io/connections"
created: 2026-10-13
updated: 2026-10-13T16:24:04+08:00
---

## Symptoms

- Expected: The `/connections` page exposes an action to add a subscription connection and opens the existing subscription-onboarding form.
- Actual: The user cannot find an add subscription connection button on the deployed page.
- Timeline: The user confirms the button was visible previously.
- Reproduction: Open the deployed `/connections` page and inspect its actions.
- Error messages: None reported.
- Scope: The user explicitly authorized investigating/fixing this as a deviation from active GSD Phase 03.1.
- Workspace caution: The working tree is extensively user-modified. `web/src/app/connections/page.tsx` has an existing CopilotInsights change; preserve it and all unrelated edits.

## Current Focus

- hypothesis: The September 2 tab simplification deleted onboarding JSX, then cleanup deleted its header action, state, and submit handler; the deployed page contains this UI regression while the original create API remains supported.
- test: Compare the deployed page and current source with the repository's existing connection onboarding API/form implementation.
- expecting: Identify the minimal safe UI/API path to restore the existing form without replacing user changes.
- bug_class: Bohrbug (deterministic source/bundle omission).
- candidate_causes: code — onboarding UI removed during page rewrite; config — feature/authorization gating; environment — stale deployed build.
- and_gate: No — deletion alone makes onboarding unreachable; no environment/config condition is needed.
- next_action: Deployment is complete per Unified Deployment handoff. Await authenticated UX acceptance: confirm Subscriptions → Add subscription connection opens the onboarding form. Real connection creation remains separately authorized; do not create a connection, deploy, commit, stage, or archive in this session.
- reasoning_checkpoint:
    hypothesis: Commit 96ccdf885 deleted the existing onboarding form and 26e64c2bd deleted its now-orphaned action/state/handler, so no subscriptions-tab action can open or submit onboarding.
    confirming_evidence:
      - git show 96ccdf885 deletes showOnboarding form including service-principal and business metadata fields.
      - git show 26e64c2bd deletes EMPTY_FORM, onboard handler, state, and action; current page has no create invocation.
      - Deployed page-0b75ffcdeb55af09.js has no Add subscription or Client secret and retains the orphaned onboarding-form empty-state message.
      - Existing connectionsApi.create POST, ConnectionCreateRequest, and add_and_initialize preserve the historical service-principal/Key Vault + validation + initial-sync contract.
    falsification_test: A current/deployed subscription header action rendering the original form or a missing/incompatible create contract would refute restoration as the fix.
    fix_rationale: Restore only the historical onboarding fields, payload, lifecycle handler and action using existing sync polling; do not resurrect unrelated metrics/edit/medallion sections.
    blind_spots: No deployed browser interaction or real create call (mutations prohibited); live Key Vault configuration and write-role access remain human/deployment verification.
    candidate_causes:
      - code — historical JSX/action/handler removal (confirmed).
      - config — feature/role gate (refuted by unconditional omission in source and bundle).
      - environment — stale deployed build (not necessary; current source reproduces omission).
    and_gate: No — code removal is independently sufficient.

## Evidence

- timestamp: 2026-10-13T16:24:04+08:00 — Unified Deployment reports the two-file fix integrated with main's current CopilotInsights ready gate and merged in PR #309 (3ded5b9c). Web-only deployment revision `aiops-dev-web--subfix-3ded5b9c` is Healthy/Running with 100% traffic, image digest `sha256:0a38e4b44914b0b33cee23b67d2dcc9f4738b8903e0f053d8134b13df048659c`. Its served Connections assets contain the restored button/form. Release checks: 851 web tests plus lint, types, and build passed. The automation browser reached the sign-in gate, so authenticated click smoke remains unverified. API revision 0000004 and other services are unchanged; no connection was created. These are deployment-session-reported results, not independent verification by this session.

- timestamp: 2026-10-13 — Final reapply verification: 43/43 UI tests pass across 4 suites; targeted lint has no warnings/errors; git diff --check passes. Connections suite contains 6 added cases covering zero/one connections, exact historical payload, successful initial-sync polling/refresh/reset, API failure retry, validation failure, and failed initial sync. Four non-failing React act warnings remain from preserved asynchronous CopilotInsights during tab switches; Vite CJS deprecation notice also remains.
- timestamp: 2026-10-13 — Baseline SHA-256 preservation check covered 640 existing modified/untracked files. Only this debug file and the intended Connections page changed; all other 638 baseline files are byte-identical. The previously clean Connections test is the sole newly dirty file. Reconstructing HEAD page plus the original CopilotInsights import/block matches the captured baseline page hash; both CopilotInsights hunks remain verbatim in the final page. git diff --cached --name-only is empty.
- timestamp: 2026-10-13 — No changes to frontend services/types or backend APIs; no invented route/form contract, no dependency installation, no deployment/Azure mutation, no git staging/commits/reset/checkout, no archive. Deployed evidence obtained only via GET HTML and route JavaScript; local API tests use isolated fixtures.

- timestamp: 2026-10-13 — Targeted fix-site revert via apply_patch removed only the new subscriptions header action (preserving all pre-existing user hunks and restored handler/form). Both empty/singleton action regressions failed with missing Add subscription connection; action reapplied via apply_patch. No git stash/reset/checkout used.
- timestamp: 2026-10-13 — `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/pytest -q tests/test_api_http.py::TestConnectionsCrud::test_create_then_read_back tests/test_api_http.py::TestConnectionsCrud::test_create_accepts_client_secret_and_persists_key_vault_reference tests/test_api_http.py::TestAuthorization::test_reader_cannot_create_a_connection` passed all 3 local synchronous tests. No deployed POST executed.

- timestamp: 2026-10-13 — Connections plus PageHeader/CopilotPageIntegrations/CopilotInsights suites pass: 43/43 tests across 4 files (25 Connections tests). Vitest 2 lacks toHaveBeenCalledExactlyOnceWith; replaced with supported exact payload + count assertions. Targeted next lint passes with no warnings/errors. React act warnings from async UI tests remain non-failing.
- timestamp: 2026-10-13 — Initial local pytest invocation blocked before collection by unrelated Phoenix auto-loaded plugin: Python 3.11 dataclass mutable mappingproxy default boolean_names. No backend/package changes made; retry will disable pytest plugin autoload for these synchronous contract tests only.

- timestamp: 2026-10-13 — First full Connections run after restoration: 20 passed, 3 failed due to agent-authored test issues (Vitest each spread singleton array into object; unscoped Environment query collided with table filter), not production defects. Corrected rows wrapper and scoped field queries to onboarding form; added validation-failed/initial-sync-failed lifecycle branch tests.

- timestamp: 2026-10-13 — Knowledge-base fallback has no matching onboarding-removal pattern; semantic tool unavailable. Agent-skills query returned no configured skills. Common-pattern check points to missing render/state path, not changed API shape. SBFL skipped (no per-test coverage); direct historical diffs localize the deletion without a bisect.
- timestamp: 2026-10-13 — Read-only deployed HTML resolves Connections route chunk page-0b75ffcdeb55af09.js (45072 bytes). Chunk lacks Add subscription and Client secret, retains orphaned "Complete the onboarding form above"; "Onboard an Azure subscription" occurs only as ontology empty-state prose, not a form.
- timestamp: 2026-10-13 — Traced historical form from 96ccdf885 parent and current connectionsApi.create, frontend request/result types, backend create route/models, and service add_and_initialize. POST requires write authorization; stores one-time secret via Key Vault, validates access, and queues initial sync only if validation passes. No contract blocker.
- timestamp: 2026-10-13 — Agent-authored focused regression command `cd web && npm test -- src/app/connections/page.test.tsx -t 'existing subscription onboarding|existing create contract|create error' --reporter=dot` failed all 4 tests specifically because Add subscription connection action is absent (19 existing tests skipped). Includes empty/singleton coverage and exact historical normalized payload + untrimmed secret.

- timestamp: 2026-10-13 — Resumed durable checkpoint first; read AGENTS.md and STATE.md. Phase 03.1 scope deviation is expressly authorized. Baseline git status shows extensive existing modifications/untracked files; targeted page diff consists only of CopilotInsights import/render. No staging, commits, deployment, or Azure mutations permitted.

- timestamp: 2026-10-13 — `web/src/app/connections/page.tsx` source contains no add/onboarding action or form; empty state says "Complete the onboarding form above".
- timestamp: 2026-10-13 — Working-tree diff for that page adds `CopilotInsights`; preserve that change.
- timestamp: 2026-10-13 — `.planning/STATE.md` identifies Phase 03.1 Exposure Reliability and Scale; user authorized this connections-page scope deviation.

## Eliminated

- hypothesis: CSS, write-role gating, or a stale build alone hides an existing action.
  evidence: Current page has neither action nor form nor create handler; deployed route chunk has no Add subscription/Client secret. Historical diffs directly remove these.
  timestamp: 2026-10-13

## Resolution

root_cause: Onboarding was removed in two September 2 changes: 96ccdf885e485efc5e7b47d2202e8b5a2387173b deleted form JSX during subscriptions-tab simplification; 26e64c2bd503841723caae0620ce357024913198 deleted the header action, state and submit handler as cleanup. Empty-state copy still refers to the deleted form.
fix: Restored historical onboarding form/state/typed create payload and validation/initial-sync handling using current pollSyncState, with a subscriptions-only Add subscription connection action and accurate empty-state text. CopilotInsights retained unchanged.
oracle_type: specified — expected action opens the historical form; derived — request and lifecycle assertions use existing client/server contract.
files_changed: [web/src/app/connections/page.tsx, web/src/app/connections/page.test.tsx, .planning/debug/connections-add-button-missing.md]
verification:
  target_test: { result: pass, details: "Original RED had 4 missing-action failures; final Connections suite 25/25 passes, including 6 new cases." }
  mutation_check: { result: skipped, reason_if_skipped: "No Stryker installed/configured; no new mutation infrastructure added.", mutant_killed: null }
  no_op_deletion: { result: pass, deletion_justified_by_rca: true, details: "Restores real action, historical fields, typed payload, API submission, and lifecycle handling; only obsolete empty-state copy replaced." }
  adjacent_tests: { result: pass, suites_run: ["Connections page (25)", "PageHeader (8)", "CopilotPageIntegrations (6)", "CopilotInsights (4)", "Local API create/read, Key Vault secret storage, reader write denial (3)"] }
  revert_and_reconfirm: { result: pass, bug_returned_on_revert: true, fixed_on_reapply: true, details: "Targeted newly restored header-action hunk removed/reapplied via apply_patch, not whole-file/git revert. Both empty/singleton action tests returned to RED; full final 43 UI checks GREEN. Historical form/handler retained during isolated action test." }
  lint: { result: pass, command: "cd web && ./node_modules/.bin/next lint --file src/app/connections/page.tsx --file src/app/connections/page.test.tsx" }
  diff_check: { result: pass, command: "git diff --check -- web/src/app/connections/page.tsx web/src/app/connections/page.test.tsx" }
  user_diff_preservation: { result: pass, baseline_files: 640, unrelated_files_byte_identical: 638, copilot_insights_hunks_verbatim: true, staged_changes: false }
  guardrail_verdict: accepted
  deployed_fix: complete per Unified Deployment handoff — PR #309 / 3ded5b9c deployed web-only; authenticated end-to-end UX acceptance remains pending.

### Commands and results

- Read-only deployment evidence: `curl -fsSL --max-time 40 <deployed /connections URL>` and GET `/_next/static/chunks/app/connections/page-0b75ffcdeb55af09.js`; confirmed missing actionable onboarding UI and orphaned empty-state copy.
- Historical evidence: `git show 96ccdf885 -- web/src/app/connections/page.tsx`, `git show 96ccdf885^:web/src/app/connections/page.tsx`, `git show 26e64c2bd -- web/src/app/connections/page.tsx`.
- Final UI command: `cd web && npm test -- src/app/connections/page.test.tsx src/components/ui/PageHeader.test.tsx src/components/ui/CopilotPageIntegrations.test.tsx src/components/ui/CopilotInsights.test.tsx --reporter=dot` — 43 passed, 4 suites.
- Independent final verification: focused UI suites 43/43 pass; targeted Next lint is clean; `tsc --noEmit` passes after replacing unsupported Testing Library `exact` options with anchored accessible-name matchers; `git diff --check` passes. Deployment remains unauthorized pending user response.
- Local backend command: `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/pytest -q tests/test_api_http.py::TestConnectionsCrud::test_create_then_read_back tests/test_api_http.py::TestConnectionsCrud::test_create_accepts_client_secret_and_persists_key_vault_reference tests/test_api_http.py::TestAuthorization::test_reader_cannot_create_a_connection` — 3 passed. First attempt with plugin autoload failed before collection due to unrelated Phoenix mappingproxy/dataclass incompatibility; no package/code changes to bypass it.
- Targeted fix-site revert command: `cd web && npm test -- src/app/connections/page.test.tsx -t 'opens and closes existing subscription onboarding' --reporter=dot` — 2 missing-button failures after action hunk removal; reapply restored GREEN.
- Targeted lint and diff check — pass. Full app build/typecheck, deployed browser interaction, and production onboarding were not performed.

### Remaining verification

1. Deployment completed by the separately authorized Unified Deployment session; no further deployment is needed for this fix.
2. In the real authenticated workflow, open `/connections` → Subscriptions → Add subscription connection. Confirm the historical form fields, close behavior, and tab isolation.
3. If separately authorized to create a connection, confirm write-role access, configured Key Vault secret writer, access validation and initial-sync completion/error reporting using approved credentials. Never expose secrets in evidence.
4. Keep checkpoint at this current path; no commit or archive even though local fix/checks are complete.
