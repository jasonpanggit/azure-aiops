Historical source recovery (old-checkout snapshot, 2026-12-28) — INACTIVE, NOT PRODUCTION-READY

This directory records the remaining old-checkout files that existed only in the
local archive commit refs/archive/old-checkout-20261228 (the old checkout's
working tree; parent bb4b1bf47d6b91b9c097e3005cc55fad0818ec65) and were not on
main or in historical-recovery. It is not a production integration or a
readiness assessment. Source and tests are kept separately as non-executable
.txt copies at their original relative paths. Do not run or activate them.
Their dependencies and correctness are unverified; for example, runtime.py
depends on modules (source_binding, monitor_evidence) that exist on main only
as inert .txt copies.

Selection used the three-way rule (snapshot, merge-base 2f29bea32 and pinned
origin/main 5d4ba11c46b52c7e47409aa6d34efe9dc69a156a, no network refresh)
over src, web, infra, scripts, tests, docs and root files. A path was
excluded when the snapshot bytes equal main, when a retained snapshot already
exists in historical-recovery (matched by content hash, including recorded
original hashes), or when at least 90% of the changed non-blank lines already
appear in the same path on main. .github/, .hermes/ and .planning/ were out of
scope (GSD tooling and planning copies; they differ from main but were not
reviewed here and remain only in the local archive commit).

manifest.csv uses the old-checkout column format. sha256 identifies the
original bytes; sanitized_sha256 identifies the retained copy when it differs.
preserved-source and preserved-test copies are byte-identical to the original.
preserved-sanitized-* copies replace UUID-form identifiers and one environment
workspace name with <REDACTED_*> placeholders, are not byte-identical, and are
not necessarily valid code. The withheld item (an exported resource listing
with tenant, workspace and item identifiers) is not retained. Terraform plan
and lock files and empty runtime lock files are excluded without reading their
contents. excluded-landed, excluded-duplicate and duplicate-of-prior-archive
rows record decisions only; no copy is added, and archive_path of a duplicate
row points to the earlier retained snapshot, relative to this directory.

Some retained files contain synthetic credential-like test literals (for
example fixture tokens); these are not real credentials. Scanner and
sanitization results are pattern-based and are not proof that retained files
are free of sensitive data. Snapshots retain their historical whitespace.
