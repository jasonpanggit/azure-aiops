# Inventory SQL reader canary

> **Status:** Validated

## Status

Validation complete. Deployment has not started.

## 1. Scope and existing authorization

Continue the user-authorized inventory reader migration and API deployment.
Modify only the existing `aiops-dev-api` container `api`: pin the reviewed
candidate and set the existing inventory reader stage to `canary` for the
selected subscription. Preserve all unrelated applications, jobs, data,
identities, secrets, roles, schedules and runtime configuration.
This is the previously approved target and migration; no new infrastructure,
privilege or destructive action is requested.

## 2. Azure context

Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
Resource group: `aiops-dev-rg`; region: Australia East.
Selected setup and Azure CLI context were compared and agree.

## 3. Candidate

Image:
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:aad78cab436ac7a52615d832c7c96d93b7b253f8fbf6049ed469404893a22890`.
ACR build `cr99` passed all seven complete-module wiring checks.
Only the runtime stage helpers and unsupported mixed-scope canary eligibility
change; all existing reader/storage/model dependencies remain from the serving
image.

## 4. Staging and rollback

Existing serving revision: `aiops-dev-api--govagg-20261201-01`, explicit 100%.
Stage the candidate at zero traffic, verify its actual SQL-backed subscription
endpoint and retained governance/legacy paths, then change traffic only if
qualification succeeds. Keep the healthy serving revision available for
rollback; do not deactivate any existing revision.

## 5. Required checks

- [x] Actual product/source generation and all five tables verified.
- [x] Subscription resource-page parity: 131 rows and all seven public fields.
- [x] Exact staged comparison against the live product/source returns no
  blocking reasons.
- [x] Minimal immutable candidate built; default-off, scoped canary,
  unsupported mixed scopes and selected-reader failure behavior checked.
- [x] Exact final image checked with OS networking disabled (`cr9a`, eight
  checks, fifteen unchanged source-module hashes, non-root final runtime).
- [x] Non-secret configuration, registry access and profile capacity checked.
- [x] Candidate-specific validation workflow completed.
- [ ] Zero-traffic revision, SQL evidence and unchanged endpoint checks passed.
- [ ] Traffic changed and serving result verified.

## 6. Deployment recipe

Existing Container App, narrowly scoped Azure CLI update; no Terraform apply,
new infrastructure, provisioning, secret migration or role changes.
The repository's Container Apps workflow takes precedence over generic new
AZD/Bicep provisioning steps. Existing deployment subscription and location
are unchanged; no repeated selection or new AZD environment is needed.

Only these existing public controls change:
`AIOPS_INVENTORY_READER_STAGE=canary` and
`AIOPS_INVENTORY_CANARY_SCOPES=["890c9bfc-d09c-4143-9ce5-465e75e3eecc"]`.
Mixed connection/business scopes remain on the unchanged legacy reader;
selected SQL comparison failures remain explicit errors, not silent fallback.

```bash
az containerapp update -g aiops-dev-rg -n aiops-dev-api \
  --container-name api \
  --image aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:aad78cab436ac7a52615d832c7c96d93b7b253f8fbf6049ed469404893a22890 \
  --revision-suffix invsql-20261201-01 \
  --set-env-vars AIOPS_INVENTORY_READER_STAGE=canary \
    'AIOPS_INVENTORY_CANARY_SCOPES=["890c9bfc-d09c-4143-9ce5-465e75e3eecc"]' \
  --output none
```

The latest template equals the healthy serving template. Explicit revision
traffic remains on `aiops-dev-api--govagg-20261201-01`; no `latest` traffic rule
exists. `config_compare.py` hashes the complete unrelated configuration and
requires exact image/two-flag changes before allowing traffic switch.
The protected inline gateway assertion is absent; secret entries are references
and no secret-value retrieval or update is used.

Rollback returns explicit 100% traffic to
`aiops-dev-api--govagg-20261201-01`, whose revision-specific environment retains
the prior reader behavior. Do not deactivate either revision.

## 7. Validation Proof

Evidence collected on 2026-12-01, before deployment:

- `inventory-main-foundation-live-probe.py`: actual qualified pointer, five
  tables, both status sidecars and complete 55-dataset source verified.
- `inventory-sql-schema-probe.py`: SQL visibility verified; subscription SQL
  exactly matches 131 live resources and all seven public fields.
- `inventory-serving-overlay/live_compare.py`: exact proposed stage helpers
  select the pinned product, `blocks_cutover=false`, `reasons=[]`.
- `az acr build` from the reviewed context: `cr99` passed seven complete-module
  stage tests. Earlier `cr98` used the invocation directory's Dockerfile and
  stopped at its missing context file; no image or app update resulted.
  Corrected invocation changes directory to the reviewed context.
- `az acr run` using the immutable candidate: `cr9a` passed eight checks with
  `network: none`, including source hashes and non-root execution.
  Local whole-module execution was not a valid proxy because the checkout's
  authentication interface differs from the serving image; immutable-image
  execution passed without replacing or disabling authentication.
- Scoped Ruff passed for the overlay preparation/verification scripts.
- Azure CLI `2.90.0`, Container Apps extension `1.3.0b5`; full container-array
  behavior is understood and preserved. Latest API image matches serving.
- `config_compare.py capture` passed; only hashes were persisted. No gateway
  assertion entry exists; no literal secrets were retrieved.
- Registry admin disabled, `LegacyRegistryPermissions`; attached
  `aiops-dev-apps-id` has unconditional registry-scoped `AcrPull`.
- Existing D4 `api-d4` profile has three nodes, maximum five, with healthy
  serving and rollback revisions retained. No infrastructure quota increase.
- Node.js runtime check: not applicable to this Python API-only image overlay;
  no Node.js build/runtime stage or web image/configuration is changed.
- Infrastructure build/what-if and AZD provisioning: not applicable to the
  existing-app image/two-public-flag update. No Bicep or Terraform apply.

### All validation checks pass

- [x] 1. Core Validation (CLI, auth, build, validate, what-if): verify the
  existing target/context and hash-only configuration baseline. Bicep
  compile/ARM validate/what-if are N/A: no infrastructure template is applied.
- [x] 2. Docker Build: immutable ACR build `cr99` and final-image verification
  `cr9a` passed; only the reviewed Python API overlay is included.
- [x] 3. Azure Policy Validation: inspect effective policy assignments for the
  existing target; preserve resource type, region, networking and identity.
- [x] Exact target, existing authorization and unchanged Azure context.
- [x] Candidate build and OS-network-isolated immutable-image verification.
- [x] Live verified source/SQL parity and supported-scope qualification.
- [x] Existing registry identity and effective pull role.
- [x] Complete hash-only configuration preservation and explicit rollback.
- [x] Candidate-specific validation checkpoint reaches `UpdateStatus`.

All candidate-specific validation actions passed; the workflow may now bind
this exact validated plan before deployment.

Pre-mutation refresh: `config_compare.py preflight` matches the original
hash-only baseline and old explicit 100% traffic. Azure context matches the
subscription and tenant above. The target's effective policy assignment query
(`az policy assignment list --scope <api-resource-id>
--disable-scope-strict-match`) returned no assignments. Static role review
introduces no identity or role assignment changes; the existing registry pull
identity and Fabric access configuration remain unchanged.
