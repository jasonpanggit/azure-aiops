# Snapshot replay proposal — unapproved draft

> **Not an executable plan or approval.** Before any later execution is considered, reconcile
> this draft against the Copilot snapshot/drawer recovery, the then-current target code, and
> evidence. Commit `ee81f9681` (#566) recovered related page-context and drawer changes;
> `864a3aff69892a5fbcb3eb2fa3bb41677a4c23ce` is not an ancestor of the integration
> baseline. This does not establish equivalence or exact ledger replay. Reassess overlap,
> gaps, tests, and dependencies. Any new execution requires its own
> authorization and all original gates, including the blocking human retention decision.
> Task wording and success criteria below describe possible future work, not completed work.
>
> **Traceability only, not completion metadata:** INV-09 and INV-10 are historical context;
> this draft does not complete, modify, or assert completion of either requirement or Phase 09.

## Historical proposed outcomes (non-executable)

```text
must_haves:
  truths:
    - A supported browser snapshot can be structurally compared with the authorized, normalized snapshot returned by that same principal's retained local API history.
    - Exact evidence rows and their order, request/effective scope, page/snapshot identity, and existing generation/selection identities remain distinguishable and verifiable.
    - Legacy, unsupported, oversized, expired, foreign-principal, and narrowed-scope history never appears to provide exact replay when it does not; expiry claims are limited to existing cleanup and confirmed physical document removal.
  artifacts:
    - web/e2e/copilot-ledger-replay.spec.ts
    - tests/fixtures/copilot_ledger_api.py
    - src/operations/investigation_thread_store.py
    - tests/test_api_copilot_investigation.py
  key_links:
    - from: web/src/lib/copilot/page-adapters.ts
      to: src/api/routers/copilot.py
      via: Browser POST to the real local investigations endpoint with the page adapter's complete typed snapshot and scope.
    - from: src/api/routers/copilot.py
      to: src/operations/orchestration_service.py
      via: Validated request normalization and turn recording.
    - from: src/operations/orchestration_service.py
      to: src/operations/investigation_thread_store.py
      via: Authorized retained-turn history returns versioned snapshot data without reconstructing it from digests or identities.
```

> **Preserved proposal — not approved or executed.** The active `STATE.md` is outside Phase 09;
> this document does not schedule work or grant authority. Its context references have been
> localized to this worktree and must be revalidated before any future execution.
> `web/e2e/snapshot-correction.spec.ts` is now present from #566; its presence does not prove
> the proposed browser-to-retained-ledger replay. The proposed ledger fixture, config, replay
> spec, and summary were absent from the integration baseline when checked.
> Task 2 remains a blocking human decision after Task 1; no new durable snapshot copy is
> approved here. All original scope, security, independent-review, and verification gates remain.

<objective>
Establish whether the real browser request can be replayed exactly from the principal- and scope-authorized retained local ledger, then close only the evidenced local replay gap under existing bounds and retention authority.

Purpose: The current retained turn records bounded evidence and canonical identities, which do not by themselves prove that the browser's complete supported snapshot survived normalization and durable persistence. This plan exercises the canonical request/history routes across a process restart, compares the proposal against the established contract, and requests a human decision only if the measured data or policy delta is materially consequential or exceeds source authority.
Output: An offline real-browser-to-local-API replay regression using a durable file-backed store, a concrete source-policy/validate-only record, and—if allowed—a bounded versioned retained-snapshot contract with existing principal, scope, expiry, and cleanup behavior.
</objective>


<context>
- `.planning/STATE.md`
- `.planning/ROADMAP.md`
- `.planning/REQUIREMENTS.md`
- `.planning/phases/09-consumer-pivot/09-CONTEXT.md`
- `.planning/phases/09-consumer-pivot/09-RESEARCH.md`
- `.planning/phases/09-consumer-pivot/09-VERIFICATION.md`
- `.planning/phases/09-consumer-pivot/09-UAT.md`
- `src/operations/orchestration_contract.py`
- `src/operations/orchestration_service.py`
- `src/operations/investigation_thread_store.py`
- `src/api/routers/copilot.py`
- `web/src/lib/copilot/page-adapters.ts`
- `web/e2e/snapshot-correction.spec.ts`
- `tests/test_api_copilot_investigation.py`

## Scope and multi-source coverage audit

- **GOAL:** Phase 09's broader consumer-pivot outcome remains the responsibility of the existing Phase 09 plans and gates. This plan closes only the verified request-to-retained-history replay gap; it does not claim the whole phase goal is newly satisfied.
- **REQ:** `INV-09` and `INV-10` are included as phase traceability anchors only. Passing these local replay checks does not claim completion of their broader acceptance criteria or any other historical Phase 09 gap.
- **RESEARCH:** Preserve the typed and bounded snapshot contract, canonical selection/generation identity distinctions, principal/scope authorization, history retention limits, and fail-closed behavior. Do not treat a digest, evidence count, synthetic response, or identity label as the retained request.
- **CONTEXT:** Preserve the typed/versioned bounded snapshot, analyze-the-supplied-snapshot/no-silent-rehydration, and no-change-to-`/agents` decisions. Do not change any request bound or TTL. Task 1 performs offline diagnosis without adding retention. Task 2 is the explicit human decision checkpoint after that diagnosis; it offers no-new-copy/leave-gap-open alternatives, and only the human can authorize a durable copy within stated bounds.
- **Existing contract to measure, not guess:** `src/operations/orchestration_contract.py` sets `MAX_SNAPSHOT_BYTES = 128 * 1024` (131,072 bytes), `MAX_SNAPSHOT_EVIDENCE = 200`, and `MAX_EVIDENCE_ROW_BYTES = 8 * 1024`; `src/operations/investigation_thread_store.py` sets `MAX_TURNS = 12`, `IDLE_TTL_SECONDS = 3600`, and `ABSOLUTE_TTL_SECONDS = 86400`. The worst-case additional snapshot payload under those current per-request/per-thread bounds is 12 × 131,072 = 1,572,864 bytes per thread before JSON envelope overhead; at `MAX_THREADS = 2,000`, the arithmetic upper bound is 3,145,728,000 bytes before envelope/other turn data and is not an occupancy forecast.
- **Current persistence/auth/scope behavior:** `OneLakeDocumentStore(local_path)` is file-backed; `configure_ledger_store(documents)` wires the canonical ledger and thread store, whereas local runtime configuration may otherwise leave `documents=None` and report `memory_only`. Use the explicit local file-backed store in tests. Canonical history checks `CurrentPrincipal` and `ReadScope`; `read_snapshot` does not renew the TTL and restricts rows when historical scope is narrower. Existing cleanup physically deletes expired thread documents when the document-store delete succeeds. No user-facing canonical thread-delete route is established by this scope; do not claim or test one as available.
- **VERIFICATION/UAT boundaries:** This plan does not close pending tenant/provider checks, screen-reader review, repository-wide identity classification, or other historical gaps. Native spec-less edge probes and the unresolved UI-SPEC considerations remain uncertainty unless this plan's exact assertions resolve a named local case.
- The authorized local harness must execute the real browser request through the real local FastAPI route, API authentication, request validation/normalization, turn recording, and history read. Stub only external evidence providers with local fixtures; do not mock the Copilot POST or history response, contact Entra/Azure/Fabric/Foundry, or use live tenant data.
- The current STATE position is outside Phase 09. This gap plan does not reconcile or rewrite STATE, ROADMAP, existing plans, UAT, VERIFICATION, or validation artifacts.
</context>

<tasks>

<task type="tracer" tdd="true">
  <name>Task 1: RED tracer — capture one browser request through real local ledger history</name>
  <files>tests/fixtures/copilot_ledger_api.py, web/playwright.copilot-ledger.config.ts, web/e2e/copilot-ledger-replay.spec.ts</files>
  <read_first>
    tests/test_api_copilot_investigation.py
    web/playwright.config.ts
    web/e2e/snapshot-correction.spec.ts
    web/src/lib/api-client.ts
    web/src/lib/copilot/page-adapters.ts
    src/api/routers/copilot.py
  </read_first>
  <behavior>
    - Test 1: A supported page makes a real browser POST to `POST /api/v1/copilot/investigations` on the local FastAPI server using the configured local dev token and actual `StaticTokenAuthenticator`, request validation, normalization, and turn recording; compare every normalized snapshot field and evidence row order, not a digest or count.
    - Test 2: Correlate first POST response `thread_id`/`thread_revision` with `GET /api/v1/copilot/threads/{thread_id}/history?expected_revision={thread_revision}`; then submit a second real browser POST with that same `thread_id` and `expected_thread_revision` exactly equal to the first response revision, assert the returned `thread_revision` is exactly the expected revision plus one, and read history at the returned revision.
    - Test 3: Keep request/effective scope, page/snapshot identity, `generation_id`, `evidence_generation_id`, and `evidence_selection_id` as separate values; assert each where present.
    - Test 4: Use an explicit `OneLakeDocumentStore` rooted in a temporary local directory; assert `durability == "durable"`, stop and restart the API process using the same directory, then read the exact thread history from the restarted process. Memory-only or dictionary-backed storage does not satisfy this test.
    - Test 5: Cover the Home overview's actual priority/recency view (do not invent a P3 selector absent from source) and the Compliance `NS` domain filter; assert the browser payload and rendered fixture rows agree.
    - Test 6: Assert a legacy or absent snapshot is reported unavailable rather than reconstructed from retained evidence or identifiers.
  </behavior>
  <action>First write the end-to-end assertion and local harness, then run it RED before changing production persistence. Use synthetic fixture data only; never use production, tenant, or personal data. Start the page in a real browser and point `NEXT_PUBLIC_AIOPS_API_BASE_URL` directly at the loopback FastAPI server. Set the same fixed local `AIOPS_DEV_TOKEN` in Next and the server's `StaticTokenAuthenticator`; let the existing `/api/dev-token` path obtain it, and do not involve Entra. Assemble the API from the repository's `create_app` and synthetic fixture-only providers, explicitly call `configure_ledger_store(OneLakeDocumentStore(temp_local_directory))`, and use a supervisor that can stop/restart the API process without clearing that directory. Do not intercept, fulfill, replace, or mock the Copilot POST or canonical thread-history GET in Playwright. Assert the exact endpoints, first/second POST revision correlation, durable status, and a post-restart GET using the returned revision. Keep all provider access local and fail closed if the route attempts an external connection. Do not edit production persistence or add dependencies in this task. Do not assume the full snapshot is absent or that a new durable copy is required: compare all supported request fields with the actual same-principal history before the checkpoint. In `09-12-SUMMARY.md`, write validate-only records V-12-01 (source symbols and current bounds/TTL), V-12-02 (exact incremental serialized fields/bytes compared with the existing turn and stated storage arithmetic), V-12-03 (actual browser POST, correlated revisions, canonical history GET, durable status and post-restart read), and V-12-04 (precise unvalidatable limits: no Microsoft account connected, so Entra/tenant behavior is not established; no canonical user-facing thread-delete route found, so only expiry cleanup's physical removal can be claimed). Make the expected RED assertion identify missing full-snapshot equality specifically; unrelated startup/auth/network failures are not acceptable evidence.</action>
  <verify>
    <automated>npm --prefix web run test:e2e -- --config=playwright.copilot-ledger.config.ts e2e/copilot-ledger-replay.spec.ts</automated>
    [UNVALIDATABLE: The dedicated config and browser spec are future Task 1 outputs and do not yet exist; this command was not executed during the plan-only revision.]
    <fails_when>Exit status is zero while retained history lacks full structural equality, the POST thread/revision fields do not correlate with the named history route, or a restart loses the thread; a non-zero result that is only startup/auth/network failure is not expected RED evidence. Record exact request/response JSON paths, history URL and revision, durability, and first snapshot difference.</fails_when>
  </verify>
  <done>The dedicated offline browser test exercises the real local request-to-history path and establishes either exact replay or a specific reproducible missing-snapshot failure; it cannot pass from mocked Copilot responses, digests, counts, or synthetic history. Summary records V-12-01 through V-12-04 provide source-backed validate-only results and precise unvalidatable reasons before the decision checkpoint.</done>
</task>

<task type="checkpoint:decision" gate="blocking-human">
  <name>Task 2: Decide on any additional durable snapshot copy after offline diagnosis</name>
  <decision>Given Task 1's real browser/API/history/restart evidence and source-policy record, choose whether exact replay needs a new retained snapshot copy, whether that copy is authorized under the current bounds and lifecycle, or whether the gap remains open.</decision>
  <context>Task 1 must finish before this checkpoint and must not add snapshot fields or otherwise expand durable retention. Do not assume a new copy is necessary: inspect whether the exact complete normalized browser snapshot is already recoverable from the existing authorized history. If Task 1 proves it is already recoverable, select the no-new-copy path. If it is absent, compare the exact incremental fields/bytes and sensitivity against the existing turn and policy before approving any new durable copy. Existing bounds are 128 KiB (131,072 bytes) per snapshot, at most 200 evidence rows and 8 KiB per row; the thread holds at most 12 turns with a 60-minute idle TTL and 24-hour absolute TTL. Twelve maximum-size snapshots add at most 1,572,864 bytes per thread before JSON envelope overhead; at 2,000 threads the arithmetic upper bound is 3,145,728,000 bytes, not an occupancy forecast. A permitted local test store must be `OneLakeDocumentStore` on a local path, not memory-only; production history remains principal-bound and scope-narrowed, reads do not renew TTL, and physical removal is asserted only through existing expiry cleanup when document deletion succeeds. No user-facing delete operation has been found in the canonical router. The drawer proposal does not depend on this retention decision; before any execution it still requires reconciliation with the separately proposed Copilot recovery and all applicable approvals.</context>
  <options>
    <option id="no-new-copy">No new snapshot retention. If Task 1 proves the complete snapshot already survives in the existing authorized history, proceed only with a read/projection correction using that existing durable record. If it does not, make no sensitive storage change and leave exact replay open.</option>
    <option id="approve-bounded-snapshot-copy">Approve a new durable copy only if Task 1 proves it is absent and the evidence demonstrates the exact incremental fields, serialized-size effects, and source authority. Approval is limited to the current 128 KiB/200-row/8 KiB-row bounds, existing 12-turn/60-minute-idle/24-hour-absolute lifecycle, same local durable thread document, existing principal authorization and scope narrowing, and physical removal only via existing expiry cleanup. Any changed limit, TTL, auth, scope, or cleanup policy is not covered.</option>
    <option id="decline-and-leave-gap-open">Decline any additional sensitive durable copy and leave exact snapshot replay open, preserving the Task 1 diagnosis without implementing retention expansion.</option>
  </options>
  <resume-signal>Record exactly `no-new-copy`, `approve-bounded-snapshot-copy`, or `decline-and-leave-gap-open` with the selected evidence and rationale.</resume-signal>
  <done>The decision follows the real offline diagnosis, distinguishes an already-retained snapshot from a new copy, states the explicit bounds and incremental data burden, and cannot authorize a broader storage/auth/scope/TTL change.</done>
</task>

<task type="auto" tdd="true">
  <name>Task 3: Persist and authorize only the approved replay contract</name>
  <files>src/operations/orchestration_contract.py, src/operations/orchestration_service.py, src/operations/investigation_thread_store.py, src/api/routers/copilot.py, tests/test_api_copilot_investigation.py, web/e2e/copilot-ledger-replay.spec.ts, .planning/phases/09-consumer-pivot/09-12-SUMMARY.md</files>
  <behavior>
    - Test 1: An approved supported snapshot is stored with its explicit schema version and enforced limits, and history returns a structurally equal normalized snapshot including evidence-row order.
    - Test 2: Existing generation/selection identity fields remain unchanged and separate from the retained snapshot; request and effective scope remain explicit.
    - Test 3: Missing legacy snapshot data is reported unavailable; unsupported/oversized input fails explicitly before a turn is persisted.
    - Test 4: Foreign principals cannot read the snapshot; narrowing scope applies the established historical-scope rules without exposing rows beyond the current authorization.
    - Test 5: Existing expiry cleanup removes the added snapshot with its thread document when the document-store delete succeeds; compatibility with already stored records remains covered. Do not imply a user-facing deletion operation.
  </behavior>
  <precondition>Task 2 records `approve-bounded-snapshot-copy`, or records `no-new-copy` after Task 1 proved the complete snapshot is already present. For the no-copy branch, proceed only if a read/projection correction is needed; if the route already returns exact authorized history, make no production change and record that evidence. For `decline-and-leave-gap-open`, or `no-new-copy` when the snapshot is absent, stop without production writes.</precondition>
  <action>Follow Task 2's exact branch. For `no-new-copy` with a complete snapshot already present, make only a required read/projection correction to expose the already-authorized record; if no correction is needed, make no production change and record the passing evidence. Do not add durable fields on this branch. For `approve-bounded-snapshot-copy`, persist the complete validated normalized snapshot as ordered structured data within the existing 128 KiB/200-row/8 KiB-per-row limits and existing 12-turn, 60-minute idle, 24-hour absolute lifecycle; do not extend any bound or TTL. Persist it in the same file-backed/durable thread document configured by the service; never treat `documents=None`/`memory_only` as proof of durability. Preserve request scope, effective authorized scope, page/snapshot identity, `generation_id`, `evidence_generation_id`, and `evidence_selection_id` as distinct values. Reject unsupported/over-limit input before turn persistence with an explicit validation error; report older records without snapshots as unavailable rather than synthesizing them. History must remain authenticated and principal-bound, apply current scope-narrowing behavior, and avoid renewing TTL. Test only existing expiry cleanup and confirm physical document removal when document-store deletion succeeds; do not claim a user-facing thread deletion route. Preserve backward compatibility and all identity values. After any production change, obtain an independent code review from a reviewer who did not implement the change, focused on whether a new copy was necessary, approved retention scope, limits, authorization, scope narrowing, expiry/physical cleanup, and post-restart reads; fix accepted findings and rerun verification. No new dependency or external service is permitted.</action>
  <reversibility rating="costly">The added persisted snapshot fields are covered by existing thread cleanup, but a deployment that relaxes the current limits, TTL, auth, or scope controls is outside this action and requires a separate explicit decision.</reversibility>
  <verify>
    <automated>uv run pytest -q tests/test_api_copilot_investigation.py</automated>
    [UNVALIDATABLE: The new snapshot-retention, scope, expiry-cleanup and restart assertions are future Task 3 changes; this command was not executed during the plan-only revision.]
    <fails_when>Any unauthorized-principal or narrowed-scope read exposes data; any legacy/oversized case fabricates replay or persists a turn; expiry cleanup fails to remove the expired file-backed document; or exact snapshot/order/revision comparison fails. Capture route status, exact history route/query, ledger/history field paths, and asserted limits.</fails_when>
    <automated>npm --prefix web run test:e2e -- --config=playwright.copilot-ledger.config.ts e2e/copilot-ledger-replay.spec.ts</automated>
    [UNVALIDATABLE: The dedicated config/spec and approved-or-no-copy implementation branch are future plan outputs; this command was not executed during the plan-only revision.]
    <fails_when>The real browser POST-to-canonical-history comparison differs in any supported snapshot field, row order, scope, page identity, or existing generation/selection identity; POST thread/revision values do not match history queries; or history fails after API process restart from the same local document directory. Report the first differing JSON path.</fails_when>
  </verify>
  <done>After the explicit checkpoint, exact supported local replay passes through the real browser POST, correlated POST revisions, canonical thread history route, and post-restart file-backed read. Any new sensitive copy is implemented only under `approve-bounded-snapshot-copy`; `no-new-copy` never adds persistence, and absent data under that choice or `decline-and-leave-gap-open` leaves the gap open. Tests prove unchanged bounds, principal/scope behavior, legacy behavior, and expiry cleanup's physical removal. Independent code review is complete and findings are addressed; record it as V-12-05 in the summary.</done>
</task>

</tasks>

<threat_model>
## Trust Boundaries

| Boundary | Description |
|----------|-------------|
| Browser → local API | Browser-supplied snapshot and scope are untrusted; API authentication, validation, and authorization must run on the real request. |
| API → retained thread history | Snapshot data crosses into principal- and scope-bound persistence and must obey approved limits, expiry, and existing cleanup's physical-removal behavior. |

## STRIDE Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation Plan |
|-----------|----------|-----------|----------|-------------|-----------------|
| T-09-37 | Information Disclosure | `src/operations/investigation_thread_store.py` | high | mitigate | Compare the additional sensitive-data copy against existing source authority before storage; retain only under the existing principal/scope controls and TTL; exercise foreign-principal, narrowed-scope, and expiry-cleanup cases. |
| T-09-38 | Tampering | request normalization and versioned retained snapshot | medium | mitigate | Validate the complete typed contract and version before recording; compare the exact supported normalized structure and ordered rows end-to-end; never reconstruct from identifiers or digests. |
| T-09-39 | Denial of Service | snapshot validation and thread storage | medium | mitigate | Keep the current 128 KiB/200-row/8 KiB-per-row request bounds and existing 12-turn cap; reject oversized input before persistence and measure aggregate storage exposure. |
| T-09-SC | Tampering | npm/pip/cargo installs | high | mitigate | No package install is planned; if implementation establishes a dependency is essential, stop for the package-legitimacy audit and blocking human gate before any install. |
</threat_model>

<verification>
Run `uv run pytest -q tests/test_page_context.py tests/test_api_copilot_investigation.py tests/test_investigation_thread_store.py` and `npm --prefix web run test:e2e -- --config=playwright.copilot-ledger.config.ts e2e/copilot-ledger-replay.spec.ts`. Record validate-only evidence for the 128 KiB/200-row/8 KiB bounds, 12-turn/60-minute/24-hour retention, local file-backed durability, auth/scope rules, and exact storage delta. Browser evidence must include the canonical POST and `GET /api/v1/copilot/threads/{thread_id}/history?expected_revision=...` revisions before and after a process restart. Entra/tenant behavior is accurately unvalidatable offline because no Microsoft account is connected; do not infer it from the local dev token. A user-facing delete operation is also unvalidated unless a real authorized route is found.
</verification>

<success_criteria>
The exact local replay gap is closed only if a real browser POST's supported normalized snapshot and ordered evidence rows are returned unchanged by that same principal's canonical thread history, POST and GET revisions correlate, and history survives an API process restart backed by the same local files. Bounds, TTL, scope, auth, expiry cleanup, and physical document removal are evidenced; independent code review is complete. If snapshot retention needs a consequential policy decision, retain the gap until that decision is explicit. Do not claim Entra/tenant or manual delete verification, or all of `INV-09`, `INV-10`, or Phase 09 complete.
</success_criteria>

<output>
Create `.planning/phases/09-consumer-pivot/09-12-SUMMARY.md` when done
</output>
