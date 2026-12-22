# Withheld-candidate reconciliation

`manifest.csv` accounts for the 310 withheld associations in the original `../snapshots.csv`; it does not overwrite that historical manifest. Candidate source commit, path and Git blob identify provenance. Original and sanitized SHA-256 values are recorded only for inspected, non-credential-flagged candidates. Files under `tests/` are inert `.txt` snapshots, not runnable tests. Each preserved sanitized blob received an individual offline Gitleaks stdin scan; no directories or excluded files were scanned. The private scan-results ledger is outside the worktree.

Disposition definitions:
- `preserved-synthetic-public-unchanged`: conservative checks found only reserved synthetic IDs, example addresses or explicitly recognized public hosts; bytes were unchanged.
- `preserved-redacted-unknown`: unknown UUIDs, addresses, resource path components, emails or hosts were replaced with synthetic placeholders. Unknown does not establish a real tenant or actual secret.
- `duplicate-main`, `duplicate-original-existing`, `duplicate-sanitized-existing`, `duplicate-sanitized-recovered`: identical bytes already exist at the named source or archive; no duplicate is stored.
- `not-inspected-credential-or-suspect-path`: a prior credential flag or suspect pathname applied; no Git blob was opened.
- `not-inspected-non-test-provenance`: no independent proof of synthetic context; source was not opened.
- `withheld-automated-credential-indicator`, `withheld-automated-environment-indicator`: an automated precheck read a previously unflagged blob and stopped on an indicator; no manual content review, scanner, original hash or content persistence followed. An indicator is not proof of an actual credential or environment-specific value.
- `withheld-residual-environment-indicator`: a conservative postcheck flagged the sanitized candidate; its archive copy was removed.
- `not-inspected-size`, `not-inspected-binary`, `not-inspected-non-utf8`, `blocked-git-object`: format or access prevents safe recovery.
- `withheld-sanitized-scan-finding`, `withheld-sanitized-scan-error`: sanitized bytes were not admitted.

All public-host allowlisting and regex redaction are conservative heuristics, not proof of privacy. Redaction can change syntax, semantics and relationships; snapshots must never be treated as operational code or evidence of behavior, and original values cannot be reconstructed from them. Historical defects, provenance, true novelty and Phase 03.7 cutover and independent verification remain unresolved. Other intermediate commits and dirty worktrees remain out of scope.
