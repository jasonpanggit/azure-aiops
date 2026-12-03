# Inventory SQL resource-route correction

> **Status:** Validated

## 1. Scope and authorization

Continue the existing user-authorized API inventory migration and deployment.
The first zero-traffic candidate proved the HTTP resource route constructed
`InventoryReadPort(service)` directly and bypassed the staged provider.
Repair that exact route, retain selected-reader errors and report selected
product/source provenance. No additional authorization, scope weakening,
identity, role, secret, job, infrastructure or web change.

## 2. Azure context

Existing subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`,
tenant `262a3a77-7d74-4684-8937-897d98d2a17a`, resource group
`aiops-dev-rg`, Australia East; API `aiops-dev-api`, container `api`.
No new target or location selection.

## 3. Candidate

`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ae766c5c4e2339c82cf038b9f6af8a53d40236ce9ebd0b37b60d6d2f03995638`.
ACR `cr9d` builds only a source-hash-guarded router/read-port correction on
the exact first candidate. Five complete-module routing/provenance/error
tests pass. All unrelated router functions and read-port methods retain
identical ASTs. Runtime/stage wiring remains the previously verified candidate.

## 4. Staging and rollback

Stage suffix `invsql-20261201-02` at zero traffic. Explicit old 100% remains
`aiops-dev-api--govagg-20261201-01` until actual authenticated SQL selection,
correct 131-resource serving projection and governance/legacy checks pass.
Retain all existing revisions. Rollback returns explicit 100% to that healthy
governance revision. The prior candidate is not a qualified serving revision.

## 5. Required checks

- [x] Actual source/product qualification and main staged SQL parity.
- [x] Exact router bypass reproduced on the first zero-traffic candidate.
- [x] Narrow source-hash/AST-guarded build and five focused routing tests.
- [x] Immutable final-image offline verification.
- [x] Candidate-specific validation workflow.
- [ ] Zero-traffic authenticated SQL and retained endpoint qualification.
- [ ] Explicit traffic switch and serving proof.

## 6. Recipe

Existing-app image-only update from the first staged template; retain the
two already-staged public reader flags and all unrelated configuration.
No Terraform apply, Bicep provisioning, AZD environment, role or secret update.
The original hash-only configuration baseline remains authoritative.

```bash
az containerapp update -g aiops-dev-rg -n aiops-dev-api \
  --container-name api \
  --image aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ae766c5c4e2339c82cf038b9f6af8a53d40236ce9ebd0b37b60d6d2f03995638 \
  --revision-suffix invsql-20261201-02 --output none
```

## 7. Validation Proof

Evidence collected 2026-12-01:

- The first candidate returned 131 subscription resources but evidence still
  named `InventoryService`. The actual effective scope contained only the
  requested subscription. No traffic was moved.
- Offline extraction `cr9c` identified the exact route bypass; this is a code
  integration defect, not an authorization or credential blocker.
- `cr9d` passed five tests against the complete exact image modules: selected
  route/provenance, selected error without fallback, pinned product/source
  metadata, standalone legacy compatibility and mixed-scope preservation.
- Main commit `82b6f441f3d79f0c4571a65c3607cfbfec00b686` independently contains
  its main-compatible route/runtime/adapter integration. Its 193 focused
  tests pass; live actual SQL also matches every main field for pagination,
  family and resource-type filters. Main retains 132 observations rather
  than the serving projection's 131 deduplicated resources.
- Node.js runtime check: N/A, Python API only; web and all Node.js stages
  unchanged. Infrastructure build/what-if N/A, no infrastructure deployment.
- Existing identities and registry access remain unchanged; no static role
  assignments are added. Prior effective policy query returned no assignments.
- `cr9e`: immutable final image passed five route tests and eight complete
  runtime/stage/dependency checks, all with OS networking disabled. Fourteen
  original reader dependencies remain byte-identical; only the declared
  read-port method and router function change on the first candidate.
- Refreshed `config_compare.py stage` matches the original hash-only baseline
  and old explicit 100% traffic. Azure tenant/subscription agree; the target's
  effective policy assignment count is zero. Actual attached environment
  `aiops-dev-cae` has four D4 nodes with maximum five.

### All validation checks pass

- [x] 1. Core Validation (CLI, auth, build, validate, what-if): refresh context,
  complete configuration baseline and current explicit traffic.
- [x] 2. Docker Build: reviewed minimal context and immutable digest, `cr9d`.
- [x] 3. Azure Policy Validation: refresh existing-target effective assignments.
- [x] Final immutable image and unchanged-dependency proof.
- [x] Validation workflow reaches UpdateStatus.
