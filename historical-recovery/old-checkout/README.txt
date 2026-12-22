Historical source recovery — INACTIVE, NOT PRODUCTION-READY

This directory records the 135 pending old-checkout ledger rows, not a
production integration or readiness assessment. Source and tests are kept
separately as non-executable .txt copies at their original relative paths.
Do not run or activate them. Their dependencies and correctness are unverified.

manifest.csv identifies the original path, source HEAD and content SHA-256,
tracked state, ledger disposition, scan result and final disposition. A blank
hash means the file was intentionally not read. No-action and superseded
ledger labels were not treated as sufficient evidence to omit differing
working-tree bytes. The main comparison uses the pinned origin/main revision
in the manifest, not a live network refresh.

Some snapshots have environment-like identifiers, resource names or hosts
replaced with placeholders. They are marked preserved-sanitized in the
manifest. sha256 identifies the original; sanitized_sha256 identifies the
retained copy. Placeholders are not necessarily valid code, and sanitized
copies are not byte-identical to their source. Identifier-review categories
describe pattern-based decisions, not proof of actual tenant ownership.

The credential-like item remains withheld and was not reviewed again. The
lockfile is excluded without reading it. Scanner and sanitization results are
not proof that retained source is free of sensitive data.
