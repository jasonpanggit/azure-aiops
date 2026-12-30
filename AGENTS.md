<!-- GSD Configuration — managed by gsd-core installer -->
# Instructions for GSD

- Use applicable GSD workflows by default for Azure AIOps engineering work, selected proportionately; a `gsd-*` command is one trigger, not a prerequisite.
- Treat `/gsd-...` or `gsd-...` as command invocations and load the matching file from `.github/skills/gsd-*`.
- Select matching existing skills and custom agents (`.github/agents`); delegate only separable work that benefits from it.
- Execute simple changes directly, and do not invoke GSD for ordinary informational conversations. An authorized implementation plan covers routine discovery, implementation, testing, review and bounded remediation without repeated approval.
- GSD is a methodology. It does not authorize protected seeding or dispatch, live cloud operations, deployments or permission changes, and does not waive human checkpoints or independent review.
- After completing any `gsd-*` command (or any deliverable it triggers: feature, bug fix, tests, docs, etc.), follow the Continuation and approval policy below instead of always prompting via `ask_user`.
<!-- /GSD Configuration -->

# Project instructions

The authoritative project policy (stack, build and test commands, conventions, Azure and security rules, continuation
and GSD workflow) is [`.github/copilot-instructions.md`](.github/copilot-instructions.md). Read it before non-trivial
work. It is the single source; this file does not repeat it beyond the summaries below.

## Continuation and approval policy

Summary of the policy in `.github/copilot-instructions.md`, which governs if they differ:

- Interactive mode: offer the next step when it is useful or when an operator decision is genuinely required.
- Autonomous and autopilot modes: continue eligible authorized work without routine operator confirmation, within the
  original scope and authorization. If no eligible work remains, report the final disposition.
- In every mode keep approval requirements, the Azure mutation and delegated-scope restrictions, independent
  verification (never self-approve), protected checkpoints and explicit operator holds.
- Autonomous execution is never authorization for an Azure, Fabric, Foundry or Entra mutation.
- After a GSD install or update, run `python3 scripts/reconcile_gsd_block.py`. An installer-restored block conflicts
  with this policy and neither can be assumed to win: restore the approved block with `--apply`. It affects only what
  depends on the conflicting rule; independently authorized work continues.
- Never run GSD with `--auto` or `--chain`, and check a phase with `check-gates` before executing it and before
  declaring it complete (see the GSD workflow section of the policy). Hooks deny a phase start or completion whose
  gate fails.

## Rules to apply even if you cannot follow the reference

These five rules are also in `.github/copilot-instructions.md`:

- Read-only by default. Do not mutate Azure, Fabric, Foundry or Entra resources, grants or deployments unless the user
  explicitly requests the mutation. Resuming or pausing a Fabric capacity is a live mutation that needs explicit
  authorization covering that action; when authorized, report a resume and never pause the capacity. Evaluate existing
  identities first and ask before creating principals or changing grants.
- Never hardcode, commit or print secrets.
- Do not use the first-party Azure CLI client (`04b07795-8ddb-461a-bbee-02f9e1bf7b46`) to request new delegated scopes
  for Microsoft-owned resources such as Power BI (`AADSTS65002`).
- Never run `gsd-autonomous` without `--from`, `--to` or `--only`.
- Do not stage unrelated or uncommitted changes, and do not discard them.
