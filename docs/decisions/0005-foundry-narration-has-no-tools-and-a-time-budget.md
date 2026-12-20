# 0005. Foundry narration runs without tools and within a time budget

Status: Accepted.

## Context

After a governed tool plan has executed, the Copilot asks a Foundry agent to narrate the result. Live measurements showed a long latency tail in that step. The published specialist agents carry operations tool connections with approval set to never, and the narration request did not restrict them, so the model could re-invoke tools instead of only describing the result. Separately, a burst of upstream HTTP 400 tool errors during narration made failed narrations cost about 27 seconds each before the turn degraded to tool-only anyway.

## Decision

- Narration is called with `tool_choice` set to `none`, so it cannot invoke tools.
- Narration has a time budget (default 12 seconds, configurable with `AIOPS_COPILOT_NARRATION_BUDGET_SECONDS`). When a narration call fails or exceeds the budget, the turn completes without waiting on it rather than stalling.
- Per-turn tool and narration timings are logged so slow turns can be attributed from container logs.

## Consequences

- Narration can no longer cause governed tool calls; only the planner and the executor do.
- A failed or slow narration degrades to an un-narrated, tool-only answer instead of a slow or failed turn. A healthy narration that is genuinely slower than the budget is also dropped to tool-only; live narration is normally 2.5 to 8 seconds.
- Latency gates are measured on the serving path with narration included (see [0004](0004-copilot-serves-the-compatibility-path.md) and [0007](0007-documented-development-residuals.md)).

## Evidence

- Pull requests: #541 (forbid tool calls during Foundry narration), #544 (bound Foundry narration so a failing call cannot stall a turn), #542 and #543 (per-turn timing log that reaches container logs).
- `src/operations/foundry_agent.py` (`tool_choice` set to `none`), `src/operations/investigation.py` (narration budget).
- Phase 03.7 UAT test 12 records the single-domain and cross-domain p95 results after these changes.
