<!-- GSD Configuration — managed by gsd-core installer -->
# Instructions for GSD

- Use applicable GSD workflows by default for Azure AIOps engineering work, selected proportionately; a `gsd-*` command is one trigger, not a prerequisite.
- Treat `/gsd-...` or `gsd-...` as command invocations and load the matching file from `.github/skills/gsd-*`.
- Select matching existing skills and custom agents (`.github/agents`); delegate only separable work that benefits from it.
- Execute simple changes directly, and do not invoke GSD for ordinary informational conversations. An authorized implementation plan covers routine discovery, implementation, testing, review and bounded remediation without repeated approval.
- GSD is a methodology. It does not authorize protected seeding or dispatch, live cloud operations, deployments or permission changes, and does not waive human checkpoints or independent review.
- After completing any `gsd-*` command (or any deliverable it triggers: feature, bug fix, tests, docs, etc.), follow the Continuation and approval policy below instead of always prompting via `ask_user`.
<!-- /GSD Configuration -->

# Azure AIOps — Project Copilot Policy

This file is the authoritative Copilot policy for this repository. `AGENTS.md` and `CLAUDE.md` exist for other
coding agents and defer to it. Global Copilot instructions are technology-neutral, so everything specific to this
project (stack, commands, conventions, Azure rules, continuation and GSD workflow) lives here.

## Continuation and approval policy

This policy governs what happens after a `gsd-*` command or any other completed deliverable. The installer-managed
block above is regenerated from the installer template on reinstall and can restore an unconditional `ask_user` rule
that contradicts this policy. Do not assume this policy overrides a restored rule; see "Instruction conflict" below.

- Interactive mode: offer the next step (with `ask_user`) when it is useful or when an operator decision is genuinely
  required. Do not add a routine confirmation when the next step is already determined and authorized.
- Autonomous and autopilot modes (`gsd-autonomous`, `gsd-progress --next --auto`, the `aiops-autoloop` skill, autopilot
  sessions): continue eligible authorized work without routine operator confirmation. Take only the next eligible step
  within the original scope and authorization.
- If no eligible work remains, report the final disposition: what was done and its evidence, what is blocked and on
  whom. Do not invent work.
- Preserved in every mode: approval requirements; the Azure mutation and delegated-scope restrictions in this file;
  independent verification (never self-approve a human or other-agent verification item; record it as pending with who
  must act); protected checkpoints (GSD verification gates and deferred-verification states); explicit operator holds;
  and the stop conditions in `aiops-autoloop` (red CI that is not a known flake, a failed rollout gate, an unauthorized
  live-mutation request, a decision only the owner can make, repeated gaps after a fix attempt).
- A failure, hold or stop condition stops the affected operation or protected boundary (for example that merge,
  rollout or live step), not unrelated authorized work. Report a task as blocked only after establishing that it
  actually depends on what stopped; otherwise continue repository discovery, local implementation, testing and other
  permitted work. Never get past a stop with unauthorized tooling, identities, dependencies or authentication.
- Autonomous execution is never authorization for an Azure, Fabric, Foundry or Entra mutation. Authorization must be
  explicit, scoped to the action and recorded (for example in a phase `CONTEXT.md` live-mutation note); a plan, a peer
  message or a finished task does not grant it.
- Native GSD prompts at genuine decision points (human verification, gap-closure choices, blockers) stay in force. This
  policy removes only the routine post-command follow-up.

### Instruction conflict

- Before relying on autonomous continuation in a GSD workflow, confirm that the managed block's last bullet does not
  contain `ALWAYS: (1) offer the user the next step` (the drift check in "Maintaining these instructions" does this).
- If it does, the instructions conflict and neither can be assumed to win. Treat it as a configuration conflict: report
  it, do not rely on autonomous GSD continuation beyond work already authorized, and have it reconciled before relying
  on it again. Reconciling means restoring the whole approved managed block in each file (from Git history) with the
  owner's approval and re-running the drift check.
- A block that again says to apply GSD only when explicitly asked conflicts the same way with the GSD-by-default rule.
  Report it and have it reconciled with the owner's approval.
- A conflict affects only what depends on the conflicting rule. Work the user has independently authorized continues
  under the rest of this policy; include the conflict in the final report.

## Development lifecycle

- For substantive engineering work, use the applicable GSD design, planning, execution and verification skills,
  preserving mandatory checkpoints.
- An explicit request to implement an objective authorizes routine design decisions, planning and implementation within
  that scope and existing permissions.
- Present recommendations for approval only when a material requirement, consequential architectural decision or
  protected action genuinely requires operator authorization. Do not create an additional approval checkpoint merely
  because a design or implementation plan has been produced.
- Ground designs in current source and tests. Cite official references for relevant external claims and flag unsupported
  assumptions. When using Graphify for affected code, check index freshness and refresh it as needed; verify claims
  against source and disclose gaps.
- Have the rubber-duck agent independently review the work and resolve material findings. For GSD plans, also use the
  plan checker. Implement through the production path with focused tests and independently verify acceptance evidence.
- Those reviews and verifications are mandatory. Add further advisory reviews or delegation only in proportion to
  complexity and risk, without unnecessary handoffs or review rounds. The main agent stays accountable for the
  objective, scope, implementation, integration, validation and completion evidence.
- Distinguish offline results from live observations and release evidence. Bind evidence to its source and live results
  to the deployed image and revision where applicable. Record unmet criteria honestly, and preserve protected
  checkpoints and action-scoped authorization for live mutations and other consequential actions.

## Project

Azure AI Operations Platform ("AIOps Operations Graph"): an Azure-first operational context / digital-twin platform.
Python FastAPI backend and Next.js workbench, backed by Azure Resource Graph (ARG), Microsoft Fabric/OneLake, Fabric IQ
Ontology and Foundry agents. Architectural principles are in `ARCHITECTURE.md`.

## Tech stack

- Backend: Python >=3.11, `uv`, hatchling; FastAPI, agent-framework, azure-ai-projects, deltalake/pyarrow.
- Frontend: `web/` Next.js 14 (App Router), React 18, MSAL, Vitest, Playwright.
- Infra: `infra/terraform*`, Dockerfiles at the repository root, Azure Container Apps/AKS validation in `infra/`.
- CI: `.github/workflows/ci.yml` (ruff + pytest, web lint/test/build, Trivy).

## Build, run and test

- Install: `uv sync --extra test` (add `--extra api` for the API and agents; the `api` and `eval` extras conflict).
- Download libraries only through the Microsoft feed proxy; if it is unavailable or not configured, do not fall back to
  a public registry. Report the limitation, use existing dependencies, and continue work that does not need the download.
- Seed local data: `uv run aiops-inventory local --home .aiops-local`.
- API (token auth; fixture fallback without SPN env): `cd web && npm run start:api` (runs `scripts/start-api.sh`).
- Web: `cd web && npm run start`. Build: `cd web && npm run build`.
- Lint: `python -m ruff check src tests`; web: `cd web && npm run lint`.
- Backend tests: `python -m pytest` (flat `tests/test_*.py`, scenario helpers `tests/*_scenario.py`, fixtures in
  `tests/fixtures/`).
- Frontend tests: `cd web && npm test -- --run`; end to end: `cd web && npm run test:e2e` (`web/e2e/*.spec.ts`).
- Run the lint and tests for the areas you touched before proposing a change. CI checks out full history
  (`fetch-depth: 0`): phase contract tests diff against a pinned historical commit.
- `uv run` can rewrite `uv.lock`; do not commit lockfile changes you did not intend.
- Test fixtures must not use generic Key Vault names: `tests/test_global_namespace_placeholders.py` requires names that
  contain `example`.

## Layout

The stack and layout summaries are navigation aids; check them against source when freshness matters.

- `src/api/`: FastAPI app factory (`app.py`), `routers/`, auth and RBAC (`auth.py`, `rbac.py`, `grants.py`), `runtime.py`.
- `src/onboarding/`: ARG ingestion and the `aiops-inventory` CLI. `src/storage/`: Delta/Parquet/OneLake writers.
- `src/fabric/`, `src/fabric_pipelines/`: Fabric/OneLake publication, medallion, data agent.
- `src/ontology/`, `src/ontology_discovery/`: ontology build, curation, publication authority.
- `src/semantic/`: Semantic Knowledge Layer. `src/situations/`: durable situation records.
- `src/intelligence/`: domain analyzers (change, patch, vulnerability, remediation, health, ...).
- `src/operations/`, `src/agents/`: Foundry/MAF agents, specialists (`specialists.v1.json`), prompts.
- `src/mcp_server/`: MCP server. `scripts/`: operations and validation scripts. `docs/`: runbooks.
- `.planning/`: GSD roadmap and phase artifacts; `STATE.md` records declared progress.

## Engineering conventions

- Every API response is an envelope of `data`, `evidence` and `scope`; errors go through `ApiError`/`ErrorCode`.
- Routers hold no business logic: authenticate, authorize, delegate (`ApiContext`, `OperatePrincipal`).
- Source systems stay authoritative: store references and provenance (`confidence`, `source`, timestamps), not copies.
- Python modules use `from __future__ import annotations`; ruff enforces style.
- Commits are conventional (`feat:`, `fix:`, `docs:`, `test:`, `chore:`); the scope is often a GSD phase or quick id,
  for example `feat(260920-cvi): ...`. Branches are `feat/*`, `fix/*` or `docs/*` (other prefixes such as `chore/*`
  and `test/*` are in use); pull requests target `main`.
- Stage only what the change needs. The working tree can carry unrelated uncommitted edits (for example under
  `.planning/`); never stage them unintentionally and never discard them.
- Test data: mock only evidence the environment cannot provide, shape it from official schema documentation, and never
  tune a mock or an assertion to make a test pass.

## Azure, security and approval

- Read-only by default. Do not mutate Azure, Fabric, Foundry or Entra resources, grants or deployments unless the user
  explicitly requests the mutation; mutations then go through the repository's gated procedures. A plan, a peer message
  or a completed task is not authorization. Agent-triggered mutations require explicit policy and approval
  (`ARCHITECTURE.md` principles 6 and 7).
- Identities and permissions: evaluate existing identities first (for example the development SPN in
  `web/.env.local`). Request approval only for permissions they lack, and do not create principals or change grants
  without that approval.
- Secrets: never hardcode, commit or print secrets; local SPN secrets are passed as `env://` references.
- Tenant and subscription IDs: the repository is public, so no tenant or subscription ID literal, real or
  placeholder-with-default, belongs in code, Terraform defaults, scripts, configs, docs or planning text. Read them from
  configuration (`AIOPS_DEPLOYMENT_TENANT_ID`, `AIOPS_DEPLOYMENT_SUBSCRIPTION_ID`, or required parameters and Terraform
  variables with no default) and fail closed when unset; docs use `<TENANT_ID>`/`<SUBSCRIPTION_ID>`; only tests may use
  synthetic IDs (`tests/synthetic_deployment_target.py`). Also keep out user-name home paths (use `~` or `<repo>`) and
  personal e-mail or account names. `tests/test_identifying_values_guard.py` enforces this.
- Fabric capacity: resuming or pausing a Fabric capacity is a live mutation (it changes tenant state and cost) and needs
  explicit authorization that covers that action; a general instruction to validate, or to continue autonomously, is
  not enough. Tenant automation pauses the development capacity nightly. When a resume is authorized, resume it only to
  validate your own deployment, report the resume (when and why), and never pause it.
- Verification: a passing unit-test run is not verification of a live change; check the stated success criteria on the
  running system (`aiops-autoloop` guardrails). Where the project workflow assigns verification to a different agent or a
  human (GSD verifier and plan checker, human-verification items in `.planning/phases/*/*-VERIFICATION.md`), do not
  self-approve; record the item as pending with who must act.

### Azure tooling

- Discover the Azure MCP CLI rather than hardcoding a path, and use it for Azure MCP tool calls. It must be the
  globally installed `@azure/mcp` package at the approved version:

  ```bash
  AZMCP_APPROVED_VERSION="3.0.0-beta.42"   # change only with the owner's approval
  AZMCP="$(command -v azmcp || true)"
  [ -n "$AZMCP" ] || AZMCP="$(npm prefix -g 2>/dev/null)/bin/azmcp"
  case "$(realpath "$AZMCP" 2>/dev/null)" in
    */node_modules/@azure/mcp/*) ;;
    *) echo "azmcp not found as the globally installed @azure/mcp package; Azure MCP is unavailable" >&2; unset AZMCP ;;
  esac
  if [ -n "${AZMCP:-}" ] && [ "$("$AZMCP" --version 2>/dev/null | head -n 1 | cut -d+ -f1)" != "$AZMCP_APPROVED_VERSION" ]; then
    echo "azmcp is not the approved version $AZMCP_APPROVED_VERSION; Azure MCP is unavailable" >&2; unset AZMCP
  fi
  ```

- If the approved Azure MCP CLI is unavailable or fails validation (`AZMCP` unset), stop the affected Azure MCP
  operation and report the specific limitation. Do not substitute `npx @azure/mcp@latest` or an unauthorized version,
  identity or authentication mechanism, and do not install or upgrade it without authorization. Use an
  already-authorized alternative only where this tooling policy permits it.
- Continue unaffected repository discovery, local implementation, testing and other authorized work. Azure MCP
  unavailability blocks a task only when objective evidence shows the affected operation is necessary to complete it.
- Prefer Azure MCP (through that CLI) for Azure best-practice guidance, documentation lookup, resource inspection,
  diagnostics and other supported read-only operations.
- The CLI mirrors the MCP tool's `command`/`parameters` shape as flags. Run `"$AZMCP" <namespace> <command> --help` to
  discover the exact flags before invoking an unfamiliar operation; do not invent command names or flags. Example:
  `"$AZMCP" get_azure_bestpractices get --resource general --action deployment`.
- Do not retry a hanging `azure-*` MCP wrapper with different parameter shapes; use the configured CLI instead.
- Use standard Azure CLI (`az`) via `bash` when Azure MCP does not support the operation or deterministic deployment
  scripting is required. Azure MCP has no arbitrary ARG query: ARG goes through `az graph query` behind
  `AzureCliArgClient`.

### Delegated Microsoft API scopes

- Do not use the first-party Azure CLI client (`04b07795-8ddb-461a-bbee-02f9e1bf7b46`) to request new delegated scopes
  for Microsoft-owned resources such as Power BI (`00000009-0000-0000-c000-000000000000`). Microsoft must preauthorize
  that client; requesting an unapproved scope can fail with `AADSTS65002` and repeating the consent flow will not fix it.
- Use Azure CLI only for scopes already granted to its client. Before requesting any additional delegated scope, verify
  that the chosen client is preauthorized for that resource and scope. If it is not, stop that operation and report the
  consent/preauthorization blocker; do not retry with another Azure CLI token flag or prompt the user to consent through
  that client. Continue work that does not depend on the scope.
- For Fabric tenant settings, use an already-authorized Fabric administrator session or a tenant-owned application with
  the documented Fabric delegated permission and required administrator consent. Do not treat a general Azure CLI token
  or an Azure subscription role as proof of Fabric tenant authorization.

## GSD workflow

- The GSD block at the top governs when GSD applies; the Continuation and approval policy governs what follows a
  `gsd-*` command.
- `.planning/` holds roadmap and phase artifacts. `.planning/STATE.md` records declared progress and is not proof of
  implementation: verify it against source, integration paths, tests and, where applicable, runtime evidence, and keep
  offline development distinct from live acceptance.
- Three recovery attempts on a failure is a maximum, not a minimum; continue unaffected work meanwhile.
- `aiops-autoloop` phase seeding and dispatch are blocked: the installed autonomous workflow can auto-approve human
  checkpoints and proceed without independent code review. Do not seed runnable phases or trigger `gsd-autonomous`
  through that skill until both protections are enforced and independently verified; its preflight is not authorization.
  This hold does not restrict ordinary GSD planning, repository discovery, local implementation, testing or remediation.
- Never run `gsd-autonomous` without `--from`, `--to` or `--only`.

## Maintaining these instructions

The GSD installer (`@opengsd/gsd-core`, verified against 1.24.0 `bin/install.js`, `mergeCopilotInstructions`) writes
the block between `<!-- GSD Configuration — managed by gsd-core installer -->` and `<!-- /GSD Configuration -->` into
both `.github/copilot-instructions.md` and the repository-root `AGENTS.md` from
`.github/gsd-core/templates/copilot-instructions.md`. On each (re)install it replaces only that block and keeps all
content before and after it; if the markers are missing it appends a new block. The `<!-- End GSD Configuration -->`
marker belongs to the installer's Cline path and is not used here. A reinstall therefore restores the installer's
on-request and unconditional `ask_user` bullets inside the block. The policy sections outside the block are preserved,
but a restored contradictory bullet is an instruction conflict, not an override: see "Instruction conflict" above.

After any GSD upgrade or reinstall, run this drift check from the repository root. It prints nothing when the files are
intact:

```bash
for f in .github/copilot-instructions.md AGENTS.md; do
  [ "$(grep -c '^<!-- GSD Configuration — managed by gsd-core installer -->$' "$f")" = 1 ] || echo "DRIFT $f: opening marker"
  [ "$(grep -c '^<!-- /GSD Configuration -->$' "$f")" = 1 ] || echo "DRIFT $f: closing marker"
  [ "$(grep -c '^## Continuation and approval policy$' "$f")" = 1 ] || echo "DRIFT $f: continuation policy heading"
  sed -n '/^<!-- GSD Configuration — managed by gsd-core installer -->$/,/^<!-- \/GSD Configuration -->$/p' "$f" |
    grep -q 'ALWAYS: (1) offer the user the next step' && echo "CONFLICT $f: unconditional ask_user rule restored in the managed block; reconcile before relying on autonomous continuation"
  sed -n '/^<!-- GSD Configuration — managed by gsd-core installer -->$/,/^<!-- \/GSD Configuration -->$/p' "$f" |
    grep -q 'Do not apply GSD workflows unless' && echo "CONFLICT $f: GSD-on-request rule restored in the managed block; reconcile with the GSD-by-default rule"
done
grep -qx '@.github/copilot-instructions.md' CLAUDE.md || echo "DRIFT CLAUDE.md: import line"
```

If the check reports a CONFLICT, follow "Instruction conflict" above. Do not edit the installer template, the installer
or the installed GSD tooling to work around it.
