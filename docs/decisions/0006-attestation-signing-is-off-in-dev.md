# 0006. Attestation signing is off in development and required before production

Status: Accepted (decision recorded 2026-12-17).

## Context

The publisher gate attestation ([0002](0002-publication-is-decoupled-gated-and-attested.md)) is a plain JSON document in a OneLake root that several identities can write (the apps, ontology publisher and coordinator, and the deployer). So the attestation proves the gate ran only if no other writer can forge it. Phase 03.7 UAT test 9 recorded this as a gap.

## Decision

Signing code and its Terraform are merged but default to off. In development, signing stays **off**. Enabling it is a production-gate action: it requires an Owner-applied Terraform change (a Key Vault key, a signer identity, and role assignments scoped to the key) and a signed-attestation rollout, described in `03.7-20-OWNER-APPLY.md`. With signing off, no Key Vault call is made.

## Consequences

- The gap stays open by design until production hardening. Until then the attestation is integrity-by-convention, not by signature.
- The Terraform opt-in adds six resources and updates the publication job and API environment while keeping the signing mode `off`; applying it needs an Owner for the role definitions and assignments.
- Nothing in this record authorizes applying that Terraform.

## Evidence

- Pull requests: #524 (sign and verify the gate attestation, off by default), #527 (Terraform for the attestation key, signer and roles, off by default).
- `src/intelligence/inventory/gate_attestation.py`.
- `.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-20-OWNER-APPLY.md` and UAT test 9 in `03.7-UAT.md`.
