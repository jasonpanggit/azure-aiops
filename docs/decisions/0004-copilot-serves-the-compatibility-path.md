# 0004. The Copilot serving and evaluated path stays the compatibility path

Status: Accepted (owner-delegated decision, recorded 2026-12-18).

## Context

The Copilot has two paths: the compatibility path that serves today, and a canonical path (Microsoft Agent Framework orchestration, rollout `default`). Release evidence had to be produced for exactly one of them. Setting `AIOPS_AGENT_ORCHESTRATION_MODE=deterministic` forces the compatibility path (`deterministic_override`) even when the rollout mode is `shadow`, so the path under test and the path serving must be kept the same.

## Decision

The evaluated and serving path stays the compatibility path. Canonical-path measurements were taken on zero-traffic revisions that were deactivated afterwards and never served. They showed run-to-run variation large enough that a single run is not release evidence: specialist exact-set routing varied between 0.815 and 0.891 across six identical-image runs, and 12 of 96 cases flipped between runs. They also showed cross-domain exact-set of 0.31 to 0.69 and four deterministic violations (three `manifest_projection_parity`, one `unknown_specialist_or_tool_denied`). The canonical path is therefore not used for release gating until its results are stable.

## Consequences

- Release evaluations run against the serving revision without a revision override.
- The canonical-path groundedness readings of 0.0 to 0.05 are not evidence: the judge scored every proposition containing a negation as unsupported (#547), so they are left out of the decision above. The evaluator's negation handling was fixed later (#547, #549). A negated claim is now judged against the cited fact: an absence the fact supports counts as supported, and a claim the fact contradicts counts as unsupported. An abstention that no cited fact covers is indeterminate and is left unmeasured rather than scored as grounded or ungrounded. Groundedness and spend on the compatibility path therefore remain unmeasured for release evidence (most claims carry no structured propositions and usage is unpriced), and a turn that is unmeasured still withholds the groundedness metric.
- Moving serving to the canonical path later needs a new decision with stable measurements.
- Gap 12 stays open for formal release evidence; see [0007](0007-documented-development-residuals.md).

## Evidence

- Pull requests: #537 (record the path decision and canonical-path measurements), #531 (attribute legacy tool calls to the selected specialist), #532 (evaluator scope-check exemption for reference fields), #547 and #549 (groundedness judge).
- `src/operations/maf_orchestrator.py` (`deterministic_override`).
- Phase 03.7 UAT test 12.
