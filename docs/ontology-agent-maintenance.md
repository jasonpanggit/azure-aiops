# Agent-led ontology maintenance: offline verifier and closed owner handoff

## Simple authorization path

Custom issuer, Ed25519, three-approver, signing-key and trust-secret machinery
has been removed from the live path and test fixtures. Keep ordinary
implementation independent from maintenance activation. The existing separate
authenticated SQL publication-authority identity is the replacement boundary;
reader and worker access is not approval.

Use the exact server-owned release policy and existing authority composition,
then validate its target and real evidence once. Do not copy identity claims
from JSON, grant workers publication authority, or retry unchanged inputs.
The source-only SQL client and procedure contracts in this patch do not create
a database, deploy roles, assign memberships or activate a worker. This older
checkout did not contain those source modules; they are included only as the
minimal authenticated library dependency closure. Production worker/CLI
composition without that authority remains explicitly disabled.

## Current decision and authority

**Offline qualification only. Production admission and live acceptance are BLOCKED.**
The user approved **Foundry proposals + deterministic governance**, not native
Fabric authoring, as the implementation choice. The user also selected migration
`none`. These choices do **not** authenticate the separate SQL authority
identity, attest an environment, or authorize an exact-pair release. Native
remains disabled.

Migration is **none**, as explicitly selected by the user; no migration is
authorized. No exact migration request, full old/new captures, or
operation-specific approvals exist. Every schema operation remains review-only,
initially description-only. No retargeting
of the original `191c9b47…`, its separately recorded copy
`bb479201-8ab1-4fde-ab6c-9f9a16477115`, or the analytical model is authorized.
The original full item ID is unknown; do not expand its prefix. The recorded
copy's 163 TMDL parts are not present as a qualified full capture. Synthetic
small TMDL fixtures cannot stand in for them.

**Unified Deployment is the sole cloud rollout owner.** Existing governed
validators own live collection. This runbook contains no deployment, grant,
Job-start, Fabric-definition, item-copy, browser-auth or tenant-policy commands.
There is no second scheduler or collector lane. All Phase 14 changes except
Plan 01 are outside the frozen 338 source cutoff; do not add them to its
temporary release package. A future immutable Phase 14 release is a separate
owner-qualified handoff, not an amendment of that package.

## Executable local verification

Captured-definition helpers require the direct `{"parts": [...]}` object, not
the raw Fabric response envelope. Extract its `definition` object explicitly
before classification, fingerprinting, comparison or schema-proposal import.
Only an explicit `{"parts": []}` represents an empty ontology. Missing, null or
non-list parts, and wrapped or ambiguous captures, fail closed; they cannot
qualify as empty targets for legacy publication.

From the repository root, without plugin autoload, bytecode or pytest cache:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q \
  tests/test_ontology_maintenance_release_evidence.py \
  tests/test_ontology_discovery_live_evidence.py -x

PYTHONDONTWRITEBYTECODE=1 .venv/bin/python \
  scripts/validate_ontology_agent_maintenance.py \
  --mode live-release \
  --input .planning/phases/14-agent-led-ontology-maintenance/14-RELEASE-REQUEST.json \
  --output .planning/phases/14-agent-led-ontology-maintenance/14-LIVE-GATE.json
```

The second command is an intentional **nonzero blocked precondition check** with
current inputs. It performs only local reads and writes the specified report.
It does not collect evidence, sign, deploy or enable anything. A request is not
an attestation. Do not mask its exit status when using it as a release gate.

`--mode offline-qualification` is also supported with the same required
`--input` / `--output`. Positive saved offline fixtures are generated only
inside isolated pytest temporary directories with injected test trust. The
tests exercise the file-reading CLI and prove offline PASS, native
UNSUPPORTED, prerequisites SIMULATED_PASS, migration NONE, admission/live BLOCKED.
They contain no signing keys or signature path and cannot authorize production.
Without an authenticated offline artifact the actual report says PENDING, not
PASS merely because a local test suite passed.

Reports separate `offline`, `native`, `prerequisite`, `migration`, `admission`,
`live`, and `authentication`. Local repository diagnostics are explicitly
non-authoritative. A live-schema positive test proves the verifier is not an
always-failing stub; its synthetic keys, corpus and “live” receipt fields are
test schema cases, never retained as actual live acceptance.

## One authentication contract, not a CLI interpretation

The coordinator and publisher use `MaintenanceReleaseReader.read`; the CLI
uses its `read_saved` seam. Both invoke **the same**
`verify_maintenance_attestation` in
`src/ontology_discovery/maintenance_release.py`. `read_saved` additionally
requires the whole saved policy to equal the freshly
read server-pinned envelope. Each invocation reloads release/control and time.
There is no cached CLI authorization and no CLI-specific prerequisite parser.

Live maintenance no longer requires custom Ed25519 signatures, issuer keys,
three approvers, collector signing keys, a trust secret, or a separately signed
publication revocation envelope. It uses the **existing separate SQL publication
authority identity**, not the API, worker, broker, verifier or reader identity.
`SqlPublicationAuthority.authorize()` verifies the server-observed client SID,
membership of `publication_authority`, and `RecordGrant`, `Revoke`,
`ReadControl`, and `ReadAttempt` procedure permissions. The latter two are
read-only and let the issuer recheck the active session and sealed evidence
without granting direct table access. A caller-supplied identity or JSON
`authorized` flag cannot establish authority. No new role, procedure, or cloud
resource is created by this source change.

The authenticated authority composition calls
`build_production_reader(environ, authority=authority)` with the existing SQL
authority client and server-owned `ONTOLOGY_MAINTENANCE_POLICY_CONFIG` file.
Its exact fields are `purpose` (`live-release`), `environment`,
`implementation_digest`, `identity_digest`, `template_digest`,
`root_capability_digest`, `expected_target`, `policy_digest`, `artifact_root`,
`release_path`, and `control_path`. All three paths must be absolute.
`expected_target` pins tenant, subscription, connection, workspace, item and
definition fingerprint. `policy_digest` is the canonical SHA-256 of the entire
release payload, including evidence references. Both pins are server-owned,
not selected by the request. The release file is `{"payload": ...}` with
`version: maintenance-policy/v2`, no `issuer` or `approvals`, and the existing
release/evaluation/prerequisite/deployment/freshness fields. `TrustContext` is
retained as an internal deployment-pin type. No signing-key maps or signature
verification code remain in the maintenance path; the offline test factory
cannot be selected by production configuration.

The dedicated authority process must also receive
`AIOPS_DEPLOYMENT_TENANT_ID` and `AIOPS_DEPLOYMENT_SUBSCRIPTION_ID` from the
selected deployment setup. Both must be nonzero UUIDs and match the policy's
tenant and subscription. The reader rechecks that deployment pin on every
release read; a policy for another deployment is refused. This preserves the
existing platform-subscription restriction for maintenance, even when ordinary
inventory connections have their own scopes.

The standalone `aiops-publication-authority admit|restore` command composes
the issuer only in a dedicated authority process. Its server-owned
`ONTOLOGY_PUBLICATION_AUTHORITY_CONFIG` file pins the authority client ID,
SQLDatabase workspace/item/server/database metadata, target ID, and absolute
review-policy path. Both `ONTOLOGY_PUBLICATION_AUTHORITY_CLIENT_ID` and
`AZURE_CLIENT_ID` must equal that pinned client ID; the command uses an explicit
user-assigned `ManagedIdentityCredential`, verifies the SQLDatabase item
metadata, disables ODBC pooling, and verifies the actual SQL session SID and
role/procedure permissions before issuing a grant. Do not configure this
identity or command in coordinator, publisher, API, or discovery-worker
containers. The CLI does not deploy SQL schema/roles or enable maintenance.
Its use remains blocked until the dedicated identity has the exact Fabric SQL
Database Read item permission and `publication_authority` role membership.

**Migration is explicit, never unsigned auto-acceptance.**
`ONTOLOGY_MAINTENANCE_TRUST_CONFIG` and
`ONTOLOGY_MAINTENANCE_TRUST_CONFIG_SECRET_ID` now fail with
`maintenance_policy_migration_required`, without reading Key Vault.
This parent checkout has no trust-related Terraform variable or propagation;
none is introduced here. Remove old application settings rather than granting
worker identities SQL authority as a workaround.

File-only, worker and default read-only CLI composition cannot authorize a live
release. Selecting a policy without the separate SQL authority fails with
`maintenance_authenticated_authority_required`. Their normal non-maintenance
paths remain available; unsupported live materializer/observer composition
remains disabled. The authority library composition can validate an exact policy
and issue through the existing `RecordGrant` procedure. The default CLI does
not acquire that authority, start a Job or activate publication.

The first-admission ledger, budgets, pricing, duration/token bounds, current
release kill/disable controls, SQL revocation, CAS/fencing/idempotency and rollback
remain enforced. SQL role authorization is checked again after evidence
validation and immediately before issuing. Wrong scope, deployment, evidence,
expiry or changed control state still denies. Operations remain only `admit`
and `restore`; no schema write is added.

For live purpose the shared verifier additionally enforces:

* The server-owned deployment tenant and subscription, supplied through
  `AIOPS_DEPLOYMENT_TENANT_ID` and `AIOPS_DEPLOYMENT_SUBSCRIPTION_ID`.
  The release policy cannot select a different deployment scope.
* Both prerequisite targets, never a caller-selected subset. Phase 03.7:
  03.1 summaries 19/20, 07 summaries 01–06, all eleven 09 summaries, and
  13 summaries 01–22. Phase 03.8: 03.7 summaries 01–12, 11 summaries
  01–16, 13 summaries 01–22, and **all its own plans/summaries**.
* Unqualified `status: passed` verification for every inherited phase; no
  waiver/waived, deferral/deferred, conditional acceptance/conditional_acceptance,
  human_needed or gaps_found markers. Summaries need completed/passed status.
* Exact current summary/verification digests and all corresponding current
  plan digests. `plan_manifest_digest` and `inherited_preconditions_digest`
  both bind the canonical sorted `(relative path, sha256)` plan corpus.
  These include the independent 03.1 live blocker; no checkbox receipt erases it.
* Plan 20's summary/finalization artifact SHA-256 is referenced in Plan 21's
  frontmatter as `plan20_finalization_digest`; both have `accepted: true`.
  A timezone-aware Plan 20 `completed` must be **before** Plan 21 `started`,
  and Plan 21 `started <= completed`. Narrative mention or completion-date
  ordering alone cannot establish this live prerequisite.
* The unresolved Phase 13 22-summary/count contract is upstream-owned.
  Twenty currently retained summaries and `gaps_found` cannot pass. Never
  lower 22 to 21, supply a narrative waiver, or manufacture the missing plan.
* Accepted deployment identity/template/root/immutable-image evidence must
  match the exact running Phase 14 implementation and tenant/subscription/
  connection/workspace/item. Source merge, historical wrong-target rollout,
  local recovery tests and an unaccepted deployment do not qualify.
* The inherited pair-specific floor is unchanged: at least 30 shadow days,
  200 expert adjudications, no critical failure, escalation recall 1.0,
  recall >=0.90, Wilson lower precision bound >=0.98, AI-spec gates, matching
  provider/model/prompt/schema/policy lineage and fresh evaluation. Existing
  snapshot checks remain mandatory; separate live slice/citation/cost records
  are also required, not substituted with overall precision.

### Owned live receipt format

This is a **local saved evidence contract**, not an invented Fabric API.
The exact pinned release's `qualification.artifacts` is a list of `{kind, path, sha256}`.
Paths resolve strictly within the pinned artifact root. Each file is
`{"payload": <receipt>}`; signatures are not part of this contract. Its payload
has `kind`, `origin=live`, `collector_id`, `source_id`, `capture_id`,
`result_digest`, `observed_at`, `expires_at`, `binding`, `measurements`.
`result_digest` is the shared canonical JSON digest of the measurements.
`binding` is the canonical digest of the release payload excluding
`qualification`; it binds environment, exact release target/lineage,
implementation/deployment/prerequisites, evaluation and time window.

Collectors must have attributable nonempty IDs. Stale/future receipts, wrong
bindings, local/offline origins and altered file hashes deny. Ownership labels
and `passed: true` are not measurements. The exact server-owned policy binds
receipt bytes and is consumed only under authenticated SQL authority; it does
not create missing observations.
The five consumer collectors/source IDs/capture IDs/result digests must differ.

Required receipt kinds and content:

| Kind | Required attributable content |
|---|---|
| scope_security | Exact scope-denial, injection and identity-matrix result digests |
| source_discovery | Independent declaration capture, AppDependencies capture, exact directed pair digest |
| restart_replay | Equal baseline/replayed digests and different process identities |
| target_preservation | Complete actual capture, normalized readback, retained predecessor, exclusive-writer, rules/history disposition digests |
| quality | Adjudication, slice and citation result digests, exact evaluation digest |
| budget_cost | Usage, actual price, latency samples and limits digests; unknown price is not success |
| kill_revoke | Kill, revocation and no-later-write receipt digests |
| stale_writer | Ordered loser/winner fences and retained winner-products digest |
| products | Exact candidate digest, catalog digest, complete registered product table list with row hashes and pinned Delta versions |
| recovery_postcheck | OLD/NEW/restored digests, restart process, complete OLD/NEW/restored product lists and catalog |
| recovery_cas | Same, after materialize-before-actual-failed-CAS, not just an injected pre-CAS exception |
| deployment | Accepted decision, exact implementation/identity/template/root, immutable image and exact target digest |
| consumer_api/fabric/agent/export/semantic | Independent generation/product/query/response observations on five direct surfaces |

Product lists must equal the actual canonical + typed entity + all allowed
typed relationship + health + quality product registry, including empty
products. Recovery requires OLD membership hashes restored for every table,
changed products advancing OLD→NEW→restored Delta versions, and a genuinely
novel `Application depends_on Application` typed product in NEW. The catalog
is separately fingerprinted. Do not substitute row counts, source replay,
one receipt repeated across consumers or endpoint-only hashes.

Plan 06's real local product/restart tests and example hashes are offline
qualification only. Remote sink fencing, actual deployed products, runtime
bindings and five independently observed deployed consumers remain unqualified.
Existing production composition remains fail-closed on unapproved maintenance
observer/materializer bindings; this verifier does not wire or enable them.

## Research OQ-1 through OQ-5: explicit dispositions

| Gate | Disposition | Accountable owner roles | Required reopening evidence |
|---|---|---|---|
| OQ-1 / G14-01/02 | NOT ESTABLISHED → native DISABLED | Provider-integration maintainer, security owner | Current first-party public operation/protocol/version, unattended identity/lifecycle/scope, bounded cancel/retry, preview-risk/retention/region consent, implemented qualified Curator adapter |
| OQ-2 / G14-03 | NOT ESTABLISHED → native DISABLED | Provider-integration maintainer, ontology steward | Supported bounded complete structured output with real citations, exact endpoints/direction/base/diff, adapter tests |
| OQ-3 / G14-07 | UPSTREAM-OWNED PENDING/BLOCKED | Phase 13, 03.7, 03.8 and 11 owners; Unified Deployment; security owner | Exact inherited corpus/count/order/acceptance, corrected-target immutable deployment and authenticated SQL authority composition |
| OQ-4 / G14-04/06/08 | Initial class chosen offline; exact live pair PENDING | Ontology steward, security owner, Fabric governance steward | `Application depends_on Application` from Plan 02 exact declarations + independent AppDependencies; exact endpoints/scope/lineage, quality window and exact server-owned release policy. Description-only schema tracer stays review-only; all schema execution needs a separate rubric/release |
| OQ-5 / G14-06/09 | Target-specific preservation/concurrency PENDING | Publisher maintainer; Unified Deployment; Fabric governance steward | Full real legacy/TMDL captures, unknown-part/ID preservation, rules/history/bindings disposition, exclusive writer, normalized readback, predecessor physical restore in both failure windows across restart, consumer reconnection/old-new-old |

Current research:
`.planning/phases/14-agent-led-ontology-maintenance/14-RESEARCH.md`
(2026-10-19, recheck by 2026-10-26 or before a native decision).
First-party references include:
* https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-agent
* https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-mcp-server
* https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/fabric-iq
* https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/ontology-definition

No new documentation/network probe was performed in this execution. Delegated
UI/MCP query success, definition REST identity support, cookies/private endpoints,
narrative output, expired delegation and fabricated adapter receipts do not
qualify native unattended authoring. A real new supported contract needs an
exact adapter qualification plan extension, not a receipt toggle. Attended
suggestions may be imported with imported provenance, never scheduled native success.

## Closed bounded owner request and later acceptance

`14-RELEASE-REQUEST.json` records known local paths/digests, known corrected
tenant/subscription, proposed Foundry branch, migration=none and missing fields
as null. It is **not submitted/endorsed/executed**, not a MaintenanceRelease,
and contains no signatures or fake owner acceptance. Local artifact hashes
identify source records only, not trusted deployments.

There is no polling or wait loop: owner wait budget is zero in this offline
handoff. Missing evidence produces an immediate nonzero gate. Future owners
must provide bounded deadlines/expiry and exact attestations for the existing
default-off→shadow→bounded canary→explicit enablement stages; every stage is
currently disabled. Kill/revoke and separate restore authority are required.
Expiry, revocation and changed bytes must be rechecked at invocation,
admission/dispatch, stage, materialization and CAS; a previous CLI PASS is not
permission to skip a runtime read.

For a future migration, obtain a **separate** exact request digest and schema/
base/format/target authorization. Capture every real old/new part, retained
predecessor, stable IDs, rules/history/custom binding disposition, normalized
semantic diff, exclusive-writer proof, reconnect plans, bounded readback/replay/
restore and OLD/NEW/OLD five-consumer evidence. Pointer CAS does not make
Fabric definition replacement atomic. Missing enforceable exclusion or restore
keeps migration closed. This relationship-only verifier cannot approve it.

Only after Unified Deployment and the existing collectors deliver accepted
authenticated receipts should the owner import them into the pinned local
artifact root and rerun the command above. Do not repeat cloud collection here.
Record receipt paths and exact hashes in `14-ACCEPTANCE.md`, together with
PASS/PENDING/BLOCKED per independent gate and owner disagreement review.
Until then Task 3's precondition is unmet and the phase is not live-complete.
