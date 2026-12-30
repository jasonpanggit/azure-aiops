---
phase: quick-261230-mom
plan: 01
subsystem: gsd-gates
tags: [hooks, code-review, ci]
requires: []
provides:
  - "scripts/gsd_autoloop.py: check_quick and `check-gates --quick`"
  - "scripts/aiops_hooks.py: quick review receipts and the append gate"
  - "tests/test_phase_completion_gate.py: quick-row CI check"
key-files:
  created: []
  modified:
    - scripts/gsd_autoloop.py
    - scripts/aiops_hooks.py
    - scripts/aiops_hook_launcher.py
    - tests/test_aiops_hooks.py
    - tests/test_gsd_autoloop.py
    - tests/test_phase_completion_gate.py
    - .github/copilot-instructions.md
    - .github/hooks/aiops-gates.json
key-decisions:
  - "The quick gate reuses the phase review and receipt checks"
  - "Phase gates became stricter too: GSD_TOOLS spellings are gated, and renamed or non-ASCII paths are read literally"
requirements-completed: [QUICK-261230-mom]
actuals:
  tokens: 14650    # chars/4 over this task's source, test, hook and instruction diff
  tasks: 2
  commits: 18
commits: 18
plan_head_before: f41ef8f5158ef238417c8fadacc05c59385ca60c
plan_head_after: 95d823419
duration: about 11 min
completed: 2026-12-30
status: complete
---

# Quick Task 261230-mom: Receipted independent review for quick tasks

**`quick-tasks-append` is now denied without a passing, receipted review, and pull-request CI checks newly listed quick tasks the same way.**

The plan is executed. An independent `gsd-code-reviewer` run then found bypasses, which the follow-up commits fix.
The review of record is `261230-mom-REVIEW.md` (status `clean`), with its receipt.

## Commits

- `98619bafb` fix(261230-mom): require a receipted review before a quick task is listed
- `4a05e64f8` test(261230-mom): check newly listed quick tasks for a receipted review in CI
- `1a59ed7ff` fix(261230-mom): gate gsd-tools calls spelled through `GSD_TOOLS` (phase gates too)
- `734f1bfb8`, `6b09efc7c` fix(261230-mom): close the bypasses found in review
- `07fffe0b7`, `8ac304f19`, `a64acc374` test(261230-mom): correct and tighten the regression cases

## Gap closure (owner-approved decisions, 2026-12-30)

- Commits `9a98b9800`, `8dcc9df39`, `dea1ef7e7`, `9367849b6`, `fb740ebbe`, `1d266b9cb`, `c4660eecf`.
- A push, pull request creation or `task_complete` checks the files for newly recorded quick tasks and phases.
- The documentation exemption is narrowed and the stricter phase gates are kept, both as approved.
- Reviewer runs get their own snapshot. `scripts/aiops_hook_launcher.py` leaves only a gate-script repair when the
  hook crashes, after a real lockout in this session.
- Independent review ran several rounds, finding critical defects in the gap closure, including a bypass from widening
  the quoted-text allowance (`fb740ebbe`), which was removed. The review of record is `261230-mom-REVIEW.md` (status
  `clean`).
- One instruction bullet about chaining checks was added at the owner's later request; the plan had allowed none.

## Test evidence (offline)

- Six gate and guard test files passed on the finished code, apart from the quick-row check while a review was pending.
- `ruff check src tests` and the three hook scripts: clean. `check-gates --quick` passes for both quick tasks.
- Live: a push probe was denied while the review was stale or uncommitted and allowed once it was committed.
- The full backend suite was not rerun after the gap closure. A rerun of three shards before it showed
  `infra/scripts/deploy.sh` line 870 failing: on macOS `mktemp` leaves `XXXXXXXX` literal before a suffix, so parallel
  runs collide. The first run's 7 failures were in the same kind of test, but their logs were not kept. Unchanged here.

## Deviations from Plan

- `ruff check src tests scripts` still reports findings in other, untouched scripts.
- No separate RED commit.
- The gap closure also changed `scripts/aiops_hook_launcher.py` (new), `.github/hooks/aiops-gates.json` and
  `tests/test_gsd_autoloop.py`, beyond the plan's `files_modified`.

## Limitations

- Direct pushes to main are not checked: `main` has no branch protection or ruleset.
- Boundary triggers are `git push`, `gh pr create|new|merge`, `create_pull_request` and `task_complete`. A final answer
  without `task_complete` is not checked, and uncommon or obfuscated shell spellings of a push are not recognised, such
  as an unquoted `git -C $(…) push`.
- The push and CI checks read plain table rows and `- [x] **Phase N` marks. Indented or linked rows, rows under a
  sub-heading, and completion written only as status text or a table are missed; phases 03.1-03.6 and 10-13 have no
  checkbox line.
- The append hook misses some wrappers, such as `if …; then gsd_run …` and `timeout 30 gsd_run …`.
- Unmerged commits without a scope count as every quick task's own. A scopeless docs commit therefore stops the check
  of unmerged phase code for a task with no commit under its id.
- A later change to a reviewed file makes the earlier task's review stale until a new reviewer run (intended).
- The documentation exemption is judged by path, not content.
- Quoted mentions are allowed only in a single grep, rg, echo or plain `git commit` with plain quoted text. `git -C`,
  `--no-pager` or `-c` commits, heredoc messages, redirects, `$` in double quotes, comments, command prefixes and quoted
  receipt-write text can still be denied. This falls short of the plan's truth 8 as worded; it fails closed.
- A deletion-only change needs a `clean` or `fixed` review; a `skipped` review fails closed.
- Work recorded nowhere is not checked. A syntax error in `aiops_hook_launcher.py` needs a person.
- Protected human checkpoints are not technically verified: nothing proves a person approved one.

## Remaining

Publish the branch; the CI quick-row check runs on the pull request.

## Known Stubs

None.

## Self-Check: PASSED

Both commits of the plan contain only the five listed in the plan; the review follow-up touched the same files and the
gap closure added the three named under Deviations.
