---
slug: topology-insights-empty-fallback
status: investigating
trigger: "The deployed topology page responds with Insights unavailable: The bounded snapshot returned no supported findings or narration."
created: "2026-09-22T21:30:00Z"
updated: "2026-09-22T21:30:00Z"
goal: find_and_fix
---

# Debug Session: Topology Insights Empty Fallback

## Symptoms

- Expected: Operations Copilot shows grounded topology insights, or an evidence-only deterministic fallback when LLM narration is unavailable.
- Actual: The section shows `Insights unavailable` and `The bounded snapshot returned no supported findings or narration.`
- Error messages: No browser console or transport error after PR #278.
- Timeline: Visible after the PR #278 crash hotfix allowed the partial response to render safely.
- Reproduction: Open authenticated production `/network`, wait for `investigate-context` to return, and inspect the top insight section.

## Current Focus

hypothesis: "Foundry narration times out, and the backend deterministic synthesis path fails to convert successful Network tool findings into citation-backed executive claims, leaving both synthesis.narration and synthesis.executive.claims empty even though findings contain rich topology evidence."
test: "Replay the live response shape through canonical Network normalization/synthesis and trace why successful network_topology and related tool findings produce no deterministic claims."
expecting: "A projection/admission mismatch excludes the Network fallback facts or stores them outside the field consumed by TopologyInsights."
next_action: "Trace deterministic Network claim generation from normalized findings through API projection and add a regression using the live planner_unavailable response."

## Evidence

- timestamp: "2026-09-22T21:29:00Z"
  observation: "Live authenticated Playwright shows no current console errors; topology graph renders successfully."
  implication: "This is a semantic fallback defect, separate from the resolved trim crash."

- timestamp: "2026-09-22T21:30:00Z"
  observation: "Live investigate-context response is HTTP 200 status=partial, synthesis.mode=deterministic, policy_status=fallback, fallback_reason=planner_unavailable."
  implication: "The canonical coordinator intentionally entered deterministic fallback."

- timestamp: "2026-09-22T21:30:00Z"
  observation: "synthesis.narration is empty and synthesis.executive.claims is empty; uncertainty says Foundry narration timed out."
  implication: "No supported UI insight can be rendered from the current synthesis contract."

- timestamp: "2026-09-22T21:30:00Z"
  observation: "The same response contains successful network_topology finding data with one hub, one isolated VNet, shared services, resources, and relationships."
  implication: "Evidence exists; deterministic claim generation or projection is dropping it."

## Constraints

- Preserve unrelated changes in the shared checkout.
- Implement in a clean focused branch/worktree from current main.
- Preserve citation closure and do not generate client-side speculative prose from arbitrary raw provider payloads.
- Add backend and frontend regression coverage for Foundry timeout plus successful Network evidence.
- Publish a focused PR and hand off API/web deployment as required.
