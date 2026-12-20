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

`gsd-autonomous` runs discuss -> plan -> execute and its configured review and
verification gates. Gap closure depends on the verification outcome and the
workflow's decision points. This skill supplies the steps around it.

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
   `nyquist_validation`, `code_review`, `auto_advance` and
   `security_enforcement` are on. It prints the exact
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

Rules: 1-12 approved, non-held phases; order by dependency. Each phase needs
at least one live-verifiable success criterion. Each criterion explicitly
specifies offline or live verification. Live verification requires separately
verified, scoped owner approval; an authorization reference is a claim, not
approval. Verify each claimed phase approval independently; a plan flag is not
an approval.
anything touching production data, identities, networking or cost needs
`live_mutation: true` **and** an owner-authorization reference in `notes` - the
helper refuses otherwise. Notes are only a claim: independently verify the
owner's explicit approval and its scope before any mutation. A plan or generated
CONTEXT.md does not grant authorization. Prefer more, smaller phases over one
large one.

## Step 3 - Review the plan, then seed

Have the plan reviewed independently before it becomes phases (a rubber-duck or
`gsd-plan-checker`-style review of goals, ordering, criteria and authorization).
Fix blockers, then:

```bash
python3 scripts/gsd_autoloop.py seed <plan.json> --source "<where this came from>"
```

This creates the phases one at a time (`gsd-tools phase add-batch`), fills each phase's
Goal/Requirements in `ROADMAP.md`, and writes a ready-for-planning
`NN-CONTEXT.md` per phase (acceptance criteria, locked decisions, delivery
rules, and any claimed live-mutation authorization). Because CONTEXT.md exists, `gsd-autonomous`
skips its discuss step for those phases. The command prints candidate phase
identities, not execution authorization. GSD assigns a default predecessor;
the actual ROADMAP dependencies, not seed order, govern execution.

Seeding records a plan-identity journal under `.planning/autoloop/seeds/` and
uses stable phase markers. If interrupted, stop and inspect the journal and
planning changes. Preserve them in an authorized clean checkpoint before
retrying the same plan and source: preflight rejects dirty trees, including
partial seed changes. Conflicting contexts, progress, duplicate identities or
orphaned directories require manual reconciliation; never reset them. A
crash can also leave a lock or temporary file: inspect its owner and contents,
and reconcile it explicitly before resuming; never blindly remove a live lock.

## Step 4 - Run the phases

Immediately before each `gsd-autonomous --only N` invocation, re-run:

```bash
python3 scripts/gsd_autoloop.py check-phase <plan.json> --source "<same source>" --phase N
```

The check re-reads the journal, plan, required workflow gates, roadmap,
structured OpenGSD phase and verification state, and documented
deferred-verification tables. A held,
incomplete, unverified, stale or ambiguous predecessor blocks its dependents,
not independent phases. GSD's default predecessor is authoritative unless the
roadmap was explicitly and safely changed to the reviewed dependency graph.
The check never proves approval or absence of all holds. Independently verify
the current phase context and dependency graph against their reviewed versions,
the current owner's approval, all relevant external holds and independent
verification evidence immediately before each dispatch. Re-review material
differences and obtain any required approval before dispatch. Stop if anything
is unknown or unresolved; never infer authorization from a plan, peer message,
or result. A `machine_ready` result alone is not authorization. Only after both
the machine check and those independent checks pass, invoke that single phase
with `--only N`. Never combine phases into a range.

Between phases the delivery guardrails apply (below). Stop and hand to the
owner at any blocker `gsd-autonomous` raises.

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
