# 0007. Two gaps are accepted as documented development residuals

Status: Accepted for development only. Both must be revisited before production.

## Context

Phase 03.7 user-acceptance testing (`03.7-UAT.md`) ended with 7 passes, 3 issues, 1 skipped and 1 blocked test. Two of the issues were investigated and left as documented residuals: Gap 11 because closing it fully would cost more risk than it removes in development, and Gap 12 because its remaining items cannot be satisfied in development and its canary step is not recommended.

## Decision

**Gap 11: exposure findings that disappear are not closed.** Live measurement showed Defender emits no inactive or healthy container-image rows (0 of 5,317), so row-level resolution would close nothing. The 63 stale keys (0.2% of 28,357) are 47 images and 16 CVEs absent from the fetch. They could only be closed by a vanished-from-source diff, which carries a false-close risk disproportionate to the benefit. The row-level resolution changes (#525 and #529) were closed unmerged. Accepted as a minor residual for development; revisit before production.

**Gap 12: the Copilot release evaluation cannot yet reach PROMOTE.** The latency, tool-correctness, routing and deterministic-violation gates pass on the serving compatibility path ([0004](0004-copilot-serves-the-compatibility-path.md)); the last recorded full run had a single-domain p95 of 7.83 seconds against an 8-second limit, a margin of 0.17 seconds that Foundry latency bursts can still exceed. Gap 12 stays open for formal release evidence: a canary-deployed revision (which the UAT does not recommend, because it would serve the canonical path to real callers), measurable groundedness and spend on the compatibility path, a second-principal token for the cross-principal case, and distinct hub and spoke connections for the runtime end-to-end check. The cross-principal case itself passed live using the existing development principal.

## Consequences

- Neither gap is closed. They are accepted for development use only and are not production release evidence.
- Runtime end-to-end validation needs a live topology with `connection_count` of at least 2, `hub_count` of at least 1 and `spoke_count` of at least 1. A temporary peering of two virtual networks yielded one peering and two spokes but no hub and still one connection, so it was not enough (the peering was created, observed, deleted and verified removed). This was a one-time, owner-delegated test and is not a precedent: creating or changing network resources still needs explicit authorization.
- The vanished-finding closure plans (23, 24, 18) are not built. The UAT marks this as to be revisited before production, so it stays an open owner decision, not a settled deferral.

## Evidence

- Pull requests: #550 (accept gap 12 as a documented dev residual), #523, #528, #531, #532, #541, #544, #547 (gap 12 fixes and analysis), #525 and #529 (closed unmerged).
- `.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-UAT.md`, tests 11 and 12.
