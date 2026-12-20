# 0008. Development environment operating rules

Status: Accepted.

## Context

The development environment is shared with tenant-level automation and real cloud resources, and it is used by people and automated agents. A few operating rules had to be settled so that validation work is repeatable and does not change tenant state by accident. Rules 2 to 4 are stated in the binding project policy, `.github/copilot-instructions.md`; rule 1 comes from the Phase 03.7 UAT (test 8) and is not in that policy file. This record explains why the rules exist and where they came from.

## Decision

1. **Run and validate on demand; do not schedule in development.** The inventory publication job's schedule is deliberately parked (a cron expression that never fires), and publication is run manually and its gate checked. Phase 03.7 UAT test 8 records this as a development-phase decision.
2. **Evaluate existing identities first.** Use an identity that already exists (for example the development service principal) before creating a principal or changing a grant. Request approval only for permissions the existing identity lacks. The cross-principal Copilot case was validated this way, with no new identity and no grant change.
3. **Resuming or pausing the Fabric capacity is a live mutation.** It needs explicit authorization that covers that action. A general instruction to validate or to continue autonomously is not enough. Tenant automation pauses the development capacity nightly; that pause is not designed or tested for. When a resume is authorized, resume only to validate your own deployment, report when and why, and never pause it.
4. **Test data comes from real schemas.** Mock only evidence the environment cannot provide, shape it from official schema documentation, and never tune a mock or an assertion to make a test pass. Prefer real payloads, as the negation-judging test does (#549).

## Consequences

- While the capacity is paused, OneLake and Fabric reads are expected to fail: one canonical Copilot investigation returned a provider-unavailable response (503) during a pause, and inventory cold start during a pause was not tested at the owner's request. Treat that as expected behaviour, not an incident. It is why Phase 03.7 UAT test 10 is blocked rather than failed.
- Validation that needs a live system is run on demand and reported with evidence; a passing unit-test run is not verification of a live change.
- Nothing in this record authorizes a mutation. Authorization is always explicit, specific and current.

## Evidence

- `.github/copilot-instructions.md`: the sections on identities and permissions, Fabric capacity, test data and verification.
- `.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-UAT.md`, tests 8 and 10.
- Pull request #549 (judge negation against real payloads).
