---
slug: foundry-topology-narration
status: resolved
trigger: "Troubleshoot why Foundry fails to respond for topology insights."
created: "2026-09-22T22:29:00Z"
updated: "2026-09-22T23:15:00Z"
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

hypothesis: "CONFIRMED. OrchestrationService.execute_turn computes one deadline from execution_started + min(candidate.max_wall_seconds [default 5s], policy.limits.max_wall_seconds [30s]), and reuses that SAME deadline, unmodified, to bound the downstream Foundry narration/executive-synthesis timeout_seconds. Tool execution alone routinely consumes most/all of the 5s candidate budget, leaving the narrator a near-zero timeout regardless of the pinned agent's real 30s provisioned/validated budget."
test: "Wrote tests/test_foundry_narration_budget_starvation.py: fake clock, executor that advances clock by 4.9s (simulating tool execution against a 5s candidate budget) before returning valid cited Network findings, and a recording executive_agent stub that captures the timeout_seconds kwarg it actually receives."
expecting: "On pre-fix code, narration receives ~0.1s (deadline - clock at call time). With the fix (separate narration_deadline based on the 30s policy ceiling), narration receives ~30s."
next_action: "DONE. Confirmed both red (pre-fix, narration_budget=0.0999...s, exact match to hypothesis) and green (post-fix, narration_budget>20s) via git stash A/B test. Fix committed and pushed, PR #280 opened, and Unified Deployment acknowledged the post-merge API rollout handoff."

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

## Constraints

- Preserve the heavily dirty shared checkout; use a clean isolated worktree from current main.
- Use Azure CLI for Azure resource/log/config inspection.
- Do not expose credentials, tokens, or secret values.
- Preserve deterministic fallback, citation closure, scope validation, and bounded request behavior.
- Fix the root cause and add structured non-secret diagnostics plus regression coverage.
- Publish a focused PR and hand off deployment through Unified Deployment; do not deploy directly.

## Resolution

root_cause: "OrchestrationService.execute_turn computed a single deadline (execution_started + min(candidate.max_wall_seconds [default 5s], policy.limits.max_wall_seconds [30s])) and reused it unmodified to bound both the tool-execution loop and the downstream Foundry narration/executive-synthesis timeout_seconds. Tool-execution time directly consumed the shared budget, leaving the narrator a near-zero timeout on virtually every turn that executed any tools, regardless of the pinned Foundry agents (operations-copilot v6, network agent v16, executive-summary v16, gpt-5.4-mini) being provisioned/validated for a 30-second ceiling."
fix: "Introduced a decoupled narration_deadline (execution_started + policy.limits.max_wall_seconds, capped by any caller-supplied outer max_wall_seconds) used solely to compute the timeout_seconds handed to the Foundry provider. The original tool-execution deadline is preserved unchanged for its pre-existing 'skip synthesis if the turn's own budget is fully exhausted' guard. Added degraded_reason and narration_budget_seconds structured diagnostics on ExecutiveSynthesis, threaded through OrchestrationTelemetry.record_synthesis (new aiops.orchestration.synthesis.budget histogram + controlled-vocabulary degraded_reason attribute)."
verification: "New regression test tests/test_foundry_narration_budget_starvation.py confirmed red on pre-fix code (git stash A/B: narration_budget=0.0999...s) and green post-fix (narration_budget>20s). No regression in test_topology_insights_empty_fallback.py (4/4) or test_synthesis_is_skipped_when_specialists_exhaust_wall_clock_budget. Full suite run showed the identical 10 pre-existing baseline failures before and after (confirmed via git stash comparison against 67adf587b) -- no new regressions."
files_changed:
  - "src/operations/orchestration_service.py"
  - "src/api/telemetry.py"
  - "tests/test_foundry_narration_budget_starvation.py"
pr_url: "https://github.com/jasonpanggit/azure-aiops/pull/280"
branch: "fix/foundry-topology-narration"
commit: "4598d225"
specialist_hint: "python"
handoff: "Unified Deployment session f13dff91-b486-4191-a5ce-95039edefbf5 acknowledged PR #280 at commit 4598d225 and confirmed deployment must wait for merge to main. Requested standard aiops-dev-api rollout from exact merged-main image, with no environment/secret/agent-manifest changes, followed by authenticated Network investigate-context verification and monitoring of degraded_reason plus aiops.orchestration.synthesis.budget."
ci_status: "GitHub Actions jobs were blocked before step execution by account billing/spending limits; local focused and baseline-comparative full validation completed."

## Prevention

why_not_caught: "No regression gate modeled sequential tool execution consuming most of the candidate budget before narration, and production telemetry did not expose the budget handed to the provider."
guard: "tests/test_foundry_narration_budget_starvation.py plus structured degraded_reason/narration_budget_seconds telemetry and the aiops.orchestration.synthesis.budget histogram."
