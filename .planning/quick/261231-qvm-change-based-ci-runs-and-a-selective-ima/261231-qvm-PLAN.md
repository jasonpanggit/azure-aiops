---
quick_id: 261231-qvm
slug: change-based-ci-runs-and-a-selective-ima
date: 2026-12-31
---

# Change-based CI runs and a selective image build

Owner request: CI, build and deploy took 20-30 minutes for a wording change. Chosen
scope: "CI change-based runs and the --only build option". No deployment.

## Task 1: CI

- `scripts/ci_scope.py`: from the changed files, narrow only changes confined to
  `web/`, `docs/`, `.planning/` or `README.md` to the test files that name the area
  plus the repository-wide and gate tests. Anything else, including any `.py`, runs all.
- `.github/workflows/ci.yml`: a `changes` job; the existing shards run the selection; the
  web job is skipped for documentation only. Pushes to `main` run everything. Required
  check names are unchanged.
- Verify: tests of the selection and of the workflow's shard script.

## Task 2: build-and-push

- `--only api,web,mcp-server,azure-mcp`: build those images, record their digests, leave
  `image_tag`, print the targeted deploy command. A full build also moves a recorded
  `web_image_digest` forward.
- Verify: tests against the fake registry.
