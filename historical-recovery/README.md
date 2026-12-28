# Historical source recovery

This directory contains incomplete historical source snapshots for manual
review, not active implementations. The `.txt` suffix is intentional:
these files are not importable code, executable scripts, discovered tests,
Terraform configuration, or deployable Fabric model definitions. Do not
remove the suffix or move files into active source trees without reviewing
their provenance, dependencies, security properties, and compatibility with
current code.

Snapshots are grouped by their provenance, with tests kept separately from
implementation files. The accompanying manifests identify original paths,
content hashes, and known omissions. Snapshots can include old behavior that
has since changed or already been partially recovered; their presence does
not establish a defect, feature completeness, or production readiness.
Candidates were screened for sensitive content, with some snapshots redacted
and others withheld. Screening cannot guarantee the absence of sensitive data.
Snapshots retain their historical whitespace, including trailing blank lines,
where needed to preserve the recorded content hashes. These are intentional
archive-only exceptions to whitespace checks.

The `candidate-worktree-recovery-*` directories retain distinct candidate
worktree variants; `candidate-old-paths-recovery` records the subsequent OLD
checkout reconciliation. Its two test snapshots are heavily redacted and
intentionally incomplete: lines containing literals or comments were removed.
The manifests record duplicates and withheld candidates as well as snapshots.

`old-checkout-snapshot-20261228` adds the remaining snapshot-only files from
the old checkout's archived working tree that were not already retained here or
present on main (selection rules and omissions are in its `README.txt` and
`manifest.csv`). It follows the same inert `.txt`, hash and redaction
conventions; some files are sanitized or withheld.

Future work is to reconcile the retained implementations and tests against
current code, resolve the documented scope, concurrency, provenance and
semantic-model compatibility questions, and independently review any proposed
activation. Existing approval, deployment, and live-verification holds remain
unchanged. This archive is not a deployment source.
