# Azure Deployment Plan

> **Status:** Planning

**Superseded:** v8 does not propagate the shared source lease into its
per-connection inventory pipeline. Do not deploy this image; build and validate
a corrected candidate separately.

## 1. Target and scope
- Recipe: Container Apps Job; deployment ID: `publisher-v8-20261112-01`.
- Setup: `${AIOPS_ENV_FILE:-web/.env.local}`; reconfirm its selected tenant,
  subscription, resource group, and registry before any update.
- Target: separately managed Job `aiops-dev-inventory-publication`,
  resource group `aiops-dev-rg`, container `inventory-publication`.
- Scope: ACR Tasks candidate build and, only after the remaining prerequisites
  are satisfied, a reviewed image-only Job update. Do not change unrelated
  resources, credentials, identities, or the schedule.

## 2. Current state and rollback
- Previously observed rollback image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`.
  Reconfirm this and all non-secret Job settings immediately before update.
- The previous baseline used schedule `30 14 * * *` UTC, a Consumption
  workload profile, and an attached publisher identity for ACR pulls.
  Reconfirm the trigger, running executions, identity, registry binding,
  other containers, resources, and effective pull access.
- Rollback must use the same validated, credential-safe update path and the
  recorded immutable previous image. Account for in-flight executions.

## 3. Candidate and change
- Candidate: session artifact `publisher-graph-lock-overlay-20261112-v8`,
  based on `aiops-api@sha256:e72f224889096ffc19a34dc4640c10d85e5b780014378d357be3282bd364bc72`.
- It extends the prior v7 candidate with parent source-lease propagation
  through scheduled discovery and transient retries. It does not provide
  storage-enforced fencing for in-flight writes or incompatible writers.
- Dockerfile SHA-256:
  `2fc7bb272aa873a890e855bf1793f3f8b11cb666eaee362b66e5727ae813def7`.
  Candidate-manifest SHA-256:
  `f5f4ebd98532a83b26de569b86e15ace357859d908f99f4be6ac5feb043edce4`.
  Baseline-manifest SHA-256:
  `4648a6ef5bee1f53263757a95ff706c9f11dbd4dad79530da8ee83eabe2afbcb`.
- ACR run `cr4u` verified the added source-file baseline hashes against the
  immutable base with networking disabled. Local tests and a local
  network-free probe exercised the new parent-lease path.
- Proposed ACR Tasks build, from the isolated candidate context:

  ```bash
  az acr build --registry aiopsdevacr7h0ih3 \
    --image aiops-api:publisher-v8-20261112-01 --platform linux/amd64 \
    --build-arg REGISTRY=aiopsdevacr7h0ih3.azurecr.io \
    --file Dockerfile .
  ```

- ACR run `cr4v` built the candidate at
  `sha256:2d1c1356ff1c29a67c27fb2b5c942beef13c5168bdcf33cfa8b9f1aa81ba67dc`;
  registry metadata resolved the tag to the same digest.
- Preserve the publisher entry point, source scope, identity, registry
  binding, trigger, schedule, commands, resources, and unrelated containers.

## 4. Prerequisites and authorization
- User authorized required changes. Reconfirm target context and tag freshness.
- Never inspect, copy, persist, rotate, or resubmit the protected gateway
  assertion. A credential-safe API rollout is not yet established.
- Old writers, running work, OneLake lease semantics, and registry-state
  concurrency must be assessed before claiming writer coexistence.

## 5. Validation plan
- [ ] All validation checks pass.
  - Verify the built image's immutable registry digest, source hashes,
    platform, provenance, and exact-image synthetic behavior.
  - Inspect the Job's non-secret baseline, actual update behavior, identity,
    effective registry access, schedule, capacity, and current executions.
  - Qualify incomplete inputs, source-lease loss, simultaneous and old
    writers, in-flight operations, live OneLake semantics, and rollback.
  - Establish a credential-safe API rollout and preserve gateway access.

## 6. Deployment and verification
- Exact update and rollback commands remain pending the above safety review.
- Verify the actual Job image and execution outcome, then domain-specific
  output and freshness. A successful Job status alone is not sufficient.
- Verify a fresh signed-in Operations request and delegated Fabric Data Agent
  access after qualifying the relevant deployments.

## 7. Validation Proof
- ACR `cr4v` checked the immutable baseline and all 17 candidate hashes and
  built the digest above; registry metadata confirmed it. The complete isolated
  publisher suite passed 672 tests locally.
- Network-isolated ACR `cr4w` exercised that exact digest with Python 3.12
  on `linux/amd64`, verifying source hashes, incomplete discovery rejection,
  graph preflight, and parent-lease loss during discovery and retry. This
  synthetic probe did not access live OneLake or qualify writer coexistence.
- Candidate-specific validation and rollout are incomplete. No checkpoint is
  recorded, and this plan must remain in `Planning` until actual evidence is
  reviewed.
