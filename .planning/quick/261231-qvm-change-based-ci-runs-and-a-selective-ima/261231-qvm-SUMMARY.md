---
quick_id: 261231-qvm
slug: change-based-ci-runs-and-a-selective-ima
date: 2026-12-31
status: complete
---

# Summary: change-based CI runs and a selective image build

Offline only. No image was built and nothing was deployed. No planner or executor
agents were spawned. `gsd-code-reviewer` reviewed independently; its blockers and
warnings were fixed and the final `261231-qvm-REVIEW.md` is `clean`.

## Delivered

- Pull requests confined to `web/`, `docs/`, `.planning/` or `README.md` run only the
  test files that name that area, directly or through a script, plus the repository-wide
  and gate tests. Documentation-only changes skip the web job. Everything else, and every
  push to `main`, runs everything. The required check names are unchanged.
- `build-and-push.sh --only api,web,mcp-server,azure-mcp` builds and records just those
  images. A full build releases the MCP pins it made.
- Changed behaviour: a build refuses any existing image tag unless
  `AIOPS_FORCE_REBUILD=1` (API and web tags were already refused). `deploy.sh` accepts
  every digest in `terraform.tfvars` in its drift check.

## Limits

- Test selection is by text reference, so it can miss a test that reads a folder
  indirectly. The full run on `main` catches that after the merge.
- The CI timing has not been observed; it needs a web-only or docs-only pull request.
- Jobs that share the API image move only on a full `deploy.sh apply`.
