# Project Instructions

Azure AI Operations Platform ("AIOps Operations Graph"): an Azure-first operational
context / digital-twin platform. Python FastAPI backend + Next.js workbench, backed by
Azure Resource Graph (ARG), Microsoft Fabric/OneLake, Fabric IQ Ontology and Foundry agents.
Also see `AGENTS.md` (GSD + Azure tooling rules) and `ARCHITECTURE.md` (principles).

## Tech Stack
- Backend: Python >=3.11, `uv`, hatchling; FastAPI, agent-framework, azure-ai-projects, deltalake/pyarrow
- Frontend: `web/` Next.js 14 (App Router), React 18, MSAL, Vitest, Playwright
- Infra: `infra/terraform*`, Dockerfiles at root, Azure Container Apps/AKS validation in `infra/`
- CI: `.github/workflows/ci.yml` (ruff + pytest, web lint/test/build, Trivy)

## Build & Run
- Install: `uv sync --extra test` (add `--extra api` for API/agents; `api` and `eval` extras conflict)
- API (token auth, fixture fallback without SPN env): `cd web && npm run start:api` (= `scripts/start-api.sh`)
- Web: `cd web && npm run start`
- Seed local data: `uv run aiops-inventory local --home .aiops-local`
- Lint: `python -m ruff check src tests`; web: `cd web && npm run lint`
- Build web: `cd web && npm run build`

## Testing
- Backend: `python -m pytest` (flat `tests/test_*.py`, scenario helpers `tests/*_scenario.py`, fixtures in `tests/fixtures/`)
- Frontend unit: `cd web && npm test -- --run`; E2E: `npm run test:e2e` (`web/e2e/*.spec.ts`)
- CI checks out full history (`fetch-depth: 0`): phase contract tests diff against a pinned historical commit.

## Project Structure
- `src/api/` FastAPI app factory (`app.py`), `routers/`, auth/RBAC (`auth.py`, `rbac.py`, `grants.py`), `runtime.py`
- `src/onboarding/` ARG ingestion + `aiops-inventory` CLI; `src/storage/` Delta/Parquet/OneLake writers
- `src/fabric/`, `src/fabric_pipelines/` Fabric/OneLake publication, medallion, data-agent
- `src/ontology/`, `src/ontology_discovery/` ontology build, curation, publication authority
- `src/semantic/` Semantic Knowledge Layer; `src/situations/` durable situation records
- `src/intelligence/` domain analyzers (change, patch, vulnerability, remediation, health ...)
- `src/operations/`, `src/agents/` Foundry/MAF agents, specialists (`specialists.v1.json`), prompts
- `src/mcp_server/` MCP server; `scripts/` ops/validation scripts; `docs/` runbooks
- `.planning/` GSD roadmap/phase artifacts (STATE.md is the progress source of truth)

## Conventions
- Every API response is an envelope of `data`, `evidence`, `scope`; errors go through `ApiError`/`ErrorCode`
- Routers hold no business logic: authenticate, authorize, delegate (`ApiContext`, `OperatePrincipal`)
- Source systems stay authoritative: store references + provenance (`confidence`, `source`, timestamps), not copies
- Read-only discovery by default; mutations need explicit policy and approval
- Python modules use `from __future__ import annotations`; ruff-enforced
- Commits: conventional (`fix:`, `docs:`, `test:`, `feat:`), scope often a GSD phase/quick id, e.g. `feat(260920-cvi): ...`
- Branches: `feat/*`, `fix/*`, `docs/*`; PRs target `main`
- Never mutate Azure resources unless explicitly asked; use `az`/Azure MCP read-only by default
- Never hardcode secrets; local SPN secrets go via `env://` references

## Gotchas
- Azure MCP has no arbitrary ARG query; ARG goes through `az graph query` behind `AzureCliArgClient`
- Do not request new delegated scopes (e.g. Power BI) using the first-party Azure CLI client (AADSTS65002)
- Working tree carries many uncommitted `.planning/` edits; do not stage them unintentionally
- Repo root contains a stray file named `<Mock name='mock().store.uri_root' ...>` left by a test run; a test is writing to an unmocked path
