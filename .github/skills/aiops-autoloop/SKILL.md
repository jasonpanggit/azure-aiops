---
name: aiops-autoloop
description: Drive autonomous development end to end with GSD - roadmap intake, phase creation, design, implement, review, fix, verify, then loop on the gaps - by creating GSD phases from a reviewed plan and triggering gsd-autonomous, within this repository's delivery guardrails.
---

# Autonomous GSD development loop

Use this skill when the user wants a goal, backlog or set of verification gaps
turned into shipped, verified work with minimal supervision ("develop this
autonomously", "run the loop", "create the phases and run gsd-autonomous").
It sits **on top of** the installed GSD skills and does not replace them: it
adds the two steps GSD leaves manual (turning a goal into well-formed phases,
and deciding whether to loop again) and a set of delivery guardrails.
Invoking it is not authorization for live changes (see Guardrails).

## The loop

```
intake -> decompose -> review plan -> seed phases -> gsd-autonomous
   ^                                                     |
   |            discuss(skipped) -> plan -> plan-check -> execute
   |            -> code-review --fix -> verify -> gap closure
   |                                                     |
   +---- new gaps? -- audit (UAT / milestone) <----------+
```

`gsd-autonomous` already runs discuss -> plan -> plan-check -> execute ->
`gsd-code-review --fix` -> verification -> one gap-closure retry for every
phase it is given. This skill supplies everything around it.

## Step 0 - Preflight (always)

1. Work in a **worktree or clean checkout off `main`**, not a dirty owner
   checkout. `gsd-tools` resolves sibling git worktrees from its working
   directory when numbering phases, so run it with the target project as the
   working directory (the helper below does this).
2. `python scripts/gsd_autoloop.py preflight` must exit 0. It checks the GSD
   install and that `workflow.research`, `plan_check`, `verifier`,
   `nyquist_validation`, `code_review`, `auto_advance` and
   `security_enforcement` are on. It prints the exact
   `gsd-tools config-set ...` commands for anything missing; apply them only if
   the owner agrees, then re-run.
3. Confirm the GSD version is current (`.github/gsd-core/bin/check-latest-version.cjs --json`).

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
      "requirements": ["REQ-ID"],
      "success_criteria": ["observable, verifiable outcome", "..."],
      "decisions": ["locked decision, if any"],
      "authorization": { "live_mutation": false, "notes": "" }
    }
  ]
}
```

Rules: 1-12 phases; each phase is an independently deployable vertical slice
with at least one live-verifiable success criterion; order by dependency;
anything touching production data, identities, networking or cost needs
`live_mutation: true` **and** written owner authorization in `notes` - the
helper refuses otherwise. Prefer more, smaller phases over one large one.

## Step 3 - Review the plan, then seed

Have the plan reviewed independently before it becomes phases (a rubber-duck or
`gsd-plan-checker`-style review of goals, ordering, criteria and authorization).
Fix blockers, then:

```bash
python scripts/gsd_autoloop.py seed <plan.json> --source "<where this came from>"
```

This creates the phases (`gsd-tools phase add-batch`), fills each phase's
Goal/Requirements in `ROADMAP.md`, and writes a ready-for-planning
`NN-CONTEXT.md` per phase (acceptance criteria, locked decisions, delivery
rules, live-mutation authorization). Because CONTEXT.md exists, `gsd-autonomous`
skips its discuss step for those phases. The command prints the
`gsd-autonomous` arguments to run next.

## Step 4 - Run the phases

Invoke the `gsd-autonomous` skill with the printed arguments, for example
`--from 18 --to 20` or `--only 18`. Never run it with no range: it sweeps every
incomplete phase in the milestone (including phases awaiting human
verification) and can start expensive unrelated work.

Between phases the delivery guardrails apply (below). Stop and hand to the
owner at any blocker `gsd-autonomous` raises.

## Step 5 - Verify and decide whether to loop

After the range completes:

1. Run `/gsd-verify-work <phase>` for each phase; for acceptance steps that
   need a human, record them as pending rather than self-approving.
2. Run `/gsd-audit-uat` (and `/gsd-audit-milestone` when the milestone is
   done). Re-measure live: a phase is only done when its success criteria are
   re-checked against the running system, not when its tests pass.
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
- Stop immediately on: red CI that is not a known flake, a failed gate in a
  rollout, any unauthorized live-mutation request, or a decision only the owner
  can make.

## Ledger

Append one row per iteration to `.planning/autoloop/LEDGER.md`:
date, source, phases created (numbers), outcome per phase (shipped / residual /
escalated, with PR numbers), gaps carried forward, and what was measured live.
The ledger is how the next session resumes the loop.

## Guardrails (this repository)

- Code changes land on a branch off `main` through a pull request; merge only
  after green CI. Re-run a failed job once if its failure is in code the PR does
  not touch; fix real failures.
- Live Azure/Fabric/Foundry mutation only where the phase's CONTEXT.md says
  AUTHORIZED, through the repository's gated procedures (see the
  `aca-web-api-deploy` skill for API/web/Jobs). Read-only validation is always
  allowed. Resume of the Fabric capacity for validation is reported, never
  silent; never pause it.
- Never print secrets; never store credentials in plans, CONTEXT.md or the ledger.
- Do not edit the owner's uncommitted `.planning/` files or checkout; add new
  files via a branch/PR. Do not stage unrelated changes.
- A passing unit-test run is not verification; the loop's exit criterion is the
  phase's success criteria observed on the live system.
