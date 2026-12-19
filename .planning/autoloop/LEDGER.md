# Autoloop ledger

One row per iteration of the `aiops-autoloop` skill. Resume the loop from the last row.

| Date | Source | Phases created | Outcome | Gaps carried forward | Measured live |
|---|---|---|---|---|---|
| 2026-12-18 | Open gaps in `03.7-UAT.md` (gap 12 canonical-path question) | none (plan disproved before seeding) | Shipped: #531, #532 (evaluator and tool attribution), #536 (planner drops unbindable `incidents` scenario arguments), #537 (path decision), #538 (GSD 1.24.0). Residual accepted: compat path stays evaluated and serving. Closed without merging: planner-wording experiment, manifest-keyword required-specialist floor. | Gap 12 open for release evidence. Gap 11 residual (0.2% stale keys). Gap 9 open by design (signing off). | Canonical path, 6 identical-image runs: exact-set routing 0.815 to 0.891, 12 of 96 cases flip, groundedness 0 to 0.05, 4 violations, single-domain p95 8.2 to 8.8 s. Compat path (cut36): routing 1.0, 0 deterministic violations, single-domain p95 11.5 s. |
| 2026-12-18 (cont.) | Gap 12 latency (owner: recommend and proceed) | none (direct fixes) | Shipped: #541 (narration tool_choice=none), #543 (timing log handler), #542, #544 (12 s narration budget). Rolled out cut38, cut39, cut40 (gated). Latency gates pass on serving. | Gap 12 open for canary evidence, second-principal token, hub/spoke connections; thin p95 margin. | cut40 full corpus: single-domain p95 7.83 s, cross-domain p95 10.78 s, routing 0.978, 0 violations; tools median 0.5 s, narration median 3.2 s. |
| 2026-12-19 | Gap 12 residuals (owner: recommend and proceed) | none | Shipped: #547, #549 (judge negation + real-payload test), #548 (cross-principal regression test), #546 (runbook). scope.cross.principal passes live with the existing SPN. Temporary VNet peering created, observed and removed. Gap 12 accepted as a dev residual (open for release evidence). | Gap 12 (canary, hub/spoke + 2nd connection, groundedness/spend), gap 11 residual, gap 9 by design. | Peering alone: peering_count 1, spoke_count 2, hub_count 0, connection_count 1; topology back to baseline after deletion. Serving cut40 unchanged. |

## Needs the owner

- Gap 12: canary-authorized revision, `AIOPS_EVALUATION_SECONDARY_TOKEN`, distinct hub and spoke connections for `validate-runtime-e2e.sh`, (the 8 s single-domain latency threshold is now met on the serving compat path).
- Attestation signing: Owner-only Terraform apply (`03.7-20-OWNER-APPLY.md`).
- Gap 11: whether to build plans 23, 24 and 18.
- Human verification of phases 01, 03 and 09.
- `.github/copilot-instructions.md` still tells agents to notify a "Unified deployment session" that no longer exists.
