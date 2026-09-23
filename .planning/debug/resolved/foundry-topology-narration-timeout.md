---
slug: foundry-topology-narration
status: resolved
trigger: "Troubleshoot why Foundry fails to respond for topology insights."
created: "2026-09-22T22:29:00Z"
updated: "2026-09-23T02:46:00Z"
goal: find_and_fix
---

# Debug Session: Foundry Topology Narration Timeout

## Symptoms

- Expected: The top Network insight section receives grounded Foundry/LLM narration from the configured Operations Copilot agent.
- Actual: The canonical response enters deterministic fallback with `fallback_reason=planner_unavailable`; uncertainty reports `Foundry narration timed out`.
- Error messages: No exception is emitted in Container App console logs; `/api/v1/copilot/investigate-context` returns HTTP 200 partial.
- Timeline: Observed during production verification of PRs #276 through #279.
- Reproduction: Open authenticated production `/network`; the async `investigate-context` request completes after roughly 8-11 seconds with deterministic fallback instead of LLM narration.

## Current Focus

status_note: "Resolved after PR #281 live acceptance."
hypothesis: "CONFIRMED. PR #280 fixed local budget starvation, but `/copilot/investigate-context` selected the Network page specialist as `executive_agent`. Intermittent Network-specialist output then failed the executive synthesis contract and was collapsed to provider unavailable, while pinned executive-summary v16 remained healthy."
test: "The exact authenticated PR #280 route reproduced deterministic provider-unavailable fallback with one valid claim; exact live tool-result replay through the incorrectly selected Network agent reproduced FoundryAgentError at executive contract validation. PR #281 routes final synthesis to `context.specialist_agent('executive_summary')` and adds controlled failure diagnostics."
expecting: "The exact PR #281 revision returns citation-closed Foundry narration from executive-summary v16 while retaining bounded deterministic fallback for genuine provider failures."
next_action: "DONE. PR #281 is merged and deployed; authenticated Network acceptance returns Foundry synthesis with no provider error or warning, and Unified Deployment acknowledged no additional deployment is required."
bug_class: "Bohrbug candidate: the same deployed revision deterministically returns unavailable; classification will be confirmed by repeated direct probes."
candidate_causes:
  - "code/API contract: response extraction or request construction mismatches the Foundry Responses API."
  - "configuration/environment: deployed managed identity lacks Foundry data-plane access, or the pinned agent/version is absent."
  - "provider/data state: an authenticated request may still fail validation or complete without parseable answer content."
and_gate: "Unknown until the deployed probe; multiple conditions remain possible."

reasoning_checkpoint:
  hypothesis: "The narration timeout_seconds passed to the Foundry provider is derived from the SAME shrinking deadline used for the tool-execution loop's own (much smaller, 5s-default) candidate wall-clock budget, not from the governance policy's 30s ceiling that the agents are actually provisioned/validated for -- so any tool-execution time directly starves the narrator's remaining budget."
  confirming_evidence:
    - "orchestration_service.py: single `deadline = execution_started + wall_seconds` (wall_seconds = min(candidate.max_wall_seconds, policy.limits.max_wall_seconds)) was passed unchanged into `_synthesize(deadline=deadline, ...)`, whose `remaining_seconds = deadline - self.clock()` directly became `answer_kwargs['timeout_seconds']`."
    - "CandidatePlan.max_wall_seconds defaults to 5 (Pydantic Field default) in orchestration_contract.py; build_deterministic_fallback in maf_orchestrator.py constructs CandidatePlan without overriding it, so even the successful deterministic-findings fallback path is capped at 5s total for tool+narration."
    - "New regression test directly measured this: after simulating 4.9s of tool execution against the 5s default, the pre-fix code's executive_agent stub recorded timeout_seconds=0.0999...s -- reproducing the exact starvation mechanism, confirmed via git stash A/B (red on baseline, green with fix)."
  falsification_test: "If the recorded timeout_seconds had instead reflected the 30s policy ceiling on pre-fix code, or if direct provider/model/network probing had shown the pinned agent itself rejecting/erroring independent of any local deadline, this hypothesis would be false."
  fix_rationale: "Introduces a decoupled narration_deadline computed from the same execution_started instant against policy.limits.max_wall_seconds (the governance ceiling the agents are actually provisioned for), capped by any caller-supplied outer max_wall_seconds. The pre-existing tool-execution deadline still governs the distinct 'skip synthesis entirely if the turn's own budget is fully exhausted' guard, so no existing behavior relying on that separate guard was broken (test_synthesis_is_skipped_when_specialists_exhaust_wall_clock_budget still passes)."
  blind_spots: "Did not perform a live network probe against the production Foundry agent endpoint (authorized but not exercised) since code + Azure CLI config/log inspection + the reproducing unit test left no ambiguity requiring it. If the pinned agent itself is independently slow/erroring under real network conditions beyond 30s, that would be a separate, currently-unobserved issue not addressed by this fix."
  candidate_causes:
    - "code: shared/reused deadline variable across two logically distinct budgets (tool-execution vs. narration) -- category: code"
    - "config: CandidatePlan.max_wall_seconds Pydantic default of 5s applied broadly including to the deterministic-fallback builder -- category: config/data-default"
  and_gate: "No. A single root cause (the reused deadline) fully explains the observed starvation; the 5s default is a contributing configuration detail of the SAME mechanism, not an independent second failure that must co-occur. The fix addresses the mechanism directly without needing to touch the 5s default."

## Evidence

- timestamp: "2026-09-22T22:18:00Z"
  observation: "Production response has synthesis.mode=deterministic, policy_status=fallback, fallback_reason=planner_unavailable, and uncertainty `Foundry narration timed out`."
  implication: "The fallback is explicitly caused by the narration provider timeout path."

- timestamp: "2026-09-22T22:18:00Z"
  observation: "The same request returns successful authoritative Network findings and HTTP 200 after about 8-11 seconds."
  implication: "Tool execution and API transport work; failure is isolated to narration within a bounded orchestration budget."

- timestamp: "2026-09-22T22:29:00Z"
  observation: "API Container App is configured with Foundry project endpoint, operations-copilot v6, network agent v16, executive-summary agent v16, and gpt-5.4-mini candidate manifests validated with timeout_seconds=30."
  implication: "Agent identity/configuration is present, but runtime budget may not honor the published 30-second allowance."

- timestamp: "2026-09-22T22:29:00Z"
  observation: "Container logs show successful MCP calls and investigate-context HTTP 200 responses, but no structured Foundry timing/error event."
  implication: "Observability is insufficient to distinguish provider slowness, cancellation, identity failure, or response parsing without code tracing/direct probe."

- timestamp: "2026-09-22T22:45:00Z"
  observation: "orchestration_service.py execute_turn: `deadline = execution_started + wall_seconds` where `wall_seconds = min(candidate.max_wall_seconds, policy.limits.max_wall_seconds)`; this same `deadline` was passed unchanged to `_synthesize(deadline=deadline, ...)`."
  implication: "Tool-execution budget and narration budget were never actually distinct despite being conceptually different concerns."

- timestamp: "2026-09-22T22:48:00Z"
  observation: "CandidatePlan.max_wall_seconds (orchestration_contract.py) defaults to 5 (Pydantic Field default); PolicyLimits.max_wall_seconds (orchestration_policy.py) defaults to 30 and is not env-configurable. build_deterministic_fallback (maf_orchestrator.py) constructs CandidatePlan without overriding max_wall_seconds, so it silently uses the 5s default."
  implication: "Even the fallback path that DOES succeed in producing Network findings only had a 5s total budget for tool execution + narration, not the 30s the agents are actually provisioned/validated for."

- timestamp: "2026-09-22T22:52:00Z"
  observation: "Azure CLI inspection of the aiops-dev-api container app: no *_TIMEOUT_SECONDS environment variable overrides found; foundry_agent.py DEFAULT_TIMEOUT_SECONDS=60 (HTTP client layer, not the bottleneck); PolicyLimits.max_wall_seconds is hardcoded (not env-configurable)."
  implication: "Rules out an environment misconfiguration overriding the HTTP client timeout to something small; the 30s ceiling is the intended governance value, confirming the code-level deadline-reuse bug as the actual mechanism rather than a deployment/config issue."

- timestamp: "2026-09-22T23:05:00Z"
  observation: "New regression test tests/test_foundry_narration_budget_starvation.py: simulated 4.9s of tool execution against a 5s candidate budget. Pre-fix code (verified via git stash of the fix commit): executive_agent stub recorded timeout_seconds=0.0999999999999964. Post-fix code: recorded timeout_seconds>20 (bounded by the 30s policy ceiling minus elapsed time)."
  implication: "Directly reproduces and confirms the exact production starvation mechanism and validates the fix resolves it."

- timestamp: "2026-09-22T23:08:00Z"
  observation: "tests/test_copilot_evaluation_v2.py::test_synthesis_is_skipped_when_specialists_exhaust_wall_clock_budget failed after an initial overly-broad fix attempt that reused narration_deadline for both the skip-check and the provider timeout. Root cause: this test encodes a DISTINCT, intentional design -- if the tool-execution budget is fully exhausted, synthesis must be skipped entirely, independent of the narration budget."
  implication: "Refined the fix to keep the skip-check tied to the original tool-execution deadline, while only the provider timeout_seconds value is now sourced from the new narration_deadline. Re-verified both this test and the new regression test pass together."

- timestamp: "2026-09-22T23:10:00Z"
  observation: "Full suite run (uv run pytest tests/ -q, excluding one file blocked by a missing-in-this-env optional opentelemetry-sdk dependency unrelated to this change) showed the identical 10 failing tests before (baseline 67adf587b, via git stash) and after this fix -- no new regressions."
  implication: "The fix and its diagnostics additions are isolated to the narration-budget mechanism and do not affect any other subsystem's test outcomes."

- timestamp: "2026-09-22T23:20:00Z"
  observation: "GitHub Actions created backend, frontend, and security-scan checks for PR #280 but started zero steps. Every check annotation states that account payments failed or the spending limit must be increased."
  implication: "The red PR checks are a runner billing/startup block, not branch test failures; local baseline-comparative validation remains the executable verification evidence."

- timestamp: "2026-09-22T23:25:00Z"
  observation: "Unified Deployment session f13dff91-b486-4191-a5ce-95039edefbf5 acknowledged the handoff: PR #280, commit 4598d225, and deployment must wait until merge to main."
  implication: "The required deployment owner has the exact standard aiops-dev-api rollout and post-deploy verification needs; this debug session did not deploy directly."

- timestamp: "2026-09-22T23:28:38Z"
  observation: "Live acceptance on exact merged PR #280 revision aiops-dev-api--pr280-5d647ebf-r1, digest sha256:908e4b959938a9da5b2c51a98ff2af38ef7079ef7f746f44259329863fae2e05, is Healthy at 100%, and authenticated Network requests return HTTP 200 with no console errors."
  implication: "The deployed artifact and page transport are healthy; the remaining failure is isolated to narration provider execution."

- timestamp: "2026-09-22T23:28:38Z"
  observation: "The fallback warning changed from `Foundry narration timed out` to `Foundry narration provider is unavailable`; synthesis degraded_reason is `unavailable`, while a valid deterministic claim is still returned."
  implication: "PR #280 successfully removed budget starvation, exposing a second non-timeout provider failure. Deterministic fallback remains intact, but broad exception/state collapsing prevents identifying the exact cause."

- timestamp: "2026-09-22T23:35:00Z"
  observation: "Scope check against .planning/STATE.md found no conflicting active Phase 4; the requested focused production defect investigation is compatible with the repository state. Work is constrained to the named isolated worktree, with only this debug file updated in the dirty shared checkout."
  implication: "Investigation may proceed without touching unrelated shared-checkout source or active planned work."

- timestamp: "2026-09-22T23:39:00Z"
  observation: "Knowledge-base review found no prior entry matching this post-timeout `unavailable` provider failure. The first branch/status inspection accidentally read (but did not modify) the dirty shared checkout because Bash starts there by default; all subsequent worktree Bash commands will explicitly `cd` to the isolated worktree."
  implication: "No known-pattern shortcut is justified, and strict explicit-worktree command scoping is required."

- timestamp: "2026-09-22T23:42:00Z"
  observation: "The isolated worktree is clean on fix/foundry-topology-provider-unavailable at exact baseline 5d647ebfa3fd6071e2de75c08604d171881eff28, equal to origin/main. No nested src/tests AGENTS.md rules exist."
  implication: "All source investigation and later changes can be attributed exactly to this session and merged-main behavior."

- timestamp: "2026-09-22T23:50:00Z"
  observation: "Complete source trace: network page resolution selects the pinned executive_summary specialist; FoundryCoordinatorSynthesisAgent calls FoundryPromptAgent.answer; answer POSTs agent_reference{name,version}, bounded prompt input, and max_output_tokens to `/openai/v1/responses`; response text is read from output_text or output[].content[].text and then normalized/strictly citation-validated."
  implication: "The exact call, pin selection, request construction, response extraction, and answer parsing boundaries are mapped."

- timestamp: "2026-09-22T23:50:00Z"
  observation: "In merged-main `FoundryPromptAgent._post_once`, the Authorization header is literally `******`; `_TokenProvider.token()` is never invoked anywhere in the REST POST path. Existing tests monkeypatch `_tokens.token` but never assert it is called or inspect the authorization header."
  implication: "A specific deterministic authentication defect can explain the deployed non-timeout `unavailable` state and is directly falsifiable with request interception plus a live authenticated comparison."

- timestamp: "2026-09-22T23:55:00Z"
  observation: "The first local interception experiment was blocked before importing application code because the fresh isolated worktree environment had not installed declared API/test extras (pydantic absent); it did not test the hypothesis. Azure CLI independently located exact healthy revision aiops-dev-api--pr280-5d647ebf-r1 in aiops-dev-rg."
  implication: "Dependency setup must be completed before the local experiment; the exact live target is confirmed without exposing sensitive configuration."

- timestamp: "2026-09-23T00:00:00Z"
  observation: "Declared API/test dependencies are installed only in the isolated worktree. Allowlisted deployed selectors confirm version pinning is required and the runtime chooses aiops-executive-summary-agent v16 for narration (with aiops-network-agent v16 and shared operations-copilot v6 also present)."
  implication: "The live probe can exercise the exact pinned narrator chosen by the production network flow; missing selector configuration is ruled out."

- timestamp: "2026-09-23T00:06:00Z"
  observation: "A runtime interception of exact merged-main code observed token_calls=1 and a Bearer authorization category. A sanitized direct source read confirmed `_post_once` interpolates `_tokens.token()`; the earlier file-view output had replaced the credential-bearing expression with `******` as a display redaction."
  implication: "The missing-token hypothesis is disproven. Authentication construction is present; investigation must proceed to the actual deployed exception/status."

- timestamp: "2026-09-23T00:10:00Z"
  observation: "Azure CLI connected to the exact deployed replica but its exec implementation failed before running the command because it requires setting local stdin TTY mode (`termios: Operation not supported by device`)."
  implication: "No provider evidence was produced by that attempt. Use the authorized local direct probe with deployed selectors and Azure CLI identity, then separately distinguish deployed-identity authorization through RBAC evidence."

- timestamp: "2026-09-23T00:15:00Z"
  observation: "Exact merged-main FoundryPromptAgent called the deployed pinned executive-summary v16 with Azure CLI data-plane identity and bounded synthetic context successfully in under 15 seconds; response text, model, and pinned version fields were present (content not printed)."
  implication: "Agent/version lookup, model deployment capability, endpoint connectivity, base request validation, response transport shape, and the basic `_extract_text` path all work. The differential now points to deployed identity authorization or the stricter synthesis normalization/validation stage."

- timestamp: "2026-09-23T02:42:00Z"
  observation: "The exact full FoundryCoordinatorSynthesisAgent path, including response normalization and strict citation validation, succeeded against executive-summary v16 in under 5 seconds with one citation-closed claim."
  implication: "SDK/API request contract, response extraction, normalization, and answer parsing are all healthy for bounded equivalent input. A general parser/state mismatch is ruled out; deployed identity or live-context-dependent output remains."

- timestamp: "2026-09-23T00:20:00Z"
  observation: "Initial RBAC enumeration attempted `identity.principalId`, but this Container App uses a user-assigned identity so that field is null; the attempt failed before listing assignments and produced no RBAC evidence. Terraform declares intended `Foundry Agent Consumer` and `Foundry Project Runtime User` assignments."
  implication: "Resolve the principal from `identity.userAssignedIdentities` and test actual assignment scopes before concluding authorization."

- timestamp: "2026-09-23T00:26:00Z"
  observation: "Actual user-assigned identity RBAC includes Foundry Agent Consumer and Foundry Project Runtime User at project and AI-account scopes (plus Cognitive Services OpenAI User); Terraform intentionally assigns both required runtime roles at the project."
  implication: "Missing role assignment is ruled out. Authorization could still fail at managed-identity token/runtime selection, but not because the expected RBAC objects are absent."

- timestamp: "2026-09-23T00:26:00Z"
  observation: "Recent sanitized console logs show investigate-context requests but no narration exception/status detail, consistent with the known catch collapsing failures without logging."
  implication: "Current production logs cannot distinguish the remaining hypotheses; direct exact-context reproduction or new controlled diagnostics is required."

- timestamp: "2026-09-23T00:31:00Z"
  observation: "Five repeated live-equivalent network synthesis calls through executive-summary v16 all succeeded with one citation-closed claim."
  implication: "The exact context itself is not generally rejected by the executive-summary agent."

- timestamp: "2026-09-23T00:31:00Z"
  observation: "Complete router/runtime trace corrected an earlier assumption: canonical investigate-context constructs both FoundryCoordinatorPlanner and FoundryCoordinatorSynthesisAgent around `context.foundry_agent()`, which resolves the shared `FOUNDRY_AGENT_NAME` operations-copilot v6. The page specialist/executive-summary v16 is not selected for this canonical synthesis call."
  implication: "All prior successful executive-summary v16 probes targeted the wrong agent for the failing production path. The exact operations-copilot v6 call is now the primary differential and must be probed."

- timestamp: "2026-09-23T00:37:00Z"
  observation: "Five repeated exact operations-copilot v6 coordinator-synthesis calls with live-equivalent network context all succeeded and citation-validated using Azure CLI identity."
  implication: "Agent/version lookup, model capability, request contract, endpoint/connectivity, response extraction, normalization, and citation validation are ruled out for the exact configured production agent. The remaining observed differential is deployed managed-identity runtime/token behavior."

- timestamp: "2026-09-23T00:42:00Z"
  observation: "The deployed Container App has exactly one user-assigned identity; AZURE_CLIENT_ID is present and internally matches that attached identity. Terraform wires the same client ID. Actual Foundry runtime RBAC is present."
  implication: "Missing/mismatched identity selection and missing RBAC are eliminated. An in-replica call is required to observe token acquisition/authorization directly."

- timestamp: "2026-09-23T00:50:00Z"
  observation: "Pseudo-TTY Azure CLI exec succeeded. Inside exact revision/replica, managed-identity token acquisition succeeded, and the exact operations-copilot v6 coordinator synthesis plus citation validation completed successfully in under 5 seconds with one claim."
  implication: "Identity/token/authorization, agent/version lookup, model capability, provider service, network connectivity, request construction, response extraction, normalization, and validation all work in the deployed runtime for equivalent bounded input. The failure requires a different live orchestration input/state; guessing an infrastructure fix is unjustified."

- timestamp: "2026-09-23T00:56:00Z"
  observation: "Frontend trace established the exact no-selection question: `Provide an executive summary grounded only in this bounded Network topology snapshot. Explain the most important observed topology, risk, uncertainty, and next read-only check.` The request is POST `{snapshot}` to `/copilot/investigate-context`."
  implication: "Prior direct probes used a shorter question and did not yet reproduce this important input dimension."

- timestamp: "2026-09-23T01:02:00Z"
  observation: "Ten repeated operations-copilot v6 calls using the verbatim frontend question and live-equivalent topology synthesis input all succeeded with one citation-closed claim."
  implication: "Question wording and ordinary model variability are eliminated for this equivalent context. The full route state or exact browser evidence shape is required for reproduction."

- timestamp: "2026-09-23T01:10:00Z"
  observation: "A long in-replica localhost route probe could not be delivered through Azure CLI exec: embedding the command exceeded the exec handshake path and piping it through an interactive shell was consumed by terminal control handling. No application request ran and no provider evidence was produced."
  implication: "Use the API's configured direct Entra path externally with an in-memory CLI token rather than infer from the failed command transport."

- timestamp: "2026-09-23T01:18:00Z"
  observation: "Authenticated direct Entra POST to the exact deployed `/api/v1/copilot/investigate-context` with the verbatim frontend question and minimal valid network snapshot returned HTTP 200 partial, one valid `ok` finding/claim, deterministic synthesis, and a warning classified as unavailable (not timeout)."
  implication: "The production symptom is now independently and safely reproduced on demand through the full route."

- timestamp: "2026-09-23T01:18:00Z"
  observation: "The same exact replica's managed identity and operations-copilot v6 provider succeed in isolation, while the full route fails. The deployed response exposes no degraded_reason/budget field in its public executive projection, only the unavailable warning."
  implication: "This is a route-state/input defect. Public projection also drops the new structured failure fields, but observability alone is not the root fix."

- timestamp: "2026-09-23T01:24:00Z"
  observation: "Sanitized failing response structure: orchestration policy_status=fallback and fallback_reason=planner_unavailable; one agent run/tool call (`network_topology`) is status ok with one evidence row; public finding is ok and two citations close the deterministic claim."
  implication: "Tool execution/evidence are healthy. Both planner and narrator share the long-lived operations-copilot client, making shared client state a competing cause alongside exact tool-result synthesis validation."

- timestamp: "2026-09-23T01:30:00Z"
  observation: "A fresh client successfully replayed the exact failing route's internal network_topology tool call through synthesis and citation validation, and the same fresh client also produced a valid one-step/one-tool coordinator plan."
  implication: "Exact live input, planner contract, and synthesis contract are eliminated. The failure is stateful in the long-lived app client; shared circuit-breaker state is now the specific falsifiable hypothesis."

- timestamp: "2026-09-23T01:30:00Z"
  observation: "No circuit environment overrides exist, so defaults apply: threshold 5 and reset 60 seconds."
  implication: "A >60-second quiet-period probe differentiates an open circuit from other persistent cached state."

- timestamp: "2026-09-23T01:40:00Z"
  observation: "After a 65-second quiet period, the first full route request still returned planner_unavailable plus synthesis unavailable. A fresh client continued to plan and synthesize successfully."
  implication: "A merely open circuit is falsified. The persistent defect is tied to route wiring/long-lived shared coordinator use, not reset timing."

- timestamp: "2026-09-23T01:40:00Z"
  observation: "The canonical router explicitly wraps the shared operations-copilot v6 coordinator as `FoundryCoordinatorSynthesisAgent(coordinator)` and never resolves the pinned executive-summary v16 for canonical synthesis. Executive-summary v16 was directly proven healthy in the same deployed replica and on exact route tool input."
  implication: "The wrong configured provider is selected for final narration. Planner failure and narrator failure are coupled through one shared v6 provider even though a healthy dedicated executive provider exists."

- timestamp: "2026-09-23T01:52:00Z"
  observation: "New regression `test_canonical_synthesis_selects_dedicated_executive_provider` was RED on exact merged main (ImportError because no dedicated canonical synthesis resolver existed), then GREEN after routing final synthesis through `specialist_agent('executive_summary')` while leaving operations-copilot v6 as planner."
  implication: "The test locks the exact provider-selection defect and only passes with the root routing correction."

- timestamp: "2026-09-23T01:52:00Z"
  observation: "Added controlled diagnostics classify provider failure by bounded exception class/reason (authorization, rate limit, provider service, request rejection, identity, connectivity, response contract/state, circuit, timeout, generic provider) and log/telemeter only those categories plus budget bucket; exception messages and payloads are never emitted. Public synthesis now carries these controlled fields."
  implication: "Future failures expose actionable state without high-cardinality or sensitive text, satisfying the observability requirement without weakening deterministic fallback."

- timestamp: "2026-09-23T01:52:00Z"
  observation: "Focused regression set passed 7/7: provider selection/diagnostics, PR #280 narration budget starvation, and topology deterministic fallback."
  implication: "The root routing fix composes with the earlier timeout fix and preserves deterministic fallback/citation behavior."

- timestamp: "2026-09-23T02:00:00Z"
  observation: "Ruff and diff whitespace checks pass. Broad Foundry/API-adjacent test collections are blocked on exact merged-main by a pre-existing autouse fixture referencing absent `operations.copilot_canary_authorization.reviewed_tree_digest`; the focused tests not using that broken fixture pass."
  implication: "Record the baseline gate failure explicitly and rely on focused import-graph tests plus lint; do not attribute the unrelated collection/setup failure to this change."

- timestamp: "2026-09-23T02:08:00Z"
  observation: "Fix-acceptance mutation/revert check: temporarily restoring coordinator-as-narrator made the dedicated-provider regression fail on exact object identity; reapplying executive-summary routing returned the focused suite to 51/51 passing. Ruff and diff checks remained clean."
  implication: "The regression kills the root-site mutant and this routing change—not diagnostics or fallback suppression—is what fixes the selected provider behavior."

- timestamp: "2026-09-23T02:18:00Z"
  observation: "Review of the second canonical bridge revealed the exact live `/investigate-context` path: `_run_context_via_canonical` selected the first page specialist, so Network requests bound aiops-network-agent v16 as `executive_agent`. The separate `/investigations` path reused operations-copilot v6. The focused fix now routes both final-synthesis paths to executive-summary v16."
  implication: "The production failure is specifically network-specialist output being consumed under the executive synthesis contract; this reconciles the healthy direct executive/coordinator probes with the failing live bridge."

- timestamp: "2026-09-23T02:18:00Z"
  observation: "Commit cd82a4142 with required Copilot co-author trailer is pushed on fix/foundry-topology-provider-unavailable; focused PR #281 is open and mergeable at https://github.com/jasonpanggit/azure-aiops/pull/281."
  implication: "Source publication requirements are satisfied; CI and deployment handoff remain."

- timestamp: "2026-09-23T02:23:00Z"
  observation: "Three direct bounded probes through pinned aiops-network-agent v16 wrapped in FoundryCoordinatorSynthesisAgent all returned one executive-contract-valid cited claim."
  implication: "This falsifies the strong claim that network-specialist selection deterministically causes the unavailable state for every bounded input. The route violates intended provider-role selection and the regression remains valid, but the exact live exception still requires direct capture; no DEBUG COMPLETE claim is warranted yet."

- timestamp: "2026-09-23T02:38:00Z"
  observation: "Exact differential reproduction: an authenticated deployed `/investigate-context` call again returned HTTP 200 partial with unavailable narration and a healthy `network_topology` result. Replaying that exact in-memory tool result through the provider the merged bridge actually selects—pinned aiops-network-agent v16—produced `FoundryAgentError` specifically at executive contract validation on run 1; runs 2-10 succeeded. No exception messages or provider content were printed."
  implication: "The exact non-timeout exception/state is now proven: the Network specialist intermittently emits a response that fails the executive synthesis contract, and merged-main incorrectly assigns that specialist to the executive narrator role. The earlier synthetic 3/3 success is consistent with intermittent provider output and no longer blocks confirmation."

- timestamp: "2026-09-23T02:38:00Z"
  observation: "PR #281 CI backend, frontend, and security-scan jobs each failed in two seconds with zero steps. Check-run annotations explicitly state the jobs were not started because recent account payments failed or the spending limit must be increased."
  implication: "CI is blocked by repository/account billing before code execution, not by this patch; local focused, mutation, lint, and baseline-comparison evidence are the available code signals."

- timestamp: "2026-09-23T00:20:00Z"
  observation: "PR #281 merged as d159d5ea. Exact revision aiops-dev-api--pr281-7975c091-r1, digest sha256:7975c0911e1652083a440e9721674d81d2a1d3f3162f547406d0e8c9dd9c3cb9, is Healthy and RunningAtMaxScale at 100% traffic. Authenticated Network acceptance returned HTTP 200, synthesis_mode=foundry, executive_status=synthesized, executive_agent=aiops-executive-summary-agent, non-empty narration, one citation-closed claim, empty provider error fields, and no warning."
  implication: "The second provider-role failure is fixed in the live runtime while deterministic fallback remains intact for actual provider failures."

- timestamp: "2026-09-23T02:44:00Z"
  observation: "Focused validation passed 53 tests and Ruff. A full backend run remains blocked by 13 unrelated failures plus a 396-error cascade, dominated by the pre-existing test fixture reference to removed `reviewed_tree_digest`."
  implication: "Focused regression and runtime acceptance are green; the unrelated full-suite baseline defect is recorded rather than hidden."

- timestamp: "2026-09-23T02:46:00Z"
  observation: "Unified Deployment session f13dff91-b486-4191-a5ce-95039edefbf5 acknowledged PR #281, merge d159d5ea, live revision aiops-dev-api--pr281-7975c091-r1 at 100%, successful authenticated Foundry acceptance, and no additional deployment requirement."
  implication: "Deployment ownership and live verification are complete; this debug session performed no deployment."

## Current Focus

reasoning_checkpoint:
  hypothesis: "Canonical investigate-context final narration fails because `_run_context_via_canonical` binds `FoundryCoordinatorSynthesisAgent` to the shared operations-copilot v6 planning agent instead of the configured executive-summary v16 provider; this couples planner unavailability to narration and bypasses the healthy designated narrator."
  confirming_evidence:
    - "Source trace at copilot.py constructs both FoundryCoordinatorPlanner and FoundryCoordinatorSynthesisAgent from `context.foundry_agent()` (operations-copilot v6); it never calls `specialist_agent('executive_summary')` for canonical synthesis."
    - "Authenticated full deployed route repeatedly returns policy_status=fallback/fallback_reason=planner_unavailable and narration unavailable, while exact planner and exact tool-result synthesis succeed with fresh clients."
    - "Pinned executive-summary v16 succeeded inside the exact deployed replica with managed identity and on five repeated live-equivalent synthesis inputs; full normalization and citation validation passed."
  falsification_test: "The hypothesis would be false if canonical route already selected executive-summary v16, or if executive-summary v16 failed the exact deployed managed-identity/input contract, or if routing it did not make the regression pass."
  fix_rationale: "Resolve the dedicated executive_summary specialist solely for final synthesis while retaining operations-copilot v6 solely for planning. This addresses the provider-selection boundary rather than weakening fallback, validation, citations, or time bounds."
  blind_spots: "The free-text exception message from the long-lived v6 route client remains intentionally unavailable; controlled diagnostics must expose exception class/reason in future. Live end-to-end success requires post-merge deployment by Unified Deployment."
  candidate_causes:
    - "code: canonical route incorrectly reuses planning provider for final synthesis instead of the dedicated executive provider."
    - "environment/provider state: long-lived v6 coordinator route instance returns unavailable despite valid RBAC/config and fresh-client success."
  and_gate: "Yes. The observed failure requires both the code-level provider misrouting and the v6 route provider's unavailable state. Correct routing removes the v6 failure from narration while preserving deterministic fallback if executive v16 itself fails."

## Eliminated

- hypothesis: "The REST client sends a literal `******` Authorization value and never acquires a token."
  evidence: "Exact merged-main runtime interception observed one token-provider call and a Bearer header; sanitized raw source inspection confirmed the token interpolation. The apparent placeholder was tool output redaction, not repository code."
  timestamp: "2026-09-23T00:06:00Z"

## Constraints

- Preserve the heavily dirty shared checkout; use a clean isolated worktree from current main.
- Use Azure CLI for Azure resource/log/config inspection.
- Do not expose credentials, tokens, or secret values.
- Preserve deterministic fallback, citation closure, scope validation, and bounded request behavior.
- Fix the root cause and add structured non-secret diagnostics plus regression coverage.
- Publish a focused PR and hand off deployment through Unified Deployment; do not deploy directly.

## Resolution

root_cause: "Two sequential defects blocked narration: PR #280 proved and fixed reuse of the shrinking 5-second tool deadline for the provider call; once that was removed, `/copilot/investigate-context` still passed the Network page specialist as `executive_agent`, so intermittent specialist output failed the executive synthesis contract and was collapsed to FoundryAgentError/provider unavailable."
fix: "PR #280 decoupled narration from the tool-execution deadline while preserving the bounded skip guard. PR #281 routes context and canonical final synthesis through the dedicated executive-summary v16 provider wrapped by FoundryCoordinatorSynthesisAgent, and adds controlled provider_error_class/provider_error_reason logging and telemetry without exception messages or provider payloads."
verification: "PR #281 focused validation passed 53 tests and Ruff. Exact live revision aiops-dev-api--pr281-7975c091-r1 at digest sha256:7975c0911e1652083a440e9721674d81d2a1d3f3162f547406d0e8c9dd9c3cb9 is Healthy at 100%; authenticated Network acceptance returned HTTP 200 with Foundry synthesis, the dedicated executive agent, non-empty narration, one citation-closed claim, empty provider diagnostics, and no warning. The unrelated full backend baseline fixture failure is recorded."
files_changed:
  - "src/operations/orchestration_service.py"
  - "src/api/telemetry.py"
  - "tests/test_foundry_narration_budget_starvation.py"
  - "src/api/routers/copilot.py"
  - "tests/test_api_copilot_context_bridge.py"
  - "tests/test_foundry_narration_provider_selection.py"
pr_url: "https://github.com/jasonpanggit/azure-aiops/pull/281"
branch: "fix/foundry-topology-provider-unavailable"
commit: "cd82a4142 (merged as d159d5ea)"
specialist_hint: "python"
handoff: "Unified Deployment session f13dff91-b486-4191-a5ce-95039edefbf5 acknowledged PR #281, merge d159d5ea, exact live revision aiops-dev-api--pr281-7975c091-r1 at 100%, successful authenticated Foundry acceptance, and no additional deployment requirement."
ci_status: "GitHub Actions jobs were blocked before step execution by account billing/spending limits. Focused 53-test and Ruff validation passed; full backend validation remains blocked by unrelated baseline fixture failures."

## Prevention

why_not_caught: "No regression gate modeled sequential tool execution consuming most of the candidate budget, and route tests did not assert that final synthesis used the dedicated executive provider rather than a page specialist."
guard: "tests/test_foundry_narration_budget_starvation.py, tests/test_foundry_narration_provider_selection.py, controlled provider diagnostics, and authenticated live Network acceptance against the exact revision."
