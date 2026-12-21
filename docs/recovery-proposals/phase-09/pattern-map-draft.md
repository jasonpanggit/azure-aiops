# Phase 9: Consumer Pivot - Pattern Map

> **Unapproved draft; not execution authority.** Before later use, reconcile these historical
> observations against the Copilot snapshot/drawer recovery and current target code and evidence.
> Commit `ee81f9681` (#566) recovered related changes; the candidate
> `864a3aff69892a5fbcb3eb2fa3bb41677a4c23ce` is not an ancestor of the integration baseline.
> Reassess overlaps, gaps, tests, and dependencies; no requirement or phase
> completion follows from this map. All human, security, and accessibility gates remain.

> **Preserved proposal evidence — not approval or current verification.** This map reflects
> observations in the original NEW worktree, not a fresh audit of this base.
> `web/e2e/snapshot-correction.spec.ts` is now present from #566, and the current drawer
> includes focus restoration. Historical snippets and gap claims below are not current
> verification. Revalidate paths, line numbers, code, and scope before using this map. The
> active `STATE.md` is outside Phase 09; no work or gate is authorized by preserving these notes.

**Mapped:** 2026-12-20
**Files analyzed:** 12 gap-relevant tracked files
**Analogs found:** 12 / 12

## Scope and Evidence Boundary

This historical map concerns proposed Phase 9 gaps: exact browser request-to-ledger snapshot replay and accessible `CopilotDrawer` focus restoration. It intentionally excludes broad implementation, tenant cloud operations, deployment, seeding, and changes to prior plans.

All paths below are tracked source files (`git ls-files` verified in the authorized worktree).

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match Quality |
|-------------------|------|-----------|----------------|---------------|
| `web/src/components/ui/CopilotDrawer.tsx` | component | event-driven / request-response | itself; add invoker capture/restoration here | exact analog |
| `web/src/components/ui/CopilotDrawer.test.tsx` | test | event-driven | existing drawer Vitest suite | exact |
| `web/e2e/snapshot-correction.spec.ts` | test | browser/API/ledger replay | existing Playwright snapshot replay suite | exact |
| `web/e2e/incident-scenario-drawer.spec.ts` | test | browser accessibility | existing drawer viewport/Escape suite | exact |
| `web/src/lib/copilot/page-adapters.ts` | utility / provider | transform / request snapshot | existing typed page adapters | exact |
| `web/src/app/page.tsx` | component | visible-state transform | existing overview adapter caller | role-match |
| `web/src/app/compliance/page.tsx` | component | visible-state transform | existing compliance adapter caller | role-match |
| `src/operations/orchestration_contract.py` | model | transform / identity | existing V2 snapshot and canonical projection | exact |
| `src/operations/page_context.py` | utility/service | validation / transform | existing strict snapshot canonicalization | exact |
| `src/operations/orchestration_service.py` | service | request-response / ledger | existing evidence-generation selection identity | exact |
| `src/operations/investigation_thread_store.py` | service/store | bounded retention / CAS | existing thread history and TTL implementation | exact |
| `src/operations/copilot_request_store.py` | store | deduplicated request admission | existing durable request receipt implementation | exact |

## Pattern Assignments

### `web/src/components/ui/CopilotDrawer.tsx` (component, event-driven)

**Analog:** `web/src/components/ui/CopilotDrawer.tsx` lines 131-185 and 408-451

**Imports pattern** (lines 1-24):
```tsx
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
```

**Entry/focus pattern** (lines 176-185):
```tsx
useEffect(() => {
  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Escape") onClose();
  }
  if (open) {
    document.addEventListener("keydown", onKeyDown);
    panelRef.current?.focus();
  }
  return () => document.removeEventListener("keydown", onKeyDown);
}, [open, onClose, mounted]);
```

**Close surface pattern** (lines 413-451):
```tsx
<button className="copilot-drawer-backdrop" aria-label="Close Operations Copilot" onClick={onClose} />
<aside
  role="dialog"
  aria-label="Operations Copilot"
  aria-modal="false"
  ref={panelRef}
  tabIndex={-1}
>
  <button type="button" className="copilot-drawer-close" aria-label="Close" onClick={onClose}>×</button>
</aside>
```

**Gap pattern:** Capture `document.activeElement` or the exact launcher before opening, and restore it only after unmount/close transition. The close function must be shared by Escape, Close, and backdrop. If the exact invoker is disconnected, use a documented page-local connected launcher fallback; never body fallback. Preserve the non-modal `aria-modal="false"` behavior.

**Verification pattern:** `web/src/components/ui/CopilotDrawer.test.tsx` and `web/e2e/incident-scenario-drawer.spec.ts`.

---

### `web/src/lib/copilot/page-adapters.ts` (utility, transform)

**Analog:** lines 482-483 and 1046-1069

**Stable serialization pattern**:
```ts
export function serializeCopilotSnapshot(snapshot: StrictCopilotEvidenceSnapshotV2): string {
  return stableJson(snapshot);
}
```

**Strict normalization pattern** (lines 1046-1069):
```ts
export function normalizeCopilotSnapshotV2(
  snapshot: CopilotPageSnapshot | CopilotEvidenceSnapshotV2,
): StrictCopilotEvidenceSnapshotV2 {
  if (snapshot.version === "2") {
    if (!isStrictSnapshot(snapshot)) {
      throw new Error("canonical requests require the complete snapshot v2 contract");
    }
    return normalizeStrictSnapshotV2(snapshot);
  }
  // Legacy conversion is explicit and bounded.
}
```

**Copy rules:**
- Frontend snapshot construction must preserve the rendered filters, selections, query, coverage, freshness, and explicit evidence rows.
- Browser-provided generation is not authoritative: backend recomputes it.
- Do not silently rehydrate hidden rows or providers for routine analysis.
- Missing or out-of-bounds evidence must remain explicit and bounded.

---

### `web/src/app/page.tsx` and `web/src/app/compliance/page.tsx` (component, visible-state transform)

**Analog:** adapter callers at overview/compliance lines.

Overview currently exposes loaded situations and the compliance caller passes `domainFilter`, `selectedId`, `violations`, and `totalCount` to the adapter:
```tsx
const complianceCopilot = buildComplianceCopilotContext({
  scope,
  policyName: policy.name,
  domainFilter,
  selectedId: selected?.id ?? null,
  violations: violationPage.pageRows,
  totalCount: visibleViolations.length,
});
```

**Gap evidence:**
- The 2026-12-20 browser/fixture probe found Home P3 and compliance NS selections absent in earlier captured requests.
- Planner follow-up must add exact live-state assertions rather than only unit-builder assertions.
- Copy the pattern in `web/e2e/snapshot-correction.spec.ts`, which correlates rendered rows and request snapshot evidence.

---

### `src/operations/orchestration_contract.py` (model, transform)

**Analog:** lines 254-309 and 379-386

**Server-owned generation pattern**:
```python
def content_generation_id(self) -> str:
    payload = {
        "coverage": self.coverage.model_dump(mode="json"),
        "freshness": sorted(...),
        "evidence": sorted(...),
        "material_claims": sorted(...),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return f"generation:{hashlib.sha256(encoded).hexdigest()}"
```

**Generation rule:** Browser `generation_id` is overwritten by `validate_snapshot`; it is recomputed only from strict bounded content.

**Canonical snapshot hash** (lines 379-386):
```python
def snapshot_hash(self) -> str:
    encoded = json.dumps(
        self.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()
```

Use exact snapshot hashes only for server canonical retained projections. A browser request digest is separate and is not a ledger hash.

---

### `src/operations/page_context.py` (utility/service, validation)

**Analog:** lines 1-135; strict Pydantic and scope validation.

**Authorization pattern:**
- Derive Azure scope attributes only from canonical resource IDs.
- Reject out-of-effective-scope selected/evidence resources.
- Preserve stale/partial/unavailable evidence as uncertainty-qualified and non-actionable.
- Bound snapshot size, row count, row size, and evidence references.

Reusable tests: `tests/test_page_context.py` and `tests/test_page_context_v2.py`.

---

### `src/operations/orchestration_service.py` (service, ledger)

**Analog:** lines 2465-2502 and 5029-5121

**Evidence selection identity pattern**:
```python
payload = {
    "page_kind": snapshot.page_kind,
    "page_id": snapshot.page_id,
    "selected_entities": selected_entities,
    "filters": normalized_filters,
    "query": normalized_query,
    "generation_id": snapshot.content_generation_id(),
    "authorized_scope": current_scope.to_dict(),
}
```

This identity separates:
- `evidence_selection_id`: normalized authorized page selection;
- `evidence_generation_id`: immutable digest of evidence content;
- retained thread turns: principal/scope-bound historical evidence.

It must not be confused with a browser digest or a provider projection generation.

**Ledger turn pattern:** Every turn records `evidence_selection_id`, `evidence_generation_id`, and `retained_evidence` alongside the thread revision. Exact CAS callers must not silently reconcile concurrent revisions.

---

### `src/operations/investigation_thread_store.py` (store, retained ledger)

**Analog:** lines 39-45, 760-833

**Retained-state limitations:**
- 2,000 threads, 12 turns per thread.
- Idle TTL: 60 minutes.
- Absolute TTL: 24 hours.
- History is principal- and scope-bound.
- Scope mismatch, expired idle, expired absolute, missing, corrupt, and storage failure are fail-closed/not-found.
- Historical turns are marked `historical`; they are not current provider observations.
- Scope narrowing restricts/ages previous turns without silently refreshing them.

Tests: exact-thread and history tests in `tests/test_api_copilot_investigation.py`; historical fixture tests in `web/src/components/ui/CopilotDrawer.test.tsx`.

---

### `src/operations/copilot_request_store.py` (store, admission)

**Analog:** lines 25-26 and 100-147

**Exact admission pattern:**
- Request keys follow `req-[13 digits]-[32 hex]`.
- Admission window: 15 minutes.
- Receipt TTL: 24 hours.
- First write is `accepted_outcome_unconfirmed`; no result is replayed or cached.
- Completion stores only exact thread ID/revision; it never stores provider answers.
- The same key can be used to inspect outcome or retry original question, but cannot be redispatched as new work.

Frontend pattern: `/copilot/page.tsx` generates the key, bookmarks it, and requires exact response key/thread/revision confirmation.

---

### `web/src/components/ui/CopilotDrawer.test.tsx` (test)

**Analog:** existing drawer suite.

Copy these verification idioms:
- `screen.getByRole("dialog", { name: "Operations Copilot" })`
- Assert `document.activeElement` is the dialog or inside it after open.
- Assert exact invoker focus after Escape, Close, and backdrop.
- Assert close does not call investigation or change route.
- Assert 390px width, no horizontal overflow, 44px narrow controls.
- Assert 1440px width remains 420-1100px and the underlying page remains visible.
- Assert loading/partial/fallback/error live status and same-snapshot Retry.
- No automated test should claim screen-reader or exact ledger replay beyond its evidence.

---

### `web/e2e/snapshot-correction.spec.ts` (test)

**Analog:** existing rendered-row and request snapshot comparisons.

Use it for exact replay evidence:
- Rendered Overview rows are compared to submitted `situations/visible` evidence.
- Rendered compliance page/pagination/selection are compared to submitted filters and evidence.
- NS/Home P3 gaps are held regression fixtures, not assumed fixed.
- Different sent and retained counts are not a defect by themselves: require exact hash/row equivalence for the claimed replay mode.

`web/e2e/incident-scenario-drawer.spec.ts` remains the viewport and Escape entry baseline; it does not prove exact invoker restoration.

## Shared Patterns

### Scope and Authorization
**Source:** `src/api/routers/copilot.py`, `src/operations/page_context.py`, `src/operations/orchestration_contract.py`

The browser supplies bounded observations, not authority. The server derives effective scope, canonicalizes Azure/domain identities, rejects widened scope, and then executes only governed tools. Every accepted turn remains principal- and scope-bound.

**Limitations:** a passing unit test is not a live-browser or tenant authorization result. Fabric IQ and Foundry behavior remain tenant-dependent.

### Sensitive Snapshot Retention
**Source:** `src/operations/investigation_thread_store.py`, `src/operations/copilot_request_store.py`

Retain opaque thread/request IDs and bounded evidence metadata only. Thread payloads are historical and TTL-bounded. Requests store a request hash and exact continuity references, not an answer replay or provider response. Expiry and scope restrictions must produce honest not-found/historical states rather than rehydration.

Do not print, seed, or duplicate sensitive fixture snapshots outside offline tests.

### Exact, Bounded, and Historical Evidence
**Source:** `src/operations/orchestration_contract.py`, `src/operations/orchestration_service.py`

Report these as distinct:
- exact server-retained canonical snapshot (`snapshot_hash`);
- browser request digest (for offline exact-visible replay comparisons only);
- evidence content generation (`generation:*`);
- page/evidence selection (`selection:*`);
- thread/revision continuity;
- historical turn status after later observations or scope changes.

### Legacy and Compatibility Cases
**Source:** `web/src/lib/copilot/page-adapters.ts`, `src/operations/orchestration_contract.py`, `src/operations/investigation_thread_store.py`

The browser normalizes v1 snapshots to strict v2 only as an explicit compatibility layer. Legacy page snapshots do not bypass strict validation. Legacy session bindings and existing threads must remain bounded and marked historical/unverified where server projection cannot prove exact continuity.

## Verification Patterns

Use only local/offline evidence:

- Backend: `tests/test_page_context.py`, `tests/test_page_context_v2.py`, `tests/test_api_copilot_snapshot.py`, `tests/test_api_copilot_investigation.py`
- Frontend unit: `web/src/components/ui/CopilotDrawer.test.tsx`, `web/src/lib/copilot/page-adapters.test.ts`, `web/src/components/ui/CopilotPageIntegrations.test.tsx`
- Browser: `web/e2e/snapshot-correction.spec.ts`, `web/e2e/incident-scenario-drawer.spec.ts`
- Existing verification receipt: `.planning/phases/09-consumer-pivot/09-VERIFICATION.md`
- Existing UAT: `.planning/phases/09-consumer-pivot/09-UAT.md`
- UI contract: `docs/recovery-proposals/phase-09/ui-contract-draft.md`

Browser/API/ledger replay requires a populated representative fixture and a strict comparison of request snapshot, canonical retained evidence, and ledger IDs/hashes. Screen-reader confirmation remains human-only.

## No Analog Found

No additional analog is needed for the two authorized gaps: both have direct tracked analog implementations/test suites.

## Metadata

**Analog search scope:** Phase 9 context, backend Copilot/orchestration/thread/request stores, frontend drawer/adapters/pages, focused tests and Playwright specs.
**Files scanned:** 11 strong tracked analogs plus focused Phase 9 verification sources.
**Pattern extraction date:** 2026-12-20
