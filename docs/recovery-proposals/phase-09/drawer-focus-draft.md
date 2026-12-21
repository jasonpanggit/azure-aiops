# Drawer focus proposal — unapproved draft

> **Not an executable plan or approval.** Before any later execution is considered, reconcile
> this draft against the Copilot snapshot/drawer recovery and then-current target code and
> evidence. Commit `ee81f9681` (#566) recovered related drawer and page-context changes;
> `864a3aff69892a5fbcb3eb2fa3bb41677a4c23ce` is not an ancestor of the integration
> baseline. Reassess overlap, gaps, tests, and dependencies; equivalence is not established.
> Any new execution requires its own
> authorization, independent review, human accessibility verification, and the original gates.
> Task wording and success criteria below describe possible future work, not completed work.
>
> **Traceability only, not completion metadata:** INV-10 is historical context; this draft
> does not complete, modify, or assert completion of that requirement or Phase 09.

## Historical proposed outcomes (non-executable)

```text
must_haves:
  truths:
    - Closing the shared non-modal Copilot drawer with Escape, its Close control, or backdrop returns keyboard focus to the exact original connected invoker.
    - A disabled or inappropriate connected invoker uses the nearest accessible supported Copilot launcher on the same page; a disconnected invoker uses only a documented same-page or already-defined stable page fallback, never an unrelated page control or document.body.
    - Focus restoration occurs after the drawer is removed; unmount, route/context changes, repeated open cycles, and late responses cannot focus a detached node or cause a late focus jump.
    - Existing drawer behavior remains non-modal, does not trap focus, and continues to abort in-flight work and ignore late responses when closed.
  artifacts:
    - web/src/components/ui/CopilotDrawer.tsx
    - web/src/components/ui/CopilotDrawer.test.tsx
    - web/e2e/incident-scenario-drawer.spec.ts
  key_links:
    - from: web/e2e/incident-scenario-drawer.spec.ts
      to: web/src/components/ui/CopilotDrawer.tsx
      via: Real browser launcher, drawer close paths, and post-close activeElement assertion.
    - from: web/src/components/ui/CopilotDrawer.test.tsx
      to: web/src/components/ui/CopilotDrawer.tsx
      via: Component lifecycle stores the actual invoker and restores it only if still connected.
```

> **Preserved proposal — not approved or executed.** The active `STATE.md` is outside Phase 09;
> this document does not schedule or authorize work. Repository context references must be
> revalidated before any future execution. Independence from 09-12's retention decision does
> not waive reconciliation with the separate recovery or any other approvals or gates.
> Independent code review and human screen-reader/assistive-technology verification remain pending, as does UI-SPEC
> checker approval.
>
> **Baseline observation, not verification:** #566 includes focus restoration and tests for
> close paths and 390px/1440px browser cases. Statements below that restoration is absent
> describe the older proposal, not the current implementation; no test or human pass is
> implied by source inspection.

<objective>
Restore keyboard focus to the original invoker whenever the shared Copilot drawer closes, without changing its non-modal behavior.

Purpose: The existing drawer focuses its panel when opened, but the verified Escape path does not restore focus to the launcher. Restoring the actual invoker keeps keyboard users in the page workflow and prevents focus from being stranded after close.
Output: RED/GREEN component and real-browser coverage for all close paths, exact and fallback invokers, after-removal/unmount behavior, and the UI-SPEC's 390px/1440px viewport requirements, followed by independent code review and verification.
</objective>


<context>
- `.planning/STATE.md`
- `.planning/ROADMAP.md`
- `.planning/REQUIREMENTS.md`
- `.planning/phases/09-consumer-pivot/09-CONTEXT.md`
- `.planning/phases/09-consumer-pivot/09-VERIFICATION.md`
- `.planning/phases/09-consumer-pivot/09-UAT.md`
- `docs/recovery-proposals/phase-09/ui-contract-draft.md`
- `docs/recovery-proposals/phase-09/pattern-map-draft.md`
- `web/src/components/ui/CopilotDrawer.tsx`
- `web/src/components/ui/CopilotDrawerButton.tsx`
- `web/src/components/ui/CopilotDrawer.test.tsx`
- `web/e2e/incident-scenario-drawer.spec.ts`

## Scope and multi-source coverage audit

- **GOAL:** Phase 09's broader consumer-pivot outcome remains covered by the existing plans and gates; this plan closes only the explicitly observed shared-drawer focus-restoration gap.
- **REQ:** `INV-10` is a traceability anchor for this local behavior only. This plan does not claim broader requirement or phase completion.
- **RESEARCH:** Keep the existing shared drawer, current launcher and portal architecture; do not add dependencies or a focus trap.
- **CONTEXT:** Preserve the non-modal accessible Copilot drawer and existing `/agents` behavior. This task changes only focus restoration and tests.
- **UI-SPEC / VERIFICATION:** Preserve exact connected invoker restoration after Escape, Close, and backdrop; disabled/disconnected fallback rules; focus after removal; one-time Escape handling; no focus trap; and 390px/1440px browser coverage. The UI-SPEC's approval state, unresolved considerations, human screen-reader review, and separate live/tenant verification are not altered or represented as completed by this plan.
- The drawer proposal has no dependency on the snapshot-retention decision itself; it may not be executed without first reconciling the separately proposed Copilot recovery and obtaining all applicable approvals.
- Native spec-less edge probes remain unresolved unless an explicit relevant behavior is asserted here. No tenant, cloud, human sign-off, or unrelated historical Phase 09 work is included.
</context>

<tasks>

<task type="tracer" tdd="true">
  <name>Task 1: RED tracer — browser-test focus return and fallbacks at 390px and 1440px</name>
  <files>web/src/components/ui/CopilotDrawer.test.tsx, web/e2e/incident-scenario-drawer.spec.ts</files>
  <read_first>
    web/src/components/ui/CopilotDrawer.tsx
    web/src/components/ui/CopilotDrawer.test.tsx
    web/e2e/incident-scenario-drawer.spec.ts
    web/src/components/ui/CopilotDrawerButton.tsx
    docs/recovery-proposals/phase-09/ui-contract-draft.md
  </read_first>
  <behavior>
    - Test 1: At both 390px and 1440px, open the real `/changes` drawer and independently exercise Escape, visible Close, and backdrop. After `waitFor` confirms the dialog is absent, `document.activeElement` is the exact same connected, enabled originating element for each path.
    - Test 2: A connected but disabled/inappropriate origin returns to the geometrically nearest eligible `.copilot-drawer-trigger[aria-label]` inside the captured page root; ties resolve by DOM order.
    - Test 3: A disconnected origin uses an eligible same-page launcher, or a stable focusable heading/control only if the existing page defines it. If no such same-page destination exists, do not explicitly focus `document.body` or an unrelated/new-page control.
    - Test 4: Closing/unmounting while a request is pending aborts it; a late completion, remount, context change, or new open cycle cannot cause a late focus jump.
    - Test 5: At 390px the drawer uses viewport width without horizontal overflow; at 1440px its width stays within 420–1100px and the page remains visible. Preserve one-time Escape handling and `aria-modal="false"` without a focus trap.
  </behavior>
  <action>Write failing component and real-browser assertions before production changes. Update the existing Playwright drawer coverage to use exactly 390px and 1440px and exercise all three close paths at each width, asserting actual element identity only after the dialog is removed. Add deterministic component fixtures for exact, disabled, disconnected, no-fallback, unmount, remount/context-change, and late-response cases. The no-fallback test must distinguish browser default focus from an explicit `.focus()` call and prove no explicit redirect to body or an unrelated element. Keep all existing drawer and cancellation expectations. Do not change production code in this task.</action>
  <verify>
    <automated>npm --prefix web run test -- --run src/components/ui/CopilotDrawer.test.tsx</automated>
    [UNVALIDATABLE: The planned fallback/unmount assertions are future Task 1 changes; this command was not run during the plan-only revision.]
    <fails_when>Exit status is zero while any required exact/fallback/post-unmount assertion is absent, or a non-zero result is not the expected focus-restoration assertion. Record the actual origin, selected same-page fallback or no-target reason, and focus/close state.</fails_when>
    <automated>npm --prefix web run test:e2e -- e2e/incident-scenario-drawer.spec.ts</automated>
    [UNVALIDATABLE: The 390px/1440px × three-close-path browser matrix is a future Task 1 change; this command was not run during the plan-only revision.]
    <fails_when>The test does not execute 390px and 1440px crossed with Escape, Close, and backdrop, or fails only from startup/network issues. Record each viewport, close mechanism, dialog-removed state, and final `activeElement` identity.</fails_when>
  </verify>
  <done>Focused tests expose the missing restoration behavior and encode the UI-SPEC fallback and viewport matrix; the red result is specific to focus behavior, not server startup or external services.</done>
</task>

<task type="auto" tdd="true">
  <name>Task 2: GREEN — restore focus after drawer removal using the UI-SPEC fallback order</name>
  <files>web/src/components/ui/CopilotDrawer.tsx, web/src/components/ui/CopilotDrawer.test.tsx, web/e2e/incident-scenario-drawer.spec.ts</files>
  <behavior>
    - Test 1: Exact connected, enabled, appropriate invoker wins after the dialog is removed.
    - Test 2: Connected disabled/inappropriate or disconnected invokers fall back to the nearest visible, enabled, accessible `.copilot-drawer-trigger[aria-label]` within the captured page root, using captured origin geometry and DOM-order tie-break; reject hidden, inert, disabled, or `aria-disabled="true"` candidates.
    - Test 3: Only if no eligible launcher exists, use a stable focusable page heading/control already defined by that page; if none exists or the page root has been removed, make no explicit focus call to body or unrelated page controls.
    - Test 4: Close/unmount restore happens after the dialog node is disconnected; newer open/context generations invalidate stale restoration; abort and late completion never change focus.
    - Test 5: All six viewport/close combinations (390px and 1440px × Escape, Close, backdrop) pass exact post-removal focus assertions.
  </behavior>
  <action>Capture the exact active HTMLElement, its page root, origin rectangle, and one-shot generation ticket before initial dialog focus. On close, wait until the dialog is removed; then restore to the exact origin only if it is still connected, enabled, visible, outside inert/hidden subtrees, and not `aria-disabled="true"`. Otherwise select the eligible accessible supported `.copilot-drawer-trigger[aria-label]` in that same connected page root with minimum center-to-center distance from the captured origin rectangle; resolve equal distances by DOM order, excluding hidden, inert, disabled, and `aria-disabled="true"` candidates. If no launcher qualifies, use only a stable focusable heading/control already present and defined by the current page; if no eligible same-page target exists or its root was removed, do not call `.focus()` on body or any unrelated/new-page control. Preserve the one-shot ticket in a document-keyed weak registry so a true React component unmount can complete restoration after its cleanup; schedule consumption in a microtask after DOM removal, verify the dialog is disconnected and the ticket still belongs to the same open/context generation, then clear it. A newer open replaces/invalidates any stale ticket, and no ticket survives after its single attempt. Preserve `aria-modal="false"`, ordinary non-modal navigation, one-time Escape handling, route, snapshot/question state, request abort, and late-response behavior. Do not add a focus trap or change visible copy.</action>
  <verify>
    <automated>npm --prefix web run test -- --run src/components/ui/CopilotDrawer.test.tsx</automated>
    [UNVALIDATABLE: The production focus behavior and regression assertions are future Task 2 changes; this command was not run during the plan-only revision.]
    <fails_when>Any exact-origin, same-page fallback, no-target, after-removal, repeated-open, unmount, or late-response assertion fails; a fallback crosses page roots; or body is explicitly focused. Record each branch and target identity.</fails_when>
    <automated>npm --prefix web run test:e2e -- e2e/incident-scenario-drawer.spec.ts</automated>
    [UNVALIDATABLE: The production fix and six-case viewport/close matrix are future Task 2 changes; this command was not run during the plan-only revision.]
    <fails_when>Any of the 390px/1440px × Escape/Close/backdrop cases fails post-removal invoker identity, viewport sizing, or overflow checks. Record all six case results and post-close target.</fails_when>
  </verify>
  <done>The exact invoker and all UI-SPEC fallbacks work after drawer removal, including unmount/context changes; no stale focus runs, non-modal/cancellation behavior is unchanged, and the browser matrix passes at both required widths.</done>
</task>

<task type="auto">
  <name>Task 3: Independent code review, findings closure, and final verification records</name>
  <files>web/src/components/ui/CopilotDrawer.tsx, web/src/components/ui/CopilotDrawer.test.tsx, web/e2e/incident-scenario-drawer.spec.ts, .planning/phases/09-consumer-pivot/09-13-SUMMARY.md</files>
  <action>Request an independent code review from a reviewer who did not implement Task 2. Give the reviewer the focused diff, the Focus Entry/Focus Restoration/Keyboard Close sections and automated criteria in `docs/recovery-proposals/phase-09/ui-contract-draft.md`, and require findings on exact target identity, same-page fallback selection, unmount timing, stale restoration cancellation, Escape propagation, non-modal semantics, and viewport coverage. Address accepted findings in the scoped files and rerun both automated commands. In the new `09-13-SUMMARY.md`, include validate-only records V-13-01 (component target/fallback/unmount cases with test output), V-13-02 (all six browser viewport/close combinations with dialog-removed and activeElement evidence), and V-13-03 (independent reviewer identity/result and addressed findings). Explicitly leave screen-reader/assistive-technology verification pending: a browser automation result cannot establish human AT usability. If independent review is unavailable, state that accurately and do not claim the review complete.</action>
  <verify>
    <automated>npm --prefix web run test -- --run src/components/ui/CopilotDrawer.test.tsx</automated>
    [UNVALIDATABLE: Final tests and independent review are future Task 3 work; neither was run during the plan-only revision.]
    <fails_when>The focused unit suite fails or the validate-only record omits exact origin/fallback/unmount evidence. Do not represent these automated results as human accessibility verification.</fails_when>
    <automated>npm --prefix web run test:e2e -- e2e/incident-scenario-drawer.spec.ts</automated>
    [UNVALIDATABLE: Final 390px/1440px browser matrix and independent review are future Task 3 work; neither was run during the plan-only revision.]
    <fails_when>The focused browser suite fails or its recorded matrix lacks either 390px or 1440px or any of Escape/Close/backdrop. Do not claim human screen-reader verification from this suite.</fails_when>
  </verify>
  <done>A separate reviewer who did not implement the fix has reviewed the focused change, actionable findings are resolved, the exact component and browser commands pass, and the summary records concrete local evidence while leaving human screen-reader review pending.</done>
</task>

</tasks>

<threat_model>
## Trust Boundaries

| Boundary | Description |
|----------|-------------|
| Browser page → shared drawer | Page controls and event propagation determine which UI owns Escape and where keyboard focus returns. |

## STRIDE Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation Plan |
|-----------|----------|-----------|----------|-------------|-----------------|
| T-09-40 | Information Disclosure | focus restoration after drawer close | low | mitigate | Restore only the exact original connected invoker; never guess a different page control, and test the removed-invoker case. |
| T-09-41 | Denial of Service | shared Escape handler | low | mitigate | Handle Escape once while open, preserve page-level behavior otherwise, and verify drawer close does not leave keyboard focus stranded or disrupt cancellation. |
| T-09-SC | Tampering | npm/pip/cargo installs | high | mitigate | No package install is planned; any later dependency proposal requires the package-legitimacy audit and blocking human gate first. |
</threat_model>

<verification>
Run `npm --prefix web run test -- --run src/components/ui/CopilotDrawer.test.tsx` and `npm --prefix web run test:e2e -- e2e/incident-scenario-drawer.spec.ts`. Record validate-only evidence V-13-01 for exact/fallback/unmount unit behavior and V-13-02 for the six 390px/1440px × Escape/Close/backdrop browser cases, including dialog removal before focus assertions. Record independent review as V-13-03. Human screen-reader/AT use remains unvalidatable by these local tests and must remain pending as a separate human gate.
</verification>

<success_criteria>
After the dialog is removed, an appropriate connected invoker regains exact focus; otherwise the precise same-page fallback order is followed without explicit body/unrelated focus. Unmount, remount/context, and late response cases are safe; all six required viewport/close browser cases and focused component tests pass; independent code review is complete. Human screen-reader/AT and unrelated Phase 09 gates remain pending.
</success_criteria>

<output>
Create `.planning/phases/09-consumer-pivot/09-13-SUMMARY.md` when done
</output>
