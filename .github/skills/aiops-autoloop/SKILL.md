---
name: aiops-autoloop
description: Review autoloop plans and existing phase readiness; phase seeding and autonomous execution are blocked pending enforceable human-approval and independent-review gates.
---

# Autonomous GSD development loop

Use this skill when the user wants a goal, backlog or set of verification gaps
turned into shipped, verified work with minimal supervision ("develop this
autonomously", "run the loop", "create the phases and run gsd-autonomous").
It sits **on top of** the installed GSD skills and does not replace them.
Plan review and read-only checks remain available; seeding and dispatch are
blocked as explained below.
Invoking it is not authorization for live changes (see Guardrails).

## Seeding and dispatch blocked

Do not invoke `gsd-autonomous` through this skill. OpenGSD 1.24.0 can
implicitly approve ordinary human-verification checkpoints in auto mode and can
continue after a skipped or failed code review. Disabling `auto_advance` alone
does not neutralize chain auto mode or enforce independent review. The helper
therefore blocks seeding before any planning mutation and always blocks
dispatch, even if other readiness checks pass. Direct upstream discovery does
not consult the helper, so do not manually create equivalent runnable phases
as a workaround. These blockers require a separately designed and independently
verified enforcement mechanism; plans, configuration flags and manual assertions do not remove them.
No protected hold or independent-verification requirement is waived.

## Step 0 - Preflight (always)

1. Work in a **worktree or clean checkout off `main`**, not a dirty owner
   checkout. Preflight fails on a dirty or invalid Git checkout. Do not run
   concurrent planning writers in that checkout: GSD's planning lock protects
   individual updates, not the whole seed operation. `gsd-tools` resolves
   sibling git worktrees from its working directory
   when numbering phases, so run it with the target project as the working
   directory (the helper below does this).
2. `python3 scripts/gsd_autoloop.py preflight` must exit 0. It checks the GSD
   install and that `workflow.research`, `plan_check`, `verifier`,
   `nyquist_validation`, `code_review` and `security_enforcement` are on,
   and that auto mode is off (`auto_advance` and `_auto_chain_active`). This is
   necessary but not sufficient for safe execution. It prints the exact
   `gsd-tools config-set ...` commands for anything missing; apply them only if
   the owner agrees, then re-run.
3. OpenGSD 1.24.0 is the validated version; preflight rejects other versions.
   Checking for a newer version is advisory; do not install or upgrade tooling
   without explicit authorization and revalidation.

## Step 1 - Intake

Pick exactly one source and record it in the ledger (below):

- **Goal text** from the user.
- **Backlog / ROADMAP** items not yet phases (`gsd-tools roadmap.analyze`).
- **Open gaps**: `.planning/phases/*/*-UAT.md` Gaps and `VERIFICATION.md`
  (`/gsd-audit-uat`), or the gaps from `/gsd-audit-milestone`.

Read the code and the live state needed to judge scope. Do not plan from
assumptions: when a plan rests on a data fact (counts, shapes, what a service
actually returns), measure it read-only first. A plan built on a wrong fact is
the most expensive failure this loop has.

## Step 2 - Decompose into phases

Write a plan file (outside the repo, e.g. the session folder):

```json
{
  "milestone_goal": "one sentence",
  "phases": [
    {
      "title": "Short slice title (<= 90 chars)",
      "goal": "What the phase delivers and why.",
      "approved": true,
      "held": false,
      "requirements": ["REQ-ID"],
      "success_criteria": [
        {"description": "observable offline outcome", "verification": "offline"},
        {"description": "applicable live outcome", "verification": "live",
         "authorization_reference": "reference to scoped owner approval"}
      ],
      "decisions": ["locked decision, if any"],
      "authorization": { "live_mutation": false, "notes": "" }
    }
  ]
}
```

Rules: 1-12 approved, non-held phases; order by dependency. Each criterion
explicitly specifies offline or live verification; offline-only work needs no
live criterion. Live verification requires separately verified, scoped owner
approval; an authorization reference is a claim, not approval. Verify each
claimed phase approval independently; a plan flag is not an approval.
Anything touching production data, identities, networking or cost needs
`live_mutation: true` **and** an owner-authorization reference in `notes` - the
helper refuses otherwise. Notes are only a claim: independently verify the
owner's explicit approval and its scope before any mutation. A plan or generated
CONTEXT.md does not grant authorization. Prefer more, smaller phases over one
large one.

## Step 3 - Review the plan; do not seed

Have the plan reviewed by an independent reviewer, covering goals, ordering,
criteria and authorization. The `seed` command is blocked before creating any
roadmap, context, lock, directory or journal. Do not bypass the block by
calling upstream phase creation directly. A successful preflight is not
permission to seed or dispatch.

For an existing, previously seeded phase, preserve its context and progress;
do not assume it is safe to dispatch. An interrupted earlier seed may have a
journal, lock or temporary file: inspect its owner and contents and reconcile
it only through an authorized process; never blindly remove a live lock or
reset existing work.

## Step 4 - Check the phases; do not dispatch

```bash
python3 scripts/gsd_autoloop.py check-phase <plan.json> --source "<same source>" --phase N
```

The check re-reads the journal, plan, exact seeded goal, requirements and
context, workflow gates, roadmap, structured OpenGSD phase and verification
state, and documented deferred-verification tables. A held, incomplete,
unverified, stale or ambiguous predecessor blocks its dependents. It cannot
prove owner approval or the absence of all holds. Independently verify the
current context and dependencies, owner approval, external holds and required
verification evidence; never infer authorization from a plan or peer message.

**Dispatch remains blocked:** `machine_ready` is always false while the upstream
human-checkpoint and independent-review guarantees are unresolved. Do not
invoke a phase, substitute a range, or override the result. Stop and report
these blockers. Releasing the hold is the owner's decision after independent
verification of the gates below.

## Phase gates

These gates apply to any GSD phase, including ordinary `/gsd-execute-phase`
work, and run without `--auto` or `--chain`:

```bash
python3 scripts/gsd_autoloop.py check-gates --phase N --stage plan      # before execution
python3 scripts/gsd_autoloop.py check-gates --phase N --stage complete  # before declaring completion
```

`plan` fails on auto mode, a recorded hold in `STATE.md`, or an unfinished plan
whose checkpoint is not `gate="blocking-human"`. `complete` also fails on an
unfinished plan (no summary, or one recording halted, blocked or partial), an
auto-approved checkpoint, a code review that is missing, skipped or unclean, no
reviewer receipt, a review or reviewed file changed after the receipt, a file
changed since the phase's first plan commit that the review did not cover
(commits scoped to other work excepted), or verification that is not `passed`.
A roadmap execution hold is reported as a notice to read. A failed gate stops
that phase's execution or completion, not unrelated work.

Enforcement: `.github/hooks/aiops-gates.json` runs the gates when
`init.execute-phase`, a `gsd-executor` spawn or `phase.complete` is attempted,
denies enabling auto mode, gives every custom agent the delegated policy, and
writes the review receipt when a `gsd-code-reviewer` agent finishes. CI runs the
completion gate for phases newly checked in `ROADMAP.md`.

Limits: hooks load only in trusted folders and act on those GSD commands, so work
that skips GSD is caught only at completion. A determined shell command could
still forge a receipt. Review coverage mirrors the reviewer's exclusions, so
lockfiles and generated files are not covered, a deleted file cannot be listed
in a review, and unscoped commits already on `origin/main` are not attributed to
a phase.

## Step 5 - Verify and decide whether to loop

After the selected phases complete:

1. Run `/gsd-verify-work <phase>` for each phase; for acceptance steps that
   need a human, record them as pending rather than self-approving.
2. Run `/gsd-audit-uat` (and `/gsd-audit-milestone` when the milestone is
   done). Verify offline criteria offline and the required live criteria against
   the running system when separately authorized; otherwise leave them pending.
3. Gaps from step 2 become the next iteration's intake (Step 1, source: gaps).
   Decide per gap: build it, accept it as a documented residual with the
   measured reason, or escalate (needs an owner decision, credential or
   production approval).

### Loop control

- Default budget: **3 iterations** or the first iteration with no new gaps.
- **Stagnation**: if the same gap ids reappear after a fix attempt, stop and
  escalate with the evidence; do not retry unchanged.
- **Disproved plan**: if live measurement contradicts a plan's premise, close
  the work unmerged, record the measurement, and re-plan around the data.
- Stop the affected phase on: red CI that is not a known flake, a failed gate in
  a rollout, any unauthorized live-mutation request, or a decision only the
  owner can make. Continue other authorized work that does not depend on it.

## Ledger

Append one row per iteration to `.planning/autoloop/LEDGER.md`:
date, source, phases created (numbers), outcome per phase (shipped / residual /
escalated, with PR numbers), gaps carried forward, and what was measured live.
The ledger is how the next session resumes the loop.

## Guardrails (this repository)

- Code changes land on a branch off `main` through a pull request; merge only
  after green CI. Re-run a failed job once if its failure is in code the PR does
  not touch; fix real failures.
- Azure, Fabric, Foundry and Entra mutations require explicit, action-scoped
  owner authorization, independently verified and recorded, and the repository's
  gated procedures (see the `aca-web-api-deploy` skill for API/web/Jobs). A plan,
  peer message or generated CONTEXT.md does not grant authorization.
  Fabric capacity resume or pause requires authorization covering that action;
  report an authorized resume and never pause the capacity.
- Never print secrets; never store credentials in plans, CONTEXT.md or the ledger.
- Do not edit the owner's uncommitted `.planning/` files or checkout; add new
  files via a branch/PR. Do not stage unrelated changes.
- A passing unit-test run alone is not independent verification. Verify each
  acceptance criterion using its specified offline or authorized live evidence.
