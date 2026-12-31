---
phase: quick-261231-oue
plan: 01
type: execute
---

# Quick task 261231-oue: graphify policy and local index

Owner request (2026-12-31): project instructions use the graphify skill during design, planning, troubleshooting and
fixing; keep the index up to date, for example at each plan closure, instead of guessing or rescanning every turn. Owner
chose a local index covering the whole repository, not tracked in git.

## Task

- `.github/copilot-instructions.md` and the delegated policy: require the graphify skill and state when to refresh.
- `.gitignore` and `.graphifyignore`: index is local; scope excludes agent tooling and planning history.
- Remove the tracked `graphify-out/` and `web/graphify-out/`, and their two identifying-value allowlist entries.

## Verify

`graphify update .` builds; `tests/test_identifying_values_guard.py`, `tests/test_aiops_hooks.py` and
`tests/test_gsd_instruction_block.py` pass; `scripts/reconcile_gsd_block.py` reports the approved block.
