# Governance scoped reader API deployment

> **Status:** Deployed and verified

## Resumed scope (2026-12-01)

The earlier scoped-fixture investigation below did not justify a deployment.
A distinct, demonstrated gap now does: the exact serving image's aggregate
`_load_governance_snapshot()` still invokes `_load_ontology_rows()` and the full
mapper. Main commit `3a3a4d1c17bc750ad6cc0b0f59854812c4fcd435`
reuses the existing bounded connection-generation reader and retains the
managed last-known-good aggregate for unrestricted requests. The current-main
governance/runtime/native-tool selection passed 196 tests and scoped Ruff.

The user has already authorized implementing and deploying this reader fix.
This plan resumes that existing authorization; it introduces no identity,
permission, schedule, data-pointer, or infrastructure change.

Build a minimal overlay on the serving immutable digest below. Preserve the
exact scoped reader and every unrelated runtime function. Replace only the
aggregate reader/wrapper and its managed-provider callback, after checking the
base runtime SHA-256
`5a9f2557546469bb91725631a9f983d5daf4edd91a10a0d165b6022a52f081a3`.
Do not copy the checkout's or current main's entire runtime module.

The first exact-image build (`cr90`) stopped before patching because its
callback-shape check disproved a main-based assumption: serving context
callbacks were raw functions, not managed callbacks. The corrected overlay
must wire both callbacks through the already-registered managed governance
provider. A real authenticated baseline also returned 503 for aggregate and
`subscription_connection=demo` governance, despite the connection API showing
an active, synced connection. Main already fixes the serving helper's
default-root registry lookup: the overlay also ports
`_governance_connections()` to the explicit durable connection registry.
The existing import suffices. This adds no new data source or permission.

### Execution checklist

- [x] Establish actual missing aggregate behavior and publish its main fix.
- [x] Recheck the selected tenant/subscription, serving digest, traffic and health.
- [x] Build and verify the exact minimal candidate, including no-mapper, scope,
  unavailable/empty, and last-known-good regressions.
- [x] Complete the named candidate-specific Azure validation workflow.
- [x] Apply only the reviewed API container-image update at zero traffic.
- [x] Verify revision readiness and read-only API behavior, then switch traffic.
- [x] Verify final image, traffic, health and unchanged configuration.

Rollback returns traffic to the current healthy `sqlproj-20261130` revision;
no stored data or pointers change in this API-only release. The other active
compatible revision is not retired by this deployment.

### All validation checks pass

- [x] Confirm setup-selected subscription/tenant and actual app baseline.
- [x] Verify immutable candidate digest, exact source patch, image imports and
  network-disabled reader regressions.
- [x] Verify existing registry identity, effective baseline image pull and
  unconditional registry-scoped `AcrPull`; no role change.
- [x] Verify workload capacity and applicable resource-group policies.
- [x] Verify image-only request shape, preserved configuration, explicit
  zero-traffic staging and a healthy unchanged rollback revision.
- [x] Apply the Node.js runtime check to the actual Python-only API overlay;
  no Node.js runtime or web image changes.

## 7. Validation Proof

- On 2026-12-01, the selected setup matched active Azure subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc` and tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`.
- The latest app template and the 100%-traffic revision still use the same
  immutable `87a2ef...` serving image. Revision mode is Multiple; traffic is
  explicitly pinned to `aiops-dev-api--sqlproj-20261130`, not `latest`.
  Both it and the compatible zero-traffic `fence-20261130-01` are healthy.
- The app template contains no `AIOPS_GATEWAY_ASSERTION` environment entry.
  No secret values were inspected or retrieved.
- The attached registry identity `aiops-dev-apps-id` has an unconditional
  registry-scoped `AcrPull` assignment; ACR admin is disabled and the registry
  uses `LegacyRegistryPermissions`. The app's other two identities are
  unchanged. Resource-group policy inspection returned no assignments.
- Workload profile `api-d4` is D4 with current count 2, minimum 0 and maximum
  5. This is available profile headroom, not proof of unlimited region quota.
- The main-based governance/runtime/native-tool selection passed 196 tests
  and scoped Ruff. The candidate itself still needs its exact-image checks.
- Azure CLI is `2.90.0`, Container Apps extension `1.3.0b5`; the reviewed
  normal image-update path does not retrieve app secret values. Latest and
  serving templates match, and the explicit traffic rule preserves the
  serving revision while the candidate starts at zero traffic.
- The target image is a Python API; the unchanged web build/runtime uses
  Node.js 22. The local Node.js runtime is `v22.23.2`. No unrelated runtime
  upgrade or web rebuild is part of this deployment.
- Baseline API `/health` and `/ready` both returned HTTP 200.
- The existing Azure CLI caller successfully obtained the tenant-owned API
  token and listed the active `demo` connection (HTTP 200). No additional
  delegated Microsoft scopes or role assignments were needed. Real aggregate
  FinOps and scoped FinOps/identity summaries returned HTTP 503 with
  `provider_unavailable`; this is the release's live behavioral baseline,
  not an authorization blocker.
- Candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:48e0b98ca15c8ce74aca86716c10b2e8dffa2cf62984a709e377bd41d15ad67a`.
  ACR Tasks build `cr94` succeeded on 2026-12-01 at 14:54 UTC. Registry
  inspection confirms that digest for the fresh candidate tag.
- Network-disabled exact-candidate verification `cr95` passed. It exercised
  real registry reads at a distinct connection home with the API home empty,
  aggregate/scoped VM and Advisor results with mapping forbidden, the
  existing managed provider registration and unrestricted LKG reuse,
  unavailable versus verified-empty generations, and foreign scope rejection.
- The candidate runtime SHA-256 is
  `47530aa05779db5fb53f60bddc738161fe3cc59f720477db7e885dcde6d84fa7`.
  Exact-image verification confirms the non-root runtime and absence of
  build/test artifacts. Source patching verifies the complete immutable base
  fingerprint and AST parity outside the explicitly reviewed functions and
  two callback expressions.
- The image-update path preserves the complete existing container array and
  secret references. Only the API image and new revision suffix change.
  Configuration/identity/template baseline hashes are stored without
  environment values and will be compared after staging and traffic cutover.
- Latest-main CI found pre-existing Delta 1.7 API/schema incompatibilities,
  not governance or hash regressions. Independent repair `85699f841` is now
  published on main, with 324 scoped tests passing on both Delta 1.7.0 and
  1.6.2. The API overlay does not change Delta or any dependency.

## Deployment result

- Serving revision: `aiops-dev-api--govagg-20261201-01`, Healthy and Provisioned,
  at an explicit 100% traffic weight. Both previous revisions remain active
  and healthy; none were retired.
- Serving image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:48e0b98ca15c8ce74aca86716c10b2e8dffa2cf62984a709e377bd41d15ad67a`.
- The candidate's unchanged optional providers required cold loading after
  core readiness passed. Traffic stayed on the previous revision until
  governance, inventory and inventory-read-port were ready and their actual
  read-only endpoints passed.
- Before release, aggregate/scoped FinOps and scoped identity returned HTTP
  503. On both the staged candidate and final serving URL, all now return
  HTTP 200: 5 savings opportunities and 64 identity assignments are visible
  for the active `demo` connection. Scoped inventory resources also return
  HTTP 200; `/health` and `/ready` return HTTP 200.
- Configuration, complete container template except the intended API image
  and revision suffix, all identities, environment binding and workload
  profile match the pre-deployment hashes. No credentials, permissions,
  secrets, data pointers, schedules, jobs or web images changed.
- Final endpoint:
  `https://aiops-dev-api.lemonsmoke-9a8cb5be.australiaeast.azurecontainerapps.io`.
- The exact pre-mutation validated plan is retained in session artifact
  `governance-serving-validated-plan.md`, SHA-256
  `36630be923e2b0e7b85f00736485a6a33abe9c244f9348f61758206ae14050b2`.
  The validation checkpoint binds that preserved version; this plan now
  additionally records the completed rollout.
- Live evidence: session artifacts `governance-candidate-live-proof.json`,
  `governance-serving-live-proof.json`, and non-secret configuration hashes.

## Historical scoped-fixture investigation

## Scope

Deploy only the scoped governance reader fix to the existing API Container App.
Do not change the web app, jobs, schedules, identities, or secrets.
Deployment ID: `governance-scoped-reader-20261201-01`. The user requested
deployment after the local fix. The selected setup and Azure CLI context match
subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc` and tenant
`262a3a77-7d74-4684-8937-897d98d2a17a`.

## Candidate and baseline

Target: `aiops-dev-api`, container `api`, resource group `aiops-dev-rg`,
Australia East. Revision mode is Multiple; traffic is explicitly pinned
100% to healthy `aiops-dev-api--sqlproj-20261130`, image
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:87a2efc151bb5cc8cfa8c85d35c9064d9e27e774f88ba4f63d04622166aee60f`.
The compatible prior `aiops-dev-api--fence-20261130-01` remains active at 0%.
The API template and serving revision have no `AIOPS_GATEWAY_ASSERTION`
environment entry; four existing credentials are secret references. Do not
inspect or resubmit secret values. Registry admin is disabled.

The serving image contains a different governance implementation from the
local checkout. It reads bounded, integrity-checked ingestion datasets,
validates connection scope, and reports incomplete sources. Replacing it with
the local module would remove those existing capabilities. No candidate image
was published and no API template or traffic change was made.

## Earlier validation and rollout decision

Do not deploy the local runtime module over the serving one. The serving
implementation already handles the reported seeded-ingestion case, so a
minimal behavior-preserving replacement has not been identified.

## Evidence

- On 2026-12-01, network-isolated ACR run `cr8t` fingerprinted the exact
  serving image. Run `cr8u` inspected its scoped governance reader and
  confirmed it is not the local implementation.
- Run `cr8v` rejected the original test fixture because its subscription and
  tenant did not match the test connection; this was a fixture mismatch,
  not a production failure.
- Runs `cr8w` and `cr8x` tested the exact serving image using a fixture
  corrected to match its connection. The scoped reader returned virtual
  machine and Advisor rows; the latter also rejected a foreign connection
  and confirmed route wiring. These were isolated synthetic tests, not a
  production-data test.
- Immediately afterward, traffic remained 100% on
  `aiops-dev-api--sqlproj-20261130`; `/health` and `/ready` returned HTTP 200.
  No API deployment or real scoped governance request was performed.
