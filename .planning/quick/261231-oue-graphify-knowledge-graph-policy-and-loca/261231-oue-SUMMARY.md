---
phase: quick-261231-oue
plan: 01
status: complete
requirements-completed: [QUICK-261231-oue]
key-files:
  created:
    - .graphifyignore
    - .github/hooks/graphify.json
  modified:
    - .github/copilot-instructions.md
    - .github/skills/aiops-delegated-policy/SKILL.md
    - .gitignore
    - .planning/config.json
    - tests/test_identifying_values_guard.py
---

# Quick Task 261231-oue: graphify policy and local index

Project and delegated-agent instructions require the graphify skill for design, planning, troubleshooting and fixing,
name the commands for each activity, and say when to refresh the index. GSD's graphify support is enabled and a
session-start hook refreshes the index. The index is local and git-ignored; the tracked `graphify-out/` and
`web/graphify-out/` are removed.

## Evidence

- `graphify update .`: built in 53 s, 36,326 nodes.
- `tests/test_identifying_values_guard.py`, `tests/test_aiops_hooks.py`, `tests/test_gsd_instruction_block.py` pass;
  `scripts/reconcile_gsd_block.py` exits 0.
- Independent review (`261231-oue-REVIEW.md`): the first pass's three info findings are fixed in the instructions.
