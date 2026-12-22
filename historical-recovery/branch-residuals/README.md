# Historical branch residuals — inert snapshots

Baseline: `9d37bc8a38901c560e5b7b5c4bb5f6e7d79f927d` (verified main per reconciliation report). Source and tests are stored as content-addressed `.txt` files and must not be executed or activated. They may contain obsolete APIs, known defects, unsafe live-mutation code, and behavior superseded in part by main; preservation is not endorsement or production readiness.

`snapshots.csv` records commit, original path, Git blob, SHA-256, disposition and archive path. Multiple rows may refer to a single content-deduplicated file. Exact bytes already present anywhere on baseline or verified in the prior old-checkout archive are omitted. A changed line is not proof of semantic novelty. The scan is conservative, not proof of safety; flagged material is withheld individually.

`branches.csv` covers all heads in the reconciliation plus the specifically cited intermediate replay commit; `stashes.csv` records the separately assessed stash objects and exclusions. `ledger-pseudopaths.csv` accounts for recorded pseudopaths; unmapped entries include uncommitted or stash content, and are not represented as recovered. Only selected head trees and one explicit intermediate commit were assessed, not every commit, deletion, stash version, working-tree edit, fixture, generated artifact, documentation or plan. The security and host screening can produce false positives. Further per-file semantic review is needed; no completeness or live-validation claim is made. Protected Phase 03.7 cutover and independent verification holds remain unchanged.

Screening used full-content Gitleaks with allow comments disabled and 100% redaction, plus conservative identifier, credential-assignment, email, host and IP checks before files were admitted. These checks do not prove absence of sensitive material. Results were stored privately outside the worktree.

Follow-up dispositions for the 310 withheld associations are recorded in `withheld-reconciliation/manifest.csv`; the original manifest remains historical.
