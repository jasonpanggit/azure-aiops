---
phase: quick-261230-mom
plan: 01
type: execute
wave: 1
depends_on: []
files_modified:
  - scripts/gsd_autoloop.py
  - scripts/aiops_hooks.py
  - tests/test_aiops_hooks.py
  - tests/test_phase_completion_gate.py
  - .github/copilot-instructions.md
autonomous: true
requirements: [QUICK-261230-mom]
estimate:
  tokens: 60000
  raw_tokens: 60000
  tasks: 2
  confidence: low
must_haves:
  truths:
    - "`quick-tasks-append --quick-id <id>` is denied unless that task's review is clean or fixed, has no open critical or warning finding, has a committed receipt and covers the current changed files"
    - "Only plain documentation needs no review: docs/**.md or README.md, never under a dot-directory, skills or agents, and never a security, permission, policy, instruction or workflow document (owner-approved 2026-12-30); a task with no commit of its own is also checked against unmerged phase-scoped files"
    - "`quick-tasks-append` without `--quick-id` is denied when HEAD has more than 3 reviewable files"
    - "A gsd-code-reviewer run gets a receipt for a quick-task review it wrote and named, also when reviewer runs overlap"
    - "Pull-request CI fails for a newly listed quick task that does not pass the same check"
    - "Phase gates are no weaker than before (the stricter matching and path reading are owner-approved 2026-12-30), and unrelated tool calls are unchanged"
    - "A push, pull request creation or task_complete is denied while the files record a quick task or phase as newly complete without passing its gate, however they were written; removing the record always unblocks"
    - "A single grep, rg, echo or git commit that only quotes a gated command is not denied"
  artifacts:
    - "scripts/gsd_autoloop.py: check_quick and `check-gates --quick`"
    - "scripts/aiops_hooks.py: quick review receipts and the append gate"
    - "tests/test_phase_completion_gate.py: quick-row CI check"
  key_links:
    - from: scripts/aiops_hooks.py
      to: scripts/gsd_autoloop.py
      via: "the append gate calls check_quick; any exception denies"
    - from: tests/test_phase_completion_gate.py
      to: scripts/gsd_autoloop.py
      via: "newly added STATE.md rows call check_quick"
---

<objective>
Require a receipted independent review before a quick task is listed as completed, reusing the phase review mechanism.
No new hook registration, agent, framework or report. Do not edit .github/gsd-core, .github/skills/gsd-*,
.github/agents, or the aiops-autoloop dispatch hold.
</objective>

<context>
@.github/copilot-instructions.md
@scripts/aiops_hooks.py
@scripts/gsd_autoloop.py
@tests/test_aiops_hooks.py
@tests/test_phase_completion_gate.py

Execution rules:
- Scope every commit `(261230-mom)`, e.g. `fix(261230-mom): ...`. An unscoped commit would count as a change of the
  branch's other quick task, 261230-kbu.
- The edited hooks run on your own tool calls at once. Keep both scripts importable after every edit: add a function
  before adding its caller.
- Do not write a REVIEW or receipt file, and do not append the STATE.md row. The orchestrator runs the reviewer.
</context>

<tasks>

<task type="tracer" tdd="true">
  <name>Task 1: Quick-task review gate, from reviewer receipt to append denial</name>
  <files>scripts/gsd_autoloop.py, scripts/aiops_hooks.py, tests/test_aiops_hooks.py</files>
  <behavior>
    Temp git repos as in the existing tests. Add `.github/gsd-core` and `.github/skills` to `.git/info/exclude` (the
    untracked symlink and the copied delegated-policy skill must not count as changes) and set
    `refs/remotes/origin/main` to the setup commit with `git update-ref`.
    - Code commit scoped `(<id>)`: append denied for a missing review. After a subagentStart/subagentStop reviewer run
      writes `<id>-REVIEW.md` and review plus receipt are committed: allowed. A commit scoped to another quick id is
      not demanded.
    - Only Markdown outside .github/ changed: allowed without a review.
    - No `--quick-id`: 3 reviewable files in HEAD pass, 4 are denied with a message naming /gsd-quick.
    - `--quick-id "${quick_id}"` with no assignment in the command: denied.
    - `--quick-id` present but missed by the capture (e.g. after `--task $(printf 'a;b')`): denied.
    - No files under this id, but an unmerged `fix(03.7)` code commit: denied.
    - Searching for the string `quick-tasks-append` stays silent (one line in the existing unrelated-calls test).
    Do not repeat the phase negative cases (status, findings, stale or edited review).
  </behavior>
  <action>
gsd_autoloop.py:
1. Move the history loop and the dirty/untracked collection of `_phase_changes` into a helper taking the git revision
   range and a predicate on the scope. `_phase_changes` keeps its exact current behaviour.
2. Move the exclusion filter of `_changed_sources` into `_reviewable(names)`.
3. Add `check_quick(root, quick_id)` returning `quick`, `passed`, `problems`. The id must fully match
   `\d{6}-[a-z0-9]+` and have exactly one `.planning/quick/<id>-*` directory, else raise LoopError. Changed files come
   from the whole HEAD history: commits scoped to this id count; commits scoped to another quick id or a phase are
   excluded; unscoped commits count while not on origin/main (all of them if origin/main cannot be resolved, as the
   phase path does); plus uncommitted and untracked. Treat a `(quick-<id>)` scope as `(<id>)` in this path only, so
   that `docs(quick-...)` and `fix(quick-...)` commits are attributed correctly. Apply `_reviewable`. If nothing is
   left, use instead the reviewable files of unmerged phase-scoped commits (same helper over `origin/main..HEAD`, or
   `HEAD` if unresolvable), so an empty attribution cannot pass over them. If the set is then empty, or every name
   ends `.md` and does not start `.github/`, pass. Otherwise return `_review_problems` for `<dir>/<id>-REVIEW.md`
   with the changed files that still exist (deletions alone still need a review; add no special path for them).
4. `check-gates`: `--phase` and `--quick` in a required mutually exclusive group. `--stage` is required with `--phase`
   only (`parser.error`). Exit codes as today. Add `--quick` to the module docstring line for check-gates.

aiops_hooks.py:
5. Extend `REVIEW_FILE` and `_reviews` to `.planning/quick/*/<quick_id>-REVIEW.md`. The rest of receipt recording is
   reused.
6. Add a `GSD_CALL`-based pattern for `quick-tasks-append` whose argument capture skips over quoted strings and
   backslash-newlines, so a `;`, `|`, `&` or newline inside `--task` cannot hide a later `--quick-id`. Split the
   captured text with `shlex` (join continuation lines first; a parse error denies). Accept `--quick-id X` and
   `--quick-id=X`; resolve a shell variable only from an assignment in the same command, as `_phase_argument` does.
7. When the command contains `--quick-id` anywhere: deny unless `check_quick` passes for the captured id; no captured
   literal id, or any exception, denies. The reason lists the problems and says: run a gsd-code-reviewer agent that writes `<quick_id>-REVIEW.md` in the task directory, commit it
   with its receipt, then append. This matters because gsd-quick reviews only with `--full` and its final commit omits
   both files.
8. When the command does not contain `--quick-id`: take HEAD's files with `git log -1 -m --first-parent --format= --name-only HEAD`; deny when
   `_reviewable` leaves more than 3, saying to use /gsd-quick (fast.md's existing rule). Any exception denies.
9. Update the module docstring. Every other command stays silent.
  </action>
  <verify>
    <automated>.venv/bin/python -m pytest tests/test_aiops_hooks.py tests/test_gsd_autoloop.py -q && .venv/bin/python -m ruff check src tests scripts</automated>
  </verify>
  <done>The new cases and all existing hook and autoloop tests pass; ruff is clean.</done>
</task>

<task type="auto">
  <name>Task 2: CI backstop and the one-sentence policy</name>
  <files>tests/test_phase_completion_gate.py, .github/copilot-instructions.md</files>
  <action>
In the existing test module, move the merge-base lookup, with its CI assert and local skip, into a helper used by both
tests; only the phase test falls back to `replaced_commit`. Add `test_newly_listed_quick_tasks_pass_the_review_gate`,
a pull-request-boundary check that returns without checking when HEAD is the merge base (push to main): collect quick ids
from the first cell of rows inside the "Quick Tasks Completed" section of `.planning/STATE.md`, at the base and in the
working tree; run `autoloop.check_quick` for each newly added id; record a `LoopError` as that id's failure; require
node as the phase test does. Ordinal fast-path rows have no quick id and are ignored. Update the module docstring.

In .github/copilot-instructions.md, outside the managed GSD block, add one bullet under "GSD workflow" after the phase
code-review bullet: "For a gsd-quick task that changes code, the independent review is a `gsd-code-reviewer` run that
writes `<quick_id>-REVIEW.md`; it replaces, not adds to, the rubber-duck review, because only its receipt can be
checked." No other instruction edits.

The new CI test is expected to FAIL for 261230-kbu until a gsd-code-reviewer run produces its review and receipt. Do
not skip, xfail, allow-list or weaken it, and do not produce that review yourself.
  </action>
  <verify>
    <automated>.venv/bin/python -m pytest tests/test_aiops_hooks.py tests/test_gsd_autoloop.py tests/test_phase_completion_gate.py tests/test_gsd_instruction_block.py -q --deselect tests/test_phase_completion_gate.py::test_newly_listed_quick_tasks_pass_the_review_gate && .venv/bin/python -m ruff check src tests scripts</automated>
  </verify>
  <done>The deselected command passes; run alone, the new test fails naming only 261230-kbu, for the missing review.</done>
</task>

</tasks>

<threat_model>
| Threat ID | Category | Component | Severity | Disposition | Mitigation Plan |
|-----------|----------|-----------|----------|-------------|-----------------|
| T-261230mom-01 | Spoofing | review receipt | high | mitigate | Existing receipt-write denial and reviewer-run binding apply to quick reviews |
| T-261230mom-02 | Tampering | `--task` text hiding `--quick-id` | medium | mitigate | Quote-aware capture and `shlex`; unparseable input denies |
| T-261230mom-03 | Elevation | omitting `--quick-id`, or appending outside the hook | medium | accept | 3-file limit on HEAD and pull-request CI on quick rows; owner-bounded design |
</threat_model>

<limitations>
- Direct pushes to main are not checked for quick rows: the CI check applies at the pull-request boundary only.
- A deletion-only change needs a `clean` or `fixed` review, as at the phase gate. The reviewer cannot list deleted files
  and may report `skipped`, which is denied (fails closed). It can be asked to review the deletion diff.
</limitations>

<verification>
Offline only; no `uv sync` or `uv run`, no cloud calls.
1. `.venv/bin/python -m pytest tests/test_aiops_hooks.py tests/test_gsd_autoloop.py tests/test_phase_completion_gate.py tests/test_gsd_instruction_block.py`
   Before the 261230-kbu receipt exists, exactly one failure is expected: the quick-row CI test.
2. `.venv/bin/python -m ruff check src tests scripts`

After execution (orchestrator, not the executor): run the gsd-code-reviewer runs one at a time: 261230-kbu, commit its
review with its receipt, then 261230-mom, likewise. Append the mom row through `quick-tasks-append --quick-id`, then
rerun command 1 with no failures expected.
</verification>

<success_criteria>
All must_haves hold, and command 1 passes completely once both reviews are receipted and committed.
</success_criteria>

<output>
Create `.planning/quick/261230-mom-enforce-independent-review-receipts-for-/261230-mom-SUMMARY.md` with `status: complete`, repeating the limitations.
</output>
