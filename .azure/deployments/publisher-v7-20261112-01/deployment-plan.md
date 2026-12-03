# Azure Deployment Plan

> **Status:** Planning

## 1. Target and scope
- Recipe: Container Apps Job
- Deployment ID: `publisher-v7-20261112-01`
- Setup source: `${AIOPS_ENV_FILE:-web/.env.local}`. On 2026-11-12 the
  selected setup matched the active Azure CLI tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a` and subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Target: existing, separately managed Job `aiops-dev-inventory-publication`,
  resource group `aiops-dev-rg`, region `Australia East`, container
  `inventory-publication`.
- Resource ID:
  `/subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.App/jobs/aiops-dev-inventory-publication`.
- Scope: candidate image build and an image-only Job update, subject to the
  safety and validation prerequisites below. Do not change unrelated
  resources, credentials, identities, or the Job schedule.

## 2. Current state and rollback
- On 2026-11-12 the current and rollback image was
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`;
  reconfirm before deployment.
- The live Job used the Consumption profile, schedule `30 14 * * *` UTC,
  parallelism and completion count 1, timeout 3600 seconds, and retry limit 0.
  Reconfirm these and all other non-secret properties before deployment.
- The registry used the attached `aiops-dev-ontology-publisher-id`
  user-assigned managed identity. A registry-scoped `AcrPull` assignment was
  present; a role listing alone does not prove effective pull access.
- Two subsequent manual executions succeeded on November 11, while the
  preceding scheduled execution was reported failed. A successful scheduled
  execution of the intended image remains unverified.
- A metadata-only check found ten inline Job environment entries and no
  `AIOPS_GATEWAY_ASSERTION` entry. It did not establish whether other inline
  values are sensitive. The installed Job update implementation resubmits
  the container array, so verify the permitted handling of those values
  before using it.
- Rollback: restore the verified previous immutable image through the reviewed
  update path. Prove configuration and secret safety and account for running
  executions before considering rollback viable.
- Known blocker: the serving API and other older writers do not all enforce
  the candidate's shared source lease; delayed writes are not fenced.

## 3. Candidate and change
- Candidate: `publisher-graph-lock-overlay-20261112-v7` in the session
  artifacts, with 14 hash-checked source files and the retained v6 baseline.
- Session context:
  `/Users/jasonmba/.copilot/session-state/d8b8e9bb-fc77-4f27-83dd-22f0a30b0761/files/publisher-graph-lock-overlay-20261112-v7`.
  Its `Dockerfile` SHA-256 is
  `2fc7bb272aa873a890e855bf1793f3f8b11cb666eaee362b66e5727ae813def7`,
  `candidate.sha256` is
  `d2148072a1a807c1635a9559d92dd209aeb90edeed68b598c88fc34d89e38aaa`,
  and `baseline.sha256` is
  `a8d776aa96a51ca1087e9567728685ea3431fa0ac8f31333d43dbd8f42f4ab54`.
  On 2026-11-12 all 14 candidate hashes matched both the staged overlay and
  the locally tested publisher source.
- Base image: `aiops-api@sha256:e72f224889096ffc19a34dc4640c10d85e5b780014378d357be3282bd364bc72`.
- Proposed build: ACR Tasks, `linux/amd64`, with tag
  `publisher-v7-20261112-01`. A read-only registry lookup found that tag
  unused on 2026-11-12; recheck immediately before a build. From the
  candidate context:

  ```bash
  az acr build --registry aiopsdevacr7h0ih3 \
    --image aiops-api:publisher-v7-20261112-01 --platform linux/amd64 \
    --build-arg REGISTRY=aiopsdevacr7h0ih3.azurecr.io \
    --file Dockerfile .
  ```

  ACR Tasks run `cr4j` succeeded on 2026-11-12, checking the pinned base
  and all 14 candidate hashes before pushing
  `sha256:326e3886b2c4be9f0a915d3cf6a6aedd40f399927fe45859ef9a3512470b8cc6`.
  Registry metadata confirmed the tag and immutable digest match.
  ACR Tasks run `cr4k` executed that exact digest with networking disabled.
- Preserve the publisher entry point, source scope, identity, registry binding,
  trigger, schedule, commands, resources, and unrelated containers.
- The candidate suite passed 669 tests locally under Python 3.11; the exact
  image also passed the focused Python 3.12 probe below. Neither establishes
  production-safe writer exclusion or complete live publication behavior.

## 4. Prerequisites and authorization
- User instruction: "approve all changes required," including the requested
  ACR Tasks build for this publisher candidate. The target, 14-file candidate,
  pinned base, build command, and proposed tag are recorded above; rollout
  remains subject to the unresolved safety and validation prerequisites.
- Reconfirm setup-selected Azure context, policy, permissions, capacity, and
  registry network access.
- Do not inspect, copy, persist, rotate, or resubmit the protected gateway
  assertion. A credential-safe API rollout has not been established.

## 5. Validation plan
- [ ] All validation checks pass.
  - Verify candidate source and baseline hashes, build provenance, platform,
    immutable registry digest, and exact-image behavior.
  - Verify Job identity, registry binding, effective pull access, target,
    update request, preserved settings, schedule, capacity, and policy.
  - Prove incomplete input, concurrent and old writers, lease-loss boundaries,
    and rollback cannot cause unsafe publication. Cooperative lease checks
    alone do not provide storage-enforced fencing.
  - Verify the chosen API rollout does not handle or resubmit the protected
    assertion and does not break gateway authentication.

## 6. Deployment and verification
- Exact update command and rollback prerequisites: pending safe-route review.
- Validate the current Job template and actual execution image and outcome;
  start a fresh execution only if authorized and safe.
- Verify a new signed-in Operations request and delegated Fabric Data Agent
  access only after the relevant deployments are qualified.

## 7. Validation Proof
- ACR run `cr4j` checked the base and candidate source hashes and pushed the
  digest recorded in Section 3. Registry metadata resolved both the tag and
  digest to that same image.
- Network-isolated ACR run `cr4k` pulled that immutable digest on
  `linux/amd64` and verified Python 3.12, all 14 candidate hashes, rejection
  of missing or failed discovery, graph-intent preflight, and a synthetic
  lease-loss boundary. The probe used local temporary storage and synthetic
  inputs; it did not exercise live OneLake, writer coexistence, or publication.
- The complete candidate-specific validation remains incomplete.
