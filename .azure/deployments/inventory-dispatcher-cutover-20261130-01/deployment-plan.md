# Azure Deployment Plan

> **Status:** Planning

## 1. Target and scope
- Recipe: Container App
- Deployment ID: `inventory-dispatcher-cutover-20261130-01`
- Target: setup-selected `aiops-dev-api` Container App and its `api` container in `aiops-dev-rg`, Australia East.
- Scope: preparation only. Do not execute a traffic cutover under this plan: the staged semantic-projection candidate is not yet proven safe against concurrent writers.
- Excluded: publisher Job update or execution; legacy revision deactivation; unrelated gateway rollout; changes to `.azure/deployment-plan.md` or `.azure/validate-status.json`.
- Management owner, drift and reconciliation: existing Container App image-only release; no Terraform apply planned. Confirm ownership and any drift before validation.
- Authorized actions: pending preparation evidence and confirmation that prior user authorization covers this exact traffic change.

## 2. Current state and rollback
- Revision mode: Multiple.
- Candidate: `aiops-dev-api--0000022`, image `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:36718b0609ea79a4427932eeedf867415fc00a607d9074bf500e16af4680f56a`, active at 0% configured traffic; ARM health `Healthy`, one ready replica, `/ready` HTTP 200 with `readiness=stale` and the semantic snapshot loaded.
- Serving revision: `aiops-dev-api--gateway-mi-20261113` at 100%; exact live image and health to be rechecked.
- Candidate `/ready` reports `readiness=stale` while returning HTTP 200. Its required semantic-provider freshness is older than the configured 24-hour stale threshold; the current serving revision reports `ready` for the same older source timestamps. The API intentionally treats `stale` as HTTP-ready, so this is not by itself a cutover blocker or proof of a candidate regression.
- Candidate revision-specific hostname remains directly reachable even at 0% configured traffic.
- Identity, registry, network, policy, capacity, and current app-template details: recheck using non-secret metadata only; never inspect or resubmit protected environment values.
- Hold: exact-image evidence shows the serving API image can overwrite a newer publisher generation, and the staged `36718...` dispatcher does not coordinate its onboarding sync paths with the shared source lease. A corrected dispatcher image exists in ACR as `sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`, but its compatibility and live takeover behavior are not fully established or staged. The publisher Job remains on its legacy image.
- In-flight work, other writers, compatibility and rollback constraints: unresolved. The compatibility of all reachable API revisions and any direct ingress path must be established before cutover.
- Recovery: if post-cutover verification fails, route traffic back to the currently serving revision only if its compatibility and data effects are proven safe. Keep candidate and serving revisions active until this is reviewed.

## 3. Candidate and change
- Source revision and build provenance: candidate-specific plan `.azure/deployments/inventory-dispatcher-20261130-02/deployment-plan.md` validates the `36718...` semantic-projection image for zero-traffic staging only; it does not authorize cutover.
- Platform and immutable candidate image: the proposed corrected dispatcher is `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef` (Linux/amd64); it is not yet validated for this traffic change.
- Update tool/version: traffic-only routing through the installed Azure Container Apps CLI; no full-app template update.
- Staging and routing: the `36718...` candidate is active at 0% configured traffic. No traffic change is authorized by this plan.
- Direct ingress, request serialization, live dependencies and writer coexistence: unresolved pending validation.

## 4. Prerequisites and authorization
- Confirm selected setup and Azure tenant/subscription, exact serving revision and digest, active revisions, ingress, health, capacity, identity and registry access.
- Confirm no protected secrets are read, copied, persisted, rotated, or resubmitted.
- Confirm no unsafe overlap with in-flight API writes, direct revision ingress, the legacy publisher Job, or incompatible rollback behavior.
- Confirm prior user authorization clearly covers the exact traffic change; otherwise stop for approval.

## 5. Validation plan
## All validation checks pass
- [x] Verify the staged candidate's exact digest, platform, active revision, ARM health, and `/ready` result; stale freshness is explicit and returns HTTP 200 by contract.
- [ ] Stage and verify the corrected dispatcher candidate, including compatibility and complete storage-level writer fencing.
- [ ] Retire or otherwise safely fence the current serving writer and publisher before publishing new data; prove direct ingress and rollback safety.
- [ ] Verify the exact traffic-only command preserves app configuration and changes only the intended weights.
- [ ] Confirm the cutover plan and its final hash remain unchanged immediately before deployment.

## 6. Deployment and verification
- No traffic command is authorized by this plan while the writer-coexistence and candidate-correctness checks remain open.
- Verify live traffic weights, candidate image and health, `/health`, `/ready`, and authorized workload behavior. Do not claim publisher migration or legacy-writer retirement.
- Roll back only to a verified compatible revision with a known-safe data effect.

## 7. Validation Proof
- Not yet validated. The earlier activation-only check confirmed that revision `--0000022` starts successfully and reaches HTTP 200 readiness; configured traffic remains on the existing serving revision. Traffic cutover is held because the staged image is not the corrected concurrency-safe dispatcher and the exact legacy-writer overwrite race remains unresolved.
