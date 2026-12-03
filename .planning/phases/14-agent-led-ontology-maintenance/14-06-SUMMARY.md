---
phase: 14-agent-led-ontology-maintenance
plan: 06
subsystem: ontology-maintenance-materialization
status: complete-offline-local-only
offline_status: corrected-regression-passed
tags: [delta, materialization, recovery, pinned-reader, fencing]
key-files:
  created:
    - src/ontology_discovery/maintenance_materialization.py
    - tests/test_ontology_maintenance_materialization.py
    - tests/test_ontology_maintenance_recovery.py
    - tests/test_ontology_maintenance_performance.py
  modified:
    - src/ontology_discovery/maintenance_release.py
    - src/ontology_discovery/maintenance_admission.py
    - src/fabric/sync_service.py
    - src/ontology_discovery/publisher.py
    - src/ontology_discovery/publisher_worker.py
    - src/ontology_discovery/publisher_cli.py
    - src/ontology_discovery/dispatch_store.py
---

# Phase 14 Plan 06: Exact Product Materialization and Recovery Summary

Offline-only: the staged generation is materialized into exact canonical and typed Delta products
with read-back row/hash/version receipts, served through a pinned receipt reader, and recovered by
fenced durable journal + physical rematerialization of the authoritative generation.
**Live acceptance (G14-07/08/09) is NOT claimed.**

**Current qualification (supersedes historical incomplete-run notes):** the
corrected final shared-source regression finished with 1009 passed, 8 warnings,
exit 0 in 1301.12s. The final-CAS check now runs after the callback and durable
step receipt; all four invalidation regressions pass. The 707-product recovery
completed in 47.71s with fresh byte/membership checks and bounded per-sink work.
Ownership-filtered integration onto merged main additionally passed 223 focused
runtime/native/fixture/renewable-lease selectors; patch application and per-file
SHA-256 equivalence are recorded in the session handoff receipt.
Remote OneLake cross-host mutation exclusion is unsupported/closed
(`remote_mutation_lock_unqualified`). Local flock is not distributed
qualification; live acceptance remains incomplete independently.

## What was built
- `FabricSyncService.materialize_ontology_generation` + `ontology_generation_products`: closed product
  manifest (canonical `ontology_entities`/`ontology_relationships` incl. retired history, every per-type
  entity table, every allowed typed relationship table active-only incl. empty ones, health, quality
  report, catalog). Written with `DeltaWriteMode.OVERWRITE` + registry schema. No source replay,
  no deterministic RelationshipBuilder, no table deletion. `ontology_product_reader` is None by default,
  so the Phase 13 marker path is unchanged.
- `CandidateGenerationMaterializer` (candidate-bound): fenced target lease, CAS recovery journal, immutable
  per-generation product receipts, read-back of every table at its pinned Delta version
  (schema-projected row membership + hash), stage/authorization re-verification before materialization and
  again before the pointer CAS, `recover_physical` (rematerializes whatever the pointer currently
  authorizes, never blindly the caller's predecessor), critical quarantine journal phase.
- `PinnedProductReader`: reads at receipt-pinned versions; empty until a receipt exists for the active
  generation (fail closed `product_receipt_missing`).
- `ProductConsumerPorts`: five observers reading five distinct pinned surfaces (relationships, typed tables,
  agent reader, entities+catalog, health+quality) with distinct observer/source/capture/result hashes.
- Publisher/worker/CLI integration: bind, verify-before-CAS, post-CAS journal, automatic and explicit
  rollback now rematerialize physical products before the pointer; worker resumes an already-committed
  pointer (post-check, receipt, completion) after a restart; CLI `maintenance=` bindings fail closed
  (`maintenance_bindings_unqualified`, `maintenance_live_bindings_unapproved` in production mode).
- Recovery fixes needed for genuine restart: dispatch step-receipt comparison ignores only `recorded_at`;
  stage-authorization persist is idempotent only when the existing immutable record is identical
  (otherwise it still denies; Plan 04 immutability test unchanged and passing).

## Verification (offline, real local DeltaWriter/OneLakeWriter/DatasetStore/worker composition)
- `tests/test_ontology_maintenance_materialization.py`: exact candidate products incl. novel model
  `Application depends_on` edge in canonical and typed tables with preserved `member_of`; partial write never
  promotes; tampered write rejected by read-back; completed-only callback not success; CLI fail-closed.
- `tests/test_ontology_maintenance_recovery.py`: process death (BaseException, fresh stores/worker/materializer,
  clock past lease) at after_intent, before_table_write:1/7, after_materialized, after_pointer_commit all
  converge to the exact candidate; physical corruption -> rematerialized byte-identical (old/new/old);
  post-check failure after promotion restores A->B->A real Delta bytes; materialized-then-failed-pre-CAS keeps
  pinned A readable and restores A; stale owner loses to a takeover with a replaced lease token.
- Initial implementation run: ontology + fabric sync + maintenance evidence/comparison/roundtrip
  suites: **760 passed** (historical; superseded by the corrective regression below).
  `ruff check` on all changed/new files: passed. `git diff --check`: clean.

## Corrective qualification (2026-10-19, offline only)

This pass closes the previously **untested** local recovery boundaries rather than requalifying
the whole implementation. It changes only the 06 materializer/publisher/worker, the two 06 test
modules, and this summary. No STATE/ROADMAP/REQUIREMENTS, cloud, Git, commits, or nested agents were
used. The parent's Plan 04 per-proposal model receipts and stage-audit namespace are preserved;
no admission/trust code, inherited thresholds, signatures, or Phase 13 defaults were weakened.

### Actual local product tests

All successful materializations/restorations use the installed `DeltaWriter`, `OneLakeWriter`,
`DatasetStore`, publisher, and production worker composition. The predecessor uses the actual
processor's deterministic rows with model rows excluded; the real durable processor dispatch
then introduces the novel reviewed `source=model` edge in **NEW**, not OLD. Failure injection
is limited to the failure boundary. Five-family observers read actual distinct local surfaces;
there is no fixed-success materializer or consumer proxy.

| Required boundary | Test / evidence |
|---|---|
| Deterministic OLD → novel model NEW → exact OLD after post-check failure | `test_novel_model_new_generation_real_old_new_old[post]`: real worker dispatch; independently read semantic result is faulted only after all real observers pass; complete schema-normalized canonical + typed membership/hashes, including retained lineage, return exactly to OLD. |
| Materialization followed by failed pointer CAS | Same test `[cas]`: actual conditional storage promotion with a stale ETag fails after NEW products exist; OLD pinned versions remain readable throughout; real physical rematerialization restores OLD. This is not merely a pre-CAS callback exception. |
| Stale restore / newer winner | `test_stale_recovery_cannot_overwrite_real_newer_winner[before_restore_write,restore_cas]`: fresh higher-fenced composition writes and promotes different real winner products; stale recovery loses target ownership / actual restore CAS, cannot change winner physical membership or receipt, and all five winner consumers pass. |
| Unresolved restore CAS | `test_restore_cas_loss_without_safe_resolution_is_durable_critical`: still-authoritative products are physically reconciled but pointer recovery is not reported successful; durable `critical` journal rejects subsequent promotion until explicit reconciliation. |
| Cancellation before/during materialization | `test_cancellation_and_expired_lease_stop_physical_writes[before,during]`: pre-start cancellation writes nothing; during cancellation follows an actual changed canonical Delta commit, then stops admission writes, separately authorizes physical restoration, and preserves pinned OLD visibility. |
| Lease expiry in-flight | Same test `[lease]`: clock advances past TTL after the sink guard but before the real changed canonical Delta commit. The in-flight product may complete, but no following product write or pointer promotion occurs; OLD pinned reads remain exact; uncertainty is durable critical. A fresh higher-fenced holder reconciles physical OLD and checks all five actual consumers before marking restored. |
| Revoked admission, separately permitted or denied restore | `test_revoked_admission_requires_separately_signed_restore_authority[True,False]`: admission is killed after real NEW materialization. A separate Ed25519-signed restore-only release and independently read control are verified through the real release reader; permitted restore recovers OLD, denied restore makes no recovery write and remains critical. No `authorize_restore=True` substitute. |
| Death immediately after physical restore / restore pointer CAS | `test_restart_after_restore_boundaries_keeps_rejected_model_out[after_restore_physical,after_restore_pointer]`: uncaught `BaseException` prevents in-process recovery; fresh DatasetStore/dispatch store/DeltaWriter/OneLakeWriter/service/materializer/worker, clock two days past the retained lease, resume the journal. Physical OLD remains exact; before restore CAS pinned NEW remains intact, after CAS pinned OLD is exact. Rejected NEW is never re-promoted; all five restored consumers pass and physical/pointer/consumer journal results are separately true. |

### Root fixes exposed by these tests

1. **Restore decision lost across death:** physical restore previously became terminal before pointer/
   consumer restoration, and restart could rematerialize or re-admit rejected NEW. Persist
   `recovery_intent` (target, expected active generation, pointer ETag, reason); keep phase `restoring`
   until pointer and actual consumer checks finish; the worker resumes that decision before normal
   publication. Add the explicit after-restore-pointer fault boundary. Clear old recovery intent when
   beginning a genuinely new operation.
2. **Expired holder could resume writing:** a lost token previously allowed the same materializer to
   reacquire during exception recovery. Lease loss now poisons that holder; a fresh fenced holder
   must reconcile. Restore writes additionally guard the captured authoritative pointer, and guards
   are rechecked immediately before each sink call.
3. **Admission cancellation / restore authority:** thread fresh runtime guards through admission
   writes (and use a fresh dispatch clock only for explicit maintenance). Restore even of a
   deterministic predecessor now requires current authenticated restore authority; pointer rollback
   uses an explicit fresh restore-authority/ownership guard, not successful booleans or inherited
   admission cancellation. Uncertain restore-CAS/consumer recovery is durable critical and cannot
   silently reopen promotion through a physical-only reconcile.

### Observed hash/version evidence

Both novel-NEW failure windows produced the following real local receipt readbacks in the
corrective run (707 products per complete receipt). Each hash covers sorted full schema-projected
row membership, not counts or endpoint-only keys.

| Product | OLD rows/version | NEW rows/version | Restored OLD rows/version |
|---|---|---|---|
| `ontology_entities` | 4 / 0 | 4 / 0 | 4 / 0 |
| `ontology_relationships` | 2 / 0 | 3 / 1 | 2 / 2 |
| `ontology_rel_depends_on_application_application` | 0 / 0 | 1 / 1 | 0 / 2 |

- Entities (unchanged): `62dd92bd9812a8b2b753d423c50a66e3e1ad02ca9cfdbf5ff5fda16296f6e3f3`.
- Canonical OLD/restored: `8b27233d482de197ee5ce68efbb95f93c38098195c4b99845eb79a43b8ec3888`.
- Canonical NEW: `b36da58e3b76bbc4d195d1ec54038f4eeca20d0dd9aa57f657992ac22ed994ba`.
- Typed OLD/restored empty membership: `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945`.
- Typed NEW: `706a4e591ad9645cdbe0e0357ebb7c7fd6d5ab48597dd962489c42d0c218d2b5`.

Unchanged entity products legitimately retain their Delta version; changed canonical/typed products
advance 0→1→2. Tests also verify each complete immutable receipt's pinned readbacks and restored
receipt replacement, rather than trusting this illustrative hash table.

### Corrective verification

Every pytest invocation uses:
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -o addopts=''`.

- Full two 06 modules: **26 passed** (627.89s).
- All 12 corrective scenarios against the final authenticated restore guards: **12 passed**,
  9 deselected (431.75s).
- Final changed-commit cancellation/in-flight-expiry tests: **3 passed**, 18 deselected (36.10s).
- Inherited ontology/Fabric-sync/evidence/comparison/roundtrip regression: **773 passed**,
  8 pre-existing FastAPI `on_event` deprecation warnings (604.24s). No tests skipped.
  Exact arguments after the invocation prefix:
  `-q tests/test_ontology*.py tests/test_fabric_sync_service.py tests/test_aiops_fabric_ontology_comparison.py tests/test_exposure_ontology_roundtrip.py tests/test_collect_ontology_maintenance_evidence.py`.
  This final run includes both 06 modules and every final corrective edit; inherited coverage was
  not narrowed. Deprecation warnings in `src/api/app.py` / FastAPI are unrelated and left unchanged.
- Scoped `ruff check --no-cache` on the five corrective source/test files: passed; no autofixes.
- Scoped stub/skipped-test scan: none; scoped trailing-whitespace scan: clean.

## Deviations / honest limits
- Product tables carry no `scope` column (not in the schema); table-level quality is in
  `ontology_quality_report`, not `metadata_quality_reports`; no native definition update is performed.
- **Non-local remote storage/catalog/lease-to-sink behavior remains UNQUALIFIED.** These local
  tests do not establish remote sink fencing, cross-host behavior, native binding readiness, or
  production acceptance.
- The earlier inverse model-OLD → deterministic-NEW recovery tests remain, but are no longer offered
  as proof of the novel-model-in-NEW requirement; the new tests above supply that missing proof.
- The earlier implementation reported broad Ruff autofixes. This corrective pass used only scoped
  Ruff checking, with no `--fix`, and preserved other sessions' edits.

## Unmet genuine gates (not bypassed)
- Real upstream Phase 13 corpus (20 summaries, `gaps_found`) still fails the verifier; Ed25519 and counts unchanged.
- Live G14-07/G14-08/G14-09 acceptance, Plan 05, key/observer/attestation provisioning, and Unified Deployment.
- Production runtime selection of maintenance stays closed.

## Historical self-check (superseded as current regression acceptance)

The earlier corrective pass recorded existing files and passing offline scenarios/regression
as listed above. Subsequent integration corrections and the stopped corrected full regression
mean that this historical self-check is **not** current offline completion or full regression
acceptance. Current bounded evidence and remaining gaps are in the final addendum.

## Addendum: publisher writer evidence (independent integration findings 3/4)

- `MaintenanceAuthorizer.authorize` now resolves proposal -> dispatched batch result -> strict `parse_proposal_batch` re-validation -> exact proposal membership -> actual `provider_receipt` (response hash rebuilt excluding the appended receipt; provider/model/agent_version/prompt/schema hashes; vocabulary fingerprint) -> current release lineage. Missing/changed/wrong-model/native/rebound receipts deny. Multiple dispatched deliveries of the same proposal must all carry valid receipts with one identical trusted binding (`model_edge_receipt_conflict` otherwise).
- Every authorize re-runs the real `ProposalPolicy` with a fresh clock (injected `now`, default the release reader clock) over current durable evidence, so evidence expired since dispatch denies.
- Tests: `tests/test_ontology_maintenance_writer_evidence.py` (authorizer level, incl. duplicate-delivery conflicts) and `tests/test_ontology_maintenance_writer_worker.py` (real `PublisherWorker` over the real `Real` materialization fixture: wrong/missing/native receipt and conflicting duplicate denied before stage; evidence expiry after stage+audit, before pre-CAS, denied with pointer and materialized-generation reader unchanged).
- At the time of this writer-evidence addendum, recovery verification was pending target-binding work; the subsequent local sink/restore corrective verification is recorded below.

## Addendum: local sink exclusion and exact restore-target authority (2026-10-21)

This corrective pass addresses the stale in-flight local Delta writer and restore-grant
target-binding blockers. It qualifies the local offline path only; it does not qualify remote
OneLake, cross-host/distributed locking, native bindings, or live acceptance.

### Finding 1 — an already-started Delta commit must not overwrite a newer winner

- `CandidateGenerationMaterializer` now uses a local-target-wide OS advisory lock with an
  in-process per-path mutex. It acquires the lock immediately before physical materialization,
  rechecks the target lease/fence after lock acquisition, and holds exclusion across every product
  and catalog write plus readback. It does not hold the OS lock while waiting at recovery fault
  boundaries or during non-mutating pointer/audit/post-check work. Pointer promotion and recovery
  remain protected by their existing lease/fence and conditional-pointer checks.
- `test_local_target_lock_serializes_inflight_delta_write_before_new_winner` exercises two distinct
  materializers and actual local `DeltaWriter` writes. The old holder passes its lease guard and
  pauses before the actual commit; its lease expires, a higher-fenced holder acquires the target
  lease and waits on the same mutation lock, the already-started old write completes, and the
  higher-fenced winner then writes and promotes. The final physical Delta head and pointer both
  remain the newer winner; the stale old commit cannot land afterward and overwrite it.
- Remote/local qualification is deliberately asymmetric: construction with a remote sink and no
  local root raises `remote_mutation_lock_unqualified`. No distributed OneLake commit exclusion
  or cross-host guarantee is claimed.

### Finding 2 — restore authority is bound to the physical target and retained bytes

- `MaintenanceAuthorizer.authorize_restore(expected_target=...)` is write-capable only when its
  exact closed signed target binds tenant, subscription, connection, workspace, item, generation,
  content hash, definition fingerprint, and authorization digest. The no-argument form remains
  inspection-only. Normal materialization also checks the trusted expected target against the
  actual local workspace/item and the approved definition.
- `test_signed_restore_authority_rejects_wrong_target_and_retained_content` rejects signed-grant
  mismatches for tenant, subscription, connection, workspace, item, generation, content hash, and
  definition. `test_restore_authority_is_refreshed_and_revocation_denies_next_physical_write`
  revokes the signed authority after the first physical table write and verifies that the next
  write is denied; it does not accept a preflight-only authorization.
- `test_builder_composes_qualified_maintenance_worker_to_real_delta` proves the positive
  `build_publisher_runtime(..., maintenance=qualified_offline_bindings)` path through the real
  worker, exact authorized staged model edge, and actual canonical plus typed local Delta products.
  Live/native maintenance bindings remain closed.
- A failed restore-pointer CAS can leave the pointer at the candidate while the only signed restore
  grant authorizes the predecessor. In that case, the materializer must not silently reuse that
  grant to write the candidate as a “winner” or broaden the grant. It retains the already-authorized
  predecessor products, records `rollback_pointer_or_consumer_uncertain` as durable critical state,
  and blocks further promotion pending explicit reconciliation. The corrected
  `test_restore_cas_loss_without_safe_resolution_is_durable_critical` verifies this fail-closed
  outcome. This supersedes the earlier test expectation that the still-authoritative candidate
  would always be physically reconciled: that action is not permitted without a separate exact
  signed grant for that candidate.

### Corrective verification and honest offline verdict

- `tests/test_ontology_maintenance_sink_authority.py`: **12 passed** after the final lock-placement
  change, including the in-flight old-writer/new-winner race, signed-target rejection, mid-restore
  revocation, remote closure, and builder-to-real-Delta proof.
- `tests/test_ontology_maintenance_recovery.py::test_stale_recovery_cannot_overwrite_real_newer_winner`:
  **2 passed** after the lock-placement change.
- `tests/test_ontology_publication_audit_replay.py`: **3 passed**.
- The combined materialization/recovery run reached **23 passed** before one legacy assertion
  conflicted with the strict signed-target restore contract. After updating that assertion to check
  the required critical/closed outcome, the test passed independently (**1 passed**); the final
  signed restore-authority cases also passed independently (**2 passed**). The combined two-module
  command was not rerun after this assertion-only correction, so this summary does not claim a
  post-correction full-suite run.
- Scoped Ruff over all affected maintenance implementation and tests: **passed**.
- Offline conclusion: the two corrective local blockers have focused passing proofs, with the
  no-authority restore-CAS branch explicitly quarantined rather than falsely reported as recovered.
  The combined recovery suite has not been rerun as one command after the corrected assertion.
  Remote OneLake and all previously listed live/native/production gates remain **unqualified or
  blocked**, as applicable. No cloud operation, Git operation, commit, or nested agent was used.

## Addendum: bounded content-validated authorization work

### Root profile, not a deadlock

The parent log
`/Users/jasonmba/.copilot/session-state/3aa5593b-b6a3-4b83-b1e0-26e6bf2e910a/files/phase14-corrected-regression.log`
shows active prerequisite/signature verification during restore, not a deadlock. Its
3h24m run has **no terminal full-suite result** and is not passing evidence.

A new isolated cProfile run of
`tests/test_ontology_maintenance_recovery.py::test_cas_not_reached_after_materialization_restores_predecessor`
was deliberately bounded at 150 seconds. It was terminated during restoration (not a
functional assertion failure): 292,580,270 calls, 10,024 release reads, 80.966 cumulative
seconds in `verify_prerequisite_corpus`, and 1,051,578 `Path.read_text` calls. Each
table guard authorized twice, admission separately verified the release again for row
authorization, readback/head-observation loops authorized per table despite not writing,
and overlapping prerequisite targets reread Phase 13. Live verification additionally
repeated the complete corpus verification inside `_verify_live_evidence`.

### Exact repair scope

- `src/ontology_discovery/maintenance_release.py`
- `src/ontology_discovery/maintenance_admission.py`
- `src/ontology_discovery/maintenance_materialization.py`
- New `tests/test_ontology_maintenance_performance.py`
- This existing `14-06-SUMMARY.md`

No other-owner files, cloud resources, production clocks, source defaults, table vocabulary,
or product manifests were changed. No commits, Git mutations, or nested agents were used.

### Trust-preserving design and boundaries

1. Every consequential table **and catalog** write still runs the current lease/fence,
   applicable admission cancellation/runtime guard, fresh envelope signatures, clock/expiry, revocation/control,
   physical/definition target, and applicable admission source/support/receipt/recomputation
   checks. Restore still requires its separately signed exact closed target. The final
   authorization is **after** the injected scheduling gap, immediately before the sink.
   The redundant full authorization before that non-writing fault hook was removed; an
   initial lease check remains. No timeout is caught to authorize a write.
2. A release-reader-owned, single-revision corpus validation cache stores an immutable
   tuple of exact relative names, **actual raw bytes**, and computed manifest entries.
   Every verification rediscovers current directory membership and rereads every required
   file once. Only after the freshly read complete byte tuple matches can prior
   frontmatter/hash parsing be reused. Changed bytes are revalidated and compared with
   the signed manifest; no mtime, inode, size, or caller approval boolean establishes
   trust. Missing/new plans, summaries, or verifications are not hidden by the cache.
   Cache publication/capture is one immutable value to prevent concurrent revisions
   pairing another revision's manifest with the observed bytes.
3. Overlapping prerequisite prefixes are unioned once per call, Plan 20/21 ordering
   uses that call's already-read bytes, and live evidence receives that same verified
   corpus rather than invoking a second complete scan. All live artifact bytes,
   signatures, collector revocations, timestamps and measurements remain freshly checked.
   Corpus digests now hash raw bytes rather than normalizing line endings: a CRLF-only
   mutation denies too. An older normalized CRLF manifest must be regenerated and
   independently signed for its exact current bytes; it cannot silently reuse authority.
4. `authorize_bound` performs one fresh release verification for both exact-target and
   model-row authorization, accepting no caller-supplied release/approval. Each call
   reads the actual durable evidence batch list once for all rows. Strict response
   parsing produces an immutable proposal-membership index cached by **complete current
   batch and response bytes**, bounded to 32 entries. Receipt hash, provider/model,
   proposal identity, source/support, review, canonical row, trusted ledger, and current
   policy freshness checks are never cached approval.
5. Version-pinned readbacks/head observations do not mutate external state. Lease checks
   remain per observed table, but fresh authorization brackets those read-only loops
   instead of repeating the entire corpus per observation. Receipt/catalog and
   pre-pointer completion boundaries reauthorize. This changes no every-write requirement:
   the service still invokes the fresh guard separately before each actual mutation.

### Measured qualification

All runners use the existing `.venv`, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`,
`-p no:cacheprovider -o addopts=''`; final runs also use
`PYTHONDONTWRITEBYTECODE=1`. The parent waits for a known child PID with a hard
deadline, emits periodic faulthandler stacks, then terminates/kills and reaps only
that owned child if necessary. No shell-background orphan or unbounded full suite.

- Intermediate isolated original recovery test: **1 passed in 51.26s**.
- Full instrumented original recovery case, including A, B and restoration: **1 passed
  in 56.36s under cProfile**, versus the pre-fix 150-second interrupted profile.
  Exactly **707 products in each of three receipts**, **2,124 sink guards** (707 tables
  plus catalog, three times), **2,149 fresh release verifications**, and **one fresh
  release verification per sink** in this composition. No empty typed table was dropped.
  Cumulative prerequisite verification fell to **13.615s** for the completed profiled
  case. These are observed profiles, not a claim about full-suite or cloud latency.
- Scoped trust/live-envelope/admission/writer/target/readback regression: **223 passed,
  1 explicitly deselected in 43.51s**. The deselection avoids duplicating the instrumented
  full-manifest recovery case, which passed separately; it is not an unexecuted test.
  Exact selected paths: performance module (`-k 'not full_manifest_recovery'`),
  `test_ontology_maintenance_release_evidence.py`,
  `test_ontology_maintenance_admission.py`,
  `test_ontology_maintenance_writer_evidence.py`,
  `test_ontology_maintenance_writer_worker.py`,
  sink-authority `test_signed_restore_authority_rejects_wrong_target_and_retained_content`
  and `test_restore_authority_is_refreshed_and_revocation_denies_next_physical_write`,
  materialization `test_partial_write_never_promotes_and_reader_stays_empty`
  and `test_tampered_product_write_is_rejected_by_readback`.
- Guard/recovery batch: **23 individual tests reported PASS** (including the count-gated
  full-manifest case, all three cancellation/lease cases, and separately permitted restore),
  but the 180-second batch deadline interrupted its 24th/final denied-restore case.
  This is **not** a terminal passing batch result. The unfinished case was isolated with
  its own 90-second deadline and **passed in 37.80s**:
  `tests/test_ontology_maintenance_recovery.py::test_revoked_admission_requires_separately_signed_restore_authority[False]`.
- After the last receipt-index strict-decoding/numeric-normalization adjustment:
  `tests/test_ontology_maintenance_performance.py`
  plus `tests/test_ontology_maintenance_writer_evidence.py`,
  `-k 'not full_manifest_recovery'`: **35 passed, 1 deselected in 6.10s**.
  The confidence-index regression preserves valid JSON integer/float confidence equality
  without accepting non-finite response values or bypassing exact receipt response hashes.
- Final-source isolated full-manifest recovery count gate: **1 passed in 47.71s**
  under its own 90-second deadline:
  `tests/test_ontology_maintenance_performance.py::test_full_manifest_recovery_has_linear_authorization_work`.
  This invokes the original troublesome CAS recovery test unchanged, asserting all three
  complete 707-product receipts, 2,124 sink guards, 2,149 fresh release verifications
  and one fresh verification per sink. The periodic 45-second faulthandler dump showed
  active real Delta readback during restoration; the test then completed normally.

The new narrow tests enforce counts rather than brittle CPU timing: one corpus read
per boundary/file, four actual attestation/approval signatures on each offline read,
all 21 signatures on each complete synthetic-live read, one batch-list read per
authorization, and one strict proposal-index parse per exact byte revision. Between
two actual Delta commits, mutations of same-size/same-mtime corpus bytes, revocation,
source identity, supporting evidence, provider receipt, proposal membership, release/
evidence expiry, signature, kill switch and physical target all deny the second write.
Changed same-size/same-mtime live artifact bytes also deny.

### Remaining limits / self-check

The full corrected inherited regression has **not** passed as a complete command;
the stopped parent run is explicitly incomplete. No remote sink, cross-host fencing,
live/native capability, or production release acceptance is established by this repair.
The performance test preserves all 707 products; residual real Delta I/O is not
disguised by table omission, fake clocks, static approvals or timeout suppression.

### Current self-check: PASSED for the bounded repair, not full-phase acceptance

All five scoped files exist; the three source modules and new tests parse successfully.
Scoped Ruff passes; no TODO/FIXME, stub or skipped-test marker was introduced.
The existing whitespace at `maintenance_release.py:193` was left unchanged rather
than sweeping other-owner/pre-existing formatting into this repair. All owned child
test processes completed or were terminated and reaped at their explicit deadline.
The interrupted guard batch is recorded honestly above, with its final case subsequently
passing independently. The parent's full corrected regression remains incomplete.
