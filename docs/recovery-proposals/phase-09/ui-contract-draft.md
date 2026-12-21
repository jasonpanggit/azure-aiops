> **Preserved unapproved draft — not executed.** Historical observations below
> describe the original NEW worktree and require revalidation against the current base. The
> active `STATE.md` is outside Phase 09; preservation does not authorize implementation.
> Checker sign-off and human accessibility verification remain pending.
> Before later use, reconcile this draft with then-current target code and evidence. Commit
> `ee81f9681` (#566) recovered related drawer and page-context changes; candidate
> `864a3aff69892a5fbcb3eb2fa3bb41677a4c23ce` is not an ancestor of the integration baseline.
> The current drawer includes focus restoration, so historical claims below that it is absent
> are not current verification. Reassess overlap, gaps, tests, and dependencies; no requirement
> or phase completion follows from this draft.

# Phase 09 — UI Design Contract

> Proposed visual and interaction contract for a shared contextual Copilot drawer accessibility gap.
> Scope is focus entry/restoration, Escape and close control behavior, narrow/wide responsive operation,
> and screen-reader status. No visual redesign is authorized.

---

## Design System

| Property | Value |
|----------|-------|
| Tool | none |
| Preset | not applicable |
| Component library | manual React/CSS components with `@fluentui/react-components@9.74.6` and Fluent icons installed |
| Icon library | `@fluentui/react-icons@2.0.335` |
| Font | `"Segoe UI Variable"`, `"Segoe UI"`, Arial, sans-serif |

Observed in `web/src/app/globals.css`.
There is no `components.json`; shadcn was not initialized or modified.

---

## Component Inventory

Enumerated by `node -p "require('./web/node_modules/@fluentui/react-components/package.json').version"` and `find web/src/components/ui -maxdepth 1 -type f -name '*.tsx'` — 35 local UI TSX files — `@fluentui/react-components@9.74.6` — 2026-12-20.

Mismatch: no shadcn `components.json` exists, so there is no shadcn component inventory; the filesystem has 35 local UI TSX files.

| Component | Import path | Notes |
|-----------|-------------|-------|
| CopilotDrawer | `@/components/ui/CopilotDrawer` | Shared contextual side-panel; remediation target |
| CopilotDrawerButton | `@/components/ui/CopilotDrawerButton` | Icon-first accessible launcher |
| CopilotCitations | `@/components/ui/CopilotCitations` | Citation list in drawer answers |
| StatusBadge | `@/components/ui/StatusBadge` | Visible evidence/tool status |
| EvidenceBar | `@/components/ui/EvidenceBar` | Freshness and evidence metadata |
| MarkdownLite | `@/components/ui/MarkdownLite` | Bounded narration rendering |
| StructuredData | `@/components/ui/StructuredData` | Governed tool result rendering |

This table is a known-good list, not a closed allowlist.

---

## Spacing Scale

Prescriptive scale for future design decisions (must be multiples of 4):

| Token | Value | Usage |
|-------|-------|-------|
| xs | 4px | Close/expand icon padding, small internal gaps |
| sm | 8px | Compact element and status gaps |
| md | 16px | Drawer header/body padding, default spacing |
| lg | 24px | Layout separation where already used |
| xl | 32px | Large layout gaps |
| 2xl | 48px | Major section breaks |
| 3xl | 64px | Page-level spacing |

Prescriptive and existing CSS are intentionally separate:
- The scale above applies to new spacing decisions only.
- This accessibility remediation does not require changing established drawer spacing to match the scale.

Observed existing legacy CSS (compatibility facts, not redesign targets):
- `.copilot-drawer-header-actions` uses `gap: 12px`.
- Existing control height is `40px`; the existing mobile breakpoint sets `--control-height: 44px`.
- Existing drawer widths remain 420px minimum, 760px wide mode, and 1100px hard maximum.
- Existing narrow override is `width: 100% !important` at viewport widths 640px and below.
- Under `@media (max-width: 640px)`, `.copilot-drawer-header`, `.copilot-drawer-body`, and `.copilot-drawer-composer` use `padding-right: 14px` and `padding-left: 14px`; `.copilot-answer` uses `padding: 14px`.
- The 12px and 14px values are legacy implementation exceptions, not additions to or replacements for the prescriptive scale.
- No visual normalization or unrelated spacing change is authorized.

---

## Typography

Prescriptive typography contract for future UI decisions:

| Role | Size | Weight | Line Height |
|------|------|--------|-------------|
| Body | 14px | 400 | 1.5 |
| Label | 12px | 600 | 1.5 |
| Heading | 16px | 600 | 1.2 |
| Display | 28px | 600 | 1.2 |

Prescriptive and existing CSS are intentionally separate:
- The table above applies to new typography decisions only.
- The 28px display role is app-wide and is not a drawer requirement.
- This remediation does not require or imply resizing, restyling, or redesigning the existing drawer.

Observed existing legacy drawer CSS (compatibility facts, not redesign targets):
- `.copilot-drawer-title h2` uses `16px`.
- `.copilot-drawer-title p` and `.copilot-live-status` use `12px`.
- `.copilot-drawer-welcome p` and `.copilot-drawer .copilot-tool-result` use `13px`.
- `.copilot-drawer-composer textarea` inherits `font: inherit`.
- Drawer close/expand controls use their existing 20px/15px icon text sizes.

---

## Color

| Role | Value | Usage |
|------|-------|-------|
| Dominant (60%) | `#eef2f7` canvas / `#ffffff` surface | Page and drawer surfaces |
| Secondary (30%) | `#fafafa` / `#f0f2f5` subtle surfaces | Status areas, tool cards, subdued controls |
| Accent (10%) | `#0f6cbd` brand; `#115ea3` hover | Primary send/action controls and existing brand focus |
| Destructive | `#b42318` | Destructive status only; no destructive action in this phase |

Accent reserved for:
- Launcher and Send/Retry/primary drawer actions
- Existing focus ring
- Live-status left accent
- Existing verified/brand UI affordances

Do not expand accent use to findings, decorative text, or unrelated surfaces.

---

## Copywriting Contract

| Element | Copy |
|---------|------|
| Primary CTA | `Send` |
| Empty state heading | None; preserve existing drawer welcome text |
| Empty state body | `Ask about this view. Answers stay scoped, grounded, and reviewable.` |
| Loading status | `Gathering the visible page evidence and checking governed sources…` |
| Partial status | `Partial evidence: review freshness and source warnings before relying on this result.` |
| Fallback status | `Deterministic evidence is shown. Review source coverage and response details.` |
| Error state | `The request failed. Retry the same bounded page snapshot.` |
| Retry action | `Retry` |
| Destructive confirmation | None; no destructive action is in scope |

Preserve existing close label `Close`; preserve dialog name `Operations Copilot`.

---

## Interaction and Accessibility Contract

### Scope

This contract covers only:
- entry of keyboard and pointer focus into the shared drawer
- restoration of focus to the exact launcher/invoker after close
- Escape and visible Close/backdrop dismissal
- narrow and wide responsive rendering
- polite live status and named dialog announcements
- preservation of the staged loading/partial/fallback/error states

This contract does not authorize visual redesign, new drawer copy, new UX, or changes to snapshot/synthesis behavior.

### Focus Entry

- Activation of the shared launcher opens `<div role="dialog" aria-label="Operations Copilot">`/aside with `role="dialog"`.
- Before opening, capture `document.activeElement` or the launcher element used to open the drawer.
- On open, give the dialog initial focus. Because the drawer is non-modal, normal keyboard navigation may continue outside the drawer when the user moves focus there; do not imply that focus is trapped or that the underlying page becomes inaccessible.
- Initial dialog focus remains the dialog container at `tabIndex=-1`; it must not silently focus an unrelated page control.
- Subsequent keyboard Tab order follows DOM order: drawer controls, prompts/actions, evidence details, and the composer.
- Do not add positive `tabIndex` values.
- This remediation does not request or prescribe a focus trap. The current implementation reports `aria-modal="false"` and leaves the underlying page rendered; preserve that established non-modal behavior.
- The accessibility requirement is explicit focus entry and reliable focus return, not conversion of the drawer into a modal or adoption of a separate focus-trapping strategy.

### Focus Restoration

- This is unresolved implementation work. Current observed behavior moves focus into the dialog on open but does not restore the launcher after Escape; it must be remediated.
- Closing with Escape, the visible Close control, or the backdrop must restore focus to the exact invoker element captured when the drawer opened, after the drawer is removed, if that element is still connected and has not been replaced.
- If the exact invoker remains connected but is disabled or no longer appropriate, return focus to the nearest accessible supported Copilot launcher on the same page.
- If the exact invoker is unavailable or disconnected, do not guess an unrelated control and do not fall back to `document.body`. Use a documented page-local launcher fallback that remains connected and has an accessible name, or preserve focus on a stable page heading/control only if the page already defines such a destination.
- Restore focus after unmount/close transition, not before the dialog is removed.
- If a request is in progress, close/cancel behavior must not leave focus on a detached node or create a late focus change.
- Repeated open/close cycles and remount/context changes must retain the captured invoker and its fallback rules.

### Keyboard Close

- Escape is handled once and closes only the open drawer.
- Escape must not also activate page-level Escape handlers.
- Close must not submit or mutate snapshot/question state.
- Opening and closing must not navigate or replace the `/agents` route.

### Responsive Behavior

- At 640px and below, drawer width is 100vw and the launcher label may remain icon-only.
- Above 640px, preserve 420px minimum, 760px wide mode, and 1100px maximum.
- Drawer height remains full viewport, body scroll is vertical, and text remains horizontally contained.
- Mobile controls preserve at least 44px height through the existing `--control-height: 44px` breakpoint.
- The resize handle and widen/narrow control remain hidden at 640px and below.
- The close control remains visibly and keyboard operable at all widths.

### Visible-Snapshot and Ledger Replay

- This work does not infer or claim exact request-to-ledger replay has been implemented or passed.
- Existing page snapshot construction and focused drawer tests prove parts of the visible-context path, but they do not establish exact replay for every supported page.
- Exact replay remains unresolved implementation/verification work: on Home, Network, exposure/CVE, compliance, situations, and remediation, rendered filters/selections/evidence must be compared against the submitted snapshot and retained ledger/evidence, without hidden rehydration or broader scope.
- The fixture follow-up also showed Home P3 and compliance Local finding selections missing from some captured requests. Those are unresolved visible-state gaps, separate from this drawer accessibility remediation.
- A future browser/API/ledger verification may still be required to prove exact replay; it must not be reported as passed from source inspection or drawer unit tests.
- Preserve bounded snapshot, scope, freshness, and evidence behavior. Do not broaden this UI contract or add snapshot fields merely to solve the accessibility gap.

### Screen-Reader Status

- The dialog name is announced as `Operations Copilot`; optional `contextLabel` may identify the visible context without changing the dialog name contract.
- Loading, fallback, partial, and error status are exposed through the existing `role="status"`/`aria-live="polite"` region.
- Loading starts as `Gathering the visible page evidence and checking governed sources…`.
- Partial evidence, deterministic fallback, and request failure use distinct polite announcements.
- Thread reset/conflict messages remain `role="alert"`; these are distinct from normal progress status.
- Source, synthesis, coverage, uncertainty, findings, and citations remain readable in DOM order.
- Human testing with a screen reader is required and remains pending; automated accessibility tests are not a substitute.

---

## Automated Acceptance Criteria

The implementation gap closure must satisfy all of the following:

1. `screen.getByRole("dialog", { name: "Operations Copilot" })` exists after activation and `document.activeElement` is inside it or is the dialog itself.
2. The launcher retains an identifiable accessible name and `title`; narrow mode hides only the visual label, not the accessible name.
3. Firing `Escape` while open removes the dialog, and `document.activeElement` equals the invoker element after `waitFor`.
4. Activating the Close control and backdrop closes the dialog and performs the same exact-focus restoration.
5. Opening/closing via close control, backdrop, and Escape does not change route or call `investigateCanonical`.
6. No close path leaves focus on `document.body` when a valid originating launcher remains connected.
7. At 390px viewport width, the drawer has viewport width and no horizontal overflow; close and send/retry controls remain keyboard reachable.
8. At 1440px viewport width, the drawer remains at or between 420px and 1100px and the page remains visible.
9. Widen/narrow controls exist only at wide widths and change width to 760px and 420px respectively; at 640px and below they are absent.
10. The live-status region exists with `role="status"` and `aria-live="polite"`; loading text changes to exactly one of partial, fallback, or error copy after the corresponding response state.
11. Error state exposes `Retry` and retry submits the same `lastSnapshot` and `lastQuestion`; abort/cancel does not create a late completion or focus jump.
12. Existing Vitest coverage continues to pass for the drawer, launcher, and staged fallback behavior.
13. Existing Playwright fixture/browser evidence must be rerun for 1440px and 390px widths with:
   - launcher activation
   - focus entry
   - Close/Escape/backdrop dismissal
   - exact invoker focus restoration
   - live loading/fallback/partial/error status
   - successful and aborted Retry

Human verification pending:
- Confirmation of actual announcement behavior in a supported screen reader
- Confirmation of keyboard/screen-reader operability for live status, partial/fallback/error, retry, and evidence details
- Confirmation that no narrow-width content is clipped or requires unintended two-dimensional scrolling

These are backstop/human items and must not be reported as passed from source inspection or automated DOM assertions alone.

---

## UI Considerations

Deterministic probe result:
- `ui-consideration-probe.cjs` applicability: 36 items; 24 resolved; 12 unresolved; 0 unclassified.
- Verification: 15 explicit; 9 backstop.
- Corrected kind classification: `copilot-launcher` → `interactive-control`; `drawer-dialog` → `interactive-control, static-content`; `drawer-composer` → `form, interactive-control`; `drawer-live-status` → `static-content, interactive-control`; `drawer-evidence-results` → `list-collection, static-content`; `drawer-responsive-shell` → `nav, static-content, interactive-control`; `visible-state-replay` → `list-collection, form`.

| Category | Element(s) | Status | Resolution / Reason |
|----------|------------|--------|---------------------|
| empty | drawer composer, evidence results | ✅ covered (explicit) | Unfilled composer disables Send until a non-whitespace question exists; no matching evidence uses the existing no-context copy. |
| loading | dialog, composer, live status, evidence results | ✅ covered (explicit) | Existing live loading copy and disabled composer/Send/Cancel behavior remain explicit. |
| error | dialog, composer, live status, evidence results | ✅ covered (explicit) | Existing error copy, Retry, and preserved snapshot/question behavior remain explicit. |
| populated | evidence results | ✅ covered (explicit) | Populated findings, citations, uncertainty, and evidence remain readable in DOM order. |
| partial | evidence results | ✅ covered (explicit) | Partial evidence uses the existing partial status and source warnings. |
| overflow | dialog, live status, evidence results | ✅ covered (explicit) | Drawer body scrolls vertically, wraps status copy, and contains content horizontally at 390px and 1440px. |
| zero-one-many | evidence results | 🧪 backstop | Held-out state coverage must verify zero, one, and many findings/records without layout or copy regression. |
| partial | drawer composer | 🧪 backstop | A partial or incomplete question/snapshot state has no stronger acceptance criterion in this phase; held-out verification is required. |
| long-text | dialog, live status, evidence results, responsive shell | ⚠ unresolved | Narrow-width and long-text reflow/screen-reader behavior remains a human verification gate; no human pass is claimed. |
| replay shape states | `visible-state-replay` | ⚠ unresolved | Exact Home/Network/CVE/compliance/situations/remediation browser request, API response, and retained ledger/evidence replay remains implementation and human/fixture verification work. |
| focus-restoration | launcher, dialog, close control, backdrop, Escape | ⚠ unresolved | Focus entry exists, but exact invoker restoration after Escape/Close/backdrop is unresolved implementation and browser verification work. |
| keyboard-entry | dialog and composer/action controls | ✅ covered (explicit) | The dialog receives initial focus; normal non-modal keyboard navigation remains available. |
| retry-focus | abort/cancel and Retry | 🧪 backstop | Browser retest must confirm no late completion/focus jump and successful same-snapshot retry. |
| screen-reader | dialog name and live/evidence semantics | 🧪 backstop | Human screen-reader verification remains pending; automated DOM/status assertions are not a substitute. |

---

## Registry Safety

| Registry | Blocks Used | Safety Gate |
|----------|-------------|-------------|
| shadcn official | none | not applicable; no `components.json` |
| Third-party registries | none | none declared |

No registry initialization or external block inspection was performed or authorized.

---

## Checker Sign-Off

- [ ] Dimension 1 Copywriting: PASS
- [ ] Dimension 2 Visuals: PASS
- [ ] Dimension 3 Color: PASS
- [ ] Dimension 4 Typography: PASS
- [ ] Dimension 5 Spacing: PASS
- [ ] Dimension 6 Registry Safety: PASS
- [ ] Dimension 7 Inventory Provenance: PASS

**Approval:** pending
