# Application-wide live UI consistency review

**Date:** 2026-10-21  
**Target:** https://aiops-dev-web.lemonsmoke-9a8cb5be.australiaeast.azurecontainerapps.io/  
**Method:** Authenticated Playwright browsing, screenshots, DOM geometry, computed styles, and deployed CSSOM inspection.  
**Viewports:** 1440 x 900 desktop; 375 x 812 narrow screen.

## Postdeployment Copilot color correction

After signing in, the user reported that Copilot still used a different button color. Independent authenticated Chrome 155 computed-style checks confirmed blue-purple gradients on the deployed header launcher, insight follow-up and standalone composer, unlike ordinary solid-blue primary actions. The previous AI-specific color decision is superseded: equivalent Copilot and non-AI primary actions now share the same solid-blue normal/hover rules locally. The launcher icon no longer adds a nested gradient tile. Secondary, destructive, disabled and focus semantics are preserved.

This correction is not yet deployed. Local regression coverage compares primary and Copilot normal, hover, focus, native-disabled and ARIA-disabled appearances; existing page-level gradient expectations are updated to solid blue. Lint, 745 unit tests across 71 files, 54 selected Chromium checks and the production build pass. Standalone strict TypeScript reports 16 existing errors in untouched historical test files, so a blanket strict-type pass is not claimed. An isolated runtime CSS patch applies to exact current-main source and has been sent to Unified Deployment rather than staging the shared dirty checkout.

Independent live observations used real authenticated data, not mocked APIs, but were Chrome rather than Edge. Existing Edge script automation was disabled and was not changed. Temporary same-origin live frames rendered 24 distinct app destinations plus the legacy redirect at 1440/820/768/375/320 without observed root overflow; loading/empty/degraded states limit the result and are not counted as fully qualified data states. Top-level Inventory at an actual emulated 375px also had no observed content/ancestor overflow across its three tabs, nested machine table and drawer. Installed Software explicitly reports unavailable Log Analytics. Twin export expands to a bounded 480px region, but structured content remains mounted after closing. Real service/situation/CVE/KB detail records were not discovered during this bounded check. Temporary frames were removed; no operational submissions or cloud changes were performed.

## Outcome

**Overall (pre-change live baseline): 12/24.** The application has a recognizable shared shell, but its controls, section composition, text hierarchy, and responsive layouts are not consistently implemented. This is not just a color-polish problem: some controls fall back to browser-default rendering, some narrow-screen content is clipped, and detailed evidence overwhelms the intended operational hierarchy.

The initial report-only, app-wide audit was explicitly authorized separately from the active Phase 03.1 scope. The user subsequently authorized the local implementation batches recorded below, finally requesting autonomous completion without further approval prompts. This work does not advance any phase, grant operational approval, or close the exact-workload, qualified-scale, canary/rollback, or human-approval gates in STATE.md. The existing Phase 03.1 UI review is unchanged.

The user initially requested Edge, then explicitly selected the already authenticated Playwright browser after being told that it was Chrome/Chromium rather than Edge. This report does **not** claim Edge verification. The initially discovered greenpond host was superseded by the user-supplied lemonsmoke host above.

## Six-pillar assessment

Scores are qualitative consistency assessments, not accessibility conformance certification.

| Pillar | Score | Assessment |
| --- | ---: | --- |
| Copywriting | 2/4 | Useful uncertainty qualifications, but repetitive technical caveats, source identifiers, and long explanations obscure decisions. |
| Visuals | 2/4 | Shared shell and cards are recognizable; action hierarchy, section composition, and disclosure density diverge. |
| Color | 2/4 | Brand colors recur, but equivalent AI actions have incompatible treatments and small muted text has insufficient contrast on white. |
| Typography | 2/4 | Most page titles share a scale; chart titles, section titles, detail titles, and controls use competing sizes and weights. |
| Spacing | 2/4 | Main page gutters are largely consistent; header compression, touching controls, and mobile clipping break the rhythm. |
| Experience design | 2/4 | Independent unavailable states are visible, but long pages, misplaced task sections, and inconsistent control affordances hinder use. |

## Priority findings

| ID | Priority | Finding | Live evidence |
| --- | --- | --- | --- |
| UI-01 | High | Button styling is fragmented, including unstyled Copilot actions | Inventory/Connections: 24px native gray buttons; Network: 38px rounded actions; Copilot page: solid-blue submit; page-header Copilot: blue-purple gradient |
| UI-02 | High | Raw Twin export is expanded without a practical height bound | `/twin`: document height 239,589px; nested `.structured-data` height 236,440px |
| UI-03 | High | Narrow-screen content is clipped, not merely scrollable | Assets header extends to x=467; FinOps filter controls extend to x=485 at a 375px viewport; body hides horizontal overflow |
| UI-04 | Medium | Desktop header actions shrink into vertical text stacks | Inventory: "Save view in URL" is approximately 56 x 79px; "Explore assets" approximately 74 x 47px |
| UI-05 | Medium | Section order and information density obscure primary tasks | Home priority queue begins around y=2,277; Compliance administration around y=19,358; Exposure repeats related aggregates across a 5,976px page |
| UI-06 | Medium | Small muted text fails normal-text contrast on white | `rgb(119,130,144)` / `#778290` against white is 3.90:1, below 4.5:1 |
| UI-07 | Medium | Section headings and controls use competing typography | Chart headings 12px/700; normal card headings 18px/650; other headings 15px/650; controls 11-14px and weights 400-700 |
| UI-08 | Medium | Mobile interaction sizes are inconsistent | Copilot triggers 38 x 38px; insight controls 24px high; general buttons 34px high; other scoped controls receive 44px rules |
| UI-09 | Medium | Repeated technical and defensive copy dominates layout | Multiple pages repeat provenance, scope, retention, generation, and non-guarantee explanations before task content |
| UI-10 | Medium | Recovery/state composition competes with task composition | Patch priorities shows a large batch form despite no selectable findings, between unavailable aggregates and unavailable findings |

## Detailed findings

### UI-01: Define and apply one control hierarchy, including all Copilot entry points

**Observed, not inferred from local source.** Comparing equivalent live actions:

| Surface / control | Background | Border / radius | Text | Height |
| --- | --- | --- | --- | ---: |
| Header "Ask Copilot..." | Gradient `#0f6cbd` to `#6d5bd0`, shadow | No border / 4px | 14px / 600, white | 40px |
| `/copilot` "Ask Copilot" | Solid `#0f6cbd` | 1px brand / 4px | 13px / 600, white | 54px in composer |
| Inventory/Connections "Ask a follow-up" | Native `rgb(239,239,239)` | 2px outset / 0px | 14px / 400, black | 24px |
| Network "Ask a follow-up" | Solid `#0f6cbd` | 1px gray / 8px | 14px / 400, white | 38px |
| Network "Refresh insights" | Gray | 1px gray / 8px | 14px / 400, black | 38px |
| General `.button` | White | 1px gray / 4px | 13px / 600 | Minimum 34px |

The insight buttons on Inventory and Connections have class `button-secondary` without the `button` base class. Their computed border is the browser's outset border, padding is zero, and they touch each other. The deployed `.button` rule supplies padding, dimensions, border, radius, typography, and alignment; those base styles are not applied to these elements. This is an actual consistency defect, not an intentional primary/secondary distinction.

The header Copilot gradient can legitimately distinguish an AI entry point, while a refresh remains neutral. However, equivalent AI follow-up/submit actions should follow a documented semantic treatment rather than changing with their containing page. Do not simply make every button the same color: retain primary, secondary, quiet, destructive, and disabled roles.

**Recommendation:** Reuse a base button primitive for every action and explicit variants for role, size, and optional AI identity. Normalize borders, radii, typography, padding, disabled and focus states. Apply the same AI identity rule to the drawer trigger, standalone composer, and insight follow-up. Network must not need a separate local button vocabulary.

**Evidence:** `inventory-desktop.png`, `connections-desktop.png`, `network-desktop.png`, `copilot-desktop.png`; selectors `.button`, `.button-secondary`, `.button-primary`, `.copilot-drawer-trigger`.

### UI-02: Bound or progressively disclose the Twin export

The loaded desktop Twin page is **239,589px tall**. "Raw twin export" begins around y=3,369. Its nested definition-list renderer expands the full structure: `.structured-data` measures 236,440px high, with `max-height: none` and visible overflow; nested `.structured-list` sections each exceed 115,000px.

This is not a complaint about necessary operational evidence. An expanded serialization renderer has become almost the entire document and destroys meaningful scroll position, navigation, and end-of-page discovery. The initial full-page screenshot is 17.7MB and cannot be displayed by the image viewer, so subsequent inspection used a viewport screenshot and live geometry instead.

**Recommendation:** Default raw export to collapsed; provide explicit expansion/download/copy. Use bounded or paginated tree inspection for large collections. Keep the operational overview, selected entity, and safe next action separate from exhaustive serialization.

**Evidence:** `twin-top.png`, `twin-raw-export.png`; `.structured-data`, `.structured-data-nested`, `.structured-row`, `.structured-list`.

### UI-03: Fix true narrow-screen clipping without breaking intentional scrolling

At 375px:

- `/inventory/assets`: `.page-shell.inventory-page` is a grid whose header is 449px wide, starting at x=18 and ending at x=467. Header copy and filter controls exceed the available width. The ancestor body has `overflow-x: hidden`; the excess is clipped rather than exposed through an intended horizontal scrolling region.
- `/finops`: `.table-column-filter-controls`, its Reason label, and its select extend to x=485. The Reason label has `min-width: 170px`. No intervening horizontal scroller contains this overflow, so filtering content is cut off.

In contrast, Exposure navigation, Network tabs, Connections tabs, and the FinOps attribution segmented control **do** have `overflow-x: auto`. Their off-screen children are not, by themselves, evidence of clipping. Similarly, wide data tables inside deliberate horizontal scroll regions should not be indiscriminately forced to wrap.

**Recommendation:** Allow grid/flex children to shrink (`min-width: 0` where appropriate), constrain form controls to their container, and stack/wrap filter groups at narrow widths. Retain deliberate table/tab scrolling and add clear scrolling affordances.

**Evidence:** `inventory-assets-mobile.png`, `finops-mobile.png`; live ancestor overflow and geometry inspection.

### UI-04: Stop header actions from competing with the page title

At 1440px, Inventory's header places two links beside a wide, non-wrapping Copilot control. "Explore assets" compresses to about 74px wide and wraps, while "Save view in URL" compresses to about 56px wide and 79px high. Other pages present 34px, 40px, or wrapped 47px header actions in the same region. Changes' "Assess a proposed change" is also squeezed into a tall wrapped link.

The Twin header has a deployed scoped rule `.twin-header-actions .button { white-space: nowrap; }`, while other pages lack equivalent resilience. This is evidence of local exceptions rather than a common responsive action layout.

**Recommendation:** Give action groups an explicit wrapping/stacking strategy, prevent individual short labels from collapsing into word columns, and let the copy/action columns reflow before compression. Preserve action order and one clear primary action.

**Evidence:** `inventory-desktop.png`, `changes-desktop.png`; `.page-header-actions`, `.page-header-actions-group`, `.twin-header-actions`.

### UI-05: Establish a shared section hierarchy, not identical page content

Most routes share a shell and title treatment, but the ordering of evidence, AI narration, summaries, task controls, history, and detailed data is inconsistent:

| Page | Observed composition problem |
| --- | --- |
| Home | AI narration and a large posture hero lead; lengthy score/evidence explanations and retained-history controls precede the priority queue, which starts around y=2,277. |
| Exposure | Decision list is useful, but history/recovery sections precede several repetitive aggregate sections. Findings dashboard, severity, target, source, SLA, and evidence classifications are spread over a roughly 5,976px page. |
| Compliance | A long violation listing pushes governed deviations and drift to around y=18,974, and administration/exception sections to y=19,358 of a 20,327px page. |
| Investigate | Risk summary is followed by many equal-weight panels, a large graph, evidence rows, and a conclusion area well below the opening view. |
| Connections | Readiness stages are large stacked text blocks with full-width status pills; connection management is pushed below them. The readiness-scope selector looks substantially less designed than the nearby filter bar. |
| Copilot | Retained-history sections precede the conversation surface; history is already collapsible, which is a better pattern than expanded operational audit data elsewhere. |
| Remediation | Rollout and notification panels precede the main stepper. With no fixes, two large empty panels repeat the same absence. |

**Recommendation:** Use a common reading sequence where relevant: page purpose and primary action; compact scope/freshness; decision summary; main task/list; supporting details; progressively disclosed history/technical evidence. Do not move required safety warnings out of the decision path. Different tasks still need different layouts: a composer, investigation workspace, and queue should not be forced into an identical card grid.

**Evidence:** `home-top.png`, `exposure-desktop.png`, `compliance-top.png`, `investigate-desktop.png`, `connections-desktop.png`, `copilot-desktop.png`, `remediation-desktop.png`. Coordinates are observations from one loaded scope, not fixed layout guarantees.

### UI-06: Make small supporting text readable

Live small supporting paragraphs use `rgb(119,130,144)` at 12-14px. The calculated contrast against white is **3.90:1**, below the 4.5:1 normal-text threshold. Examples include Inventory's filter explanation and independent-narrative note, Twin's heuristic/exploration explanations, and Home's coverage limitations.

**Recommendation:** Use a darker accessible muted-text token and verify on each real surface, including tinted cards. Do not solve dense pages by making operational caveats smaller or fainter. This finding is for the measured white-background pair; the audit does not claim every tinted or image background was contrast-tested.

### UI-07: Normalize typographic roles and section presentation

Positive: most top-level pages use 40px/650 titles on desktop and 30px titles at 375px. The CVE detail uses a deliberate compact 34px/26px title, which is not inherently a defect.

The more important inconsistency is between comparable section roles: chart headings are 12px/700 uppercase, ordinary card headings are 18px/650, some subsection headings are 15px/650, and controls use 11px/600, 13px/700, 13.5px/650, 14px/400, or 14px/600. Metric explanations, technical labels, and actual task headings often compete for attention.

**Recommendation:** Define semantic title, section, subsection, body, metadata, label, and numeric roles. Apply consistent casing, spacing, and weight per role, while retaining legitimate detail-page and chart differences. Do not enforce a phase-local four-size contract as an unapproved app-wide redesign.

### UI-08: Standardize responsive control dimensions

On narrow screens, many header Copilot triggers reduce to 38 x 38px circles; general `.button` controls remain 34px high, and native insight actions are 24px high. Other components explicitly receive 44px minimum-height rules at various breakpoints. This produces inconsistent touch behavior even within the same page.

**Recommendation:** Establish coherent desktop and mobile control sizes, with at least the intended 44px touch target for primary controls. Small controls are not automatically all WCAG failures: target spacing and exceptions require their own assessment. This is a measured consistency/usability finding, not a blanket accessibility certification.

### UI-09: Keep the safety meaning, reduce repetitive technical prose

Examples of visible layout/copy burden:

- Home repeats heuristic interpretation, non-SLA limits, overlapping-source limits, source coverage, retention/privacy limits, and comparison prerequisites across multiple large sections.
- Exposure repeats generation/source/freshness and completeness language across many aggregate panels representing the same loaded generation.
- Patch priorities describes exact generation reauthorization, non-execution semantics, owner declarations, record counts, byte limits, and non-eviction behavior before the main findings state.
- Connections shows query-contract and publication-generation identifiers in the main readiness narrative.
- Generic Copilot insight blocks can expose identifiers such as `compatibility_rollout`, `patch_priorities`, and `business_service_context`, and repeat the same unavailable-data explanation.
- CVE detail renders "matrix.." in the remediation guidance, a small but concrete copy-quality defect.

**Recommendation:** Lead with one short operational sentence and a next action. Put technical identifiers, retention mechanics, and detailed provenance in consistently labeled disclosure areas. Keep uncertainty, lack of applicability verification, and approval boundaries visible wherever they affect the decision. This is information architecture and copy editing, not permission to remove safety semantics.

**needs_human_review: true** for final terminology, acceptable disclosure placement, and the chosen balance between executive and operator detail.

### UI-10: Compose loading, unavailable, and empty states at task level

Patch priorities has no selectable findings in the observed scope, but still renders a substantial review-batch form between unavailable aggregate and unavailable findings panels. A first capture showed large loading content; after a longer revisit the independent unavailable states were explicit. Loading screenshots must therefore not be mistaken for permanent failures.

Remediation similarly renders a large "No fixes generated" panel alongside another "Select a fix" empty panel. Both are understandable in isolation, but the composed page spends excessive space repeating absence.

**Recommendation:** Preserve independent source failures and scoped retries, but simplify the overall task state: short explanation, useful recovery/next action, and inactive dependent functionality presented compactly. Keep retained data accessible when it is genuinely useful; do not hide existing history simply because the current source is unavailable.

## Recommended consistency contract

This is a proposed remediation baseline, **not an implemented or approved design change**.

| Surface | Consistency rule |
| --- | --- |
| Buttons | One base primitive; semantic variants; uniform typography, borders, radii, focus, disabled treatment; deliberate optional AI identity |
| Page headers | Shared copy/action layout; resilient wrapping; same scope/freshness placement where relevant |
| Sections | Title, short explanation, optional action, body; distinguish primary workflow from supporting evidence |
| Typography | Semantic roles rather than per-page sizes/weights; accessible muted text |
| Spacing | Shared page/section/card/control spacing tokens; avoid local breakpoint patches as the default |
| Dense data | Bounded lists or pagination; deliberate horizontal table scrolling; technical trees collapsed or bounded |
| Text | Decision-first summary; visible material warnings; detailed provenance/retention in standard disclosures |
| States | Consistent loading, empty, partial, unavailable, and retry presentation, composed at page/task level |

## Coverage inventory

Every listed rendered surface was visited in the live browser at desktop and narrow widths and had screenshots/DOM measurements captured. Visual inspection focused particularly on cross-page controls and representative compositions; this is not a claim that every data row, hidden tab, interaction, or scroll position was inspected.

| Live route / surface | Coverage |
| --- | --- |
| `/` | Desktop + narrow; posture, section order, controls, text |
| `/investigate` | Desktop + narrow; workspace composition and headings |
| `/agents` | Desktop + narrow; objective/scope and initial investigation state |
| `/situations` | Desktop + narrow; empty queue, filters, saved-view entry |
| `/services` | Desktop + narrow; unmapped service row, coverage, history sections |
| `/network` | Desktop + narrow; default path-analysis tab, insights, tabs |
| `/twin` | Desktop + narrow; sections and export; additional bounded viewport inspection |
| `/compliance` | Desktop + narrow; charts, framework coverage, long findings composition |
| `/exposure` | Desktop + narrow; summaries, history/recovery, repeated aggregates |
| `/inventory` | Desktop + narrow; initial OS tab, header, charts, filters |
| `/changes` | Desktop + narrow; independent-change list and legacy section |
| `/remediation` | Desktop + narrow; empty-fix workflow and secondary panels |
| `/finops` | Desktop + narrow; attribution, opportunities, waste and filters |
| `/identity` | Desktop + narrow; principals/grants and supporting sections |
| `/resource-health` | Desktop + narrow; initial loading/header presentation; not all hydrated per-resource cards verified |
| `/copilot` | Desktop + narrow; initial conversation/composer and history disclosures |
| `/governance` | Desktop + narrow; initial access-review presentation |
| `/connections` | Desktop + narrow; subscription tab, readiness and registry |
| `/changes/predeploy` | Desktop + narrow; initial assessment form |
| `/connections/fabric` | Desktop + narrow; initial subscription/Fabric view |
| `/exposure/defender-posture` | Desktop + narrow; image-exposure presentation |
| `/exposure/patch-priorities` | Desktop + narrow; initial, later unavailable, and empty-selection composition |
| `/search` | Desktop + narrow; initial search surface |
| `/inventory/assets` | Desktop + narrow; extra route discovered through live navigation |
| `/exposure/cves/CVE-2026-75604` | Desktop + narrow; real identifier observed on Home; mixed available/unavailable detail sections |
| `/vulnerabilities` | Visited; redirects to `/exposure/patch-priorities`, not a distinct rendered page |
| `/services/[name]` | Not verified: loaded service row is unmapped and links to Connections rather than a real service detail |
| `/situations/[id]` | Not verified: no live situation records available in the selected scope |
| `/exposure/kbs/[id]` | Not verified: no canonical KB priorities available; CVE KB mapping unavailable |

The three unavailable detail routes remain explicit coverage gaps. No fake identifiers or synthetic records were introduced to claim complete coverage. Hidden tab states, dialogs, drawers, keyboard-only workflows, alternative scopes, hover/pressed states, dark mode, other browsers, and backend correctness were not exhaustively audited. No create/save/generate/approve/run/delete/sync actions were deliberately invoked for this audit.

## Evidence and implementation boundaries

Persistent screenshots are in the session artifact directory:

`/Users/jasonmba/.copilot/session-state/d18468ed-799f-464f-b698-e9da0d09900f/files/live-ui-audit/`

Files use `<route>-desktop.png`, `<route>-mobile.png`, and selected `<route>-top.png` names; `/` uses `home`, nested paths use hyphens, and CVE detail uses `cve-detail-1440.png` / `cve-detail-375.png`.

Findings are anchored to deployed routes, selectors, computed values, and screenshots rather than invented source line numbers. The working tree is heavily modified and the deployed build may differ from local source. Source-to-build mapping and exact code-line attribution are therefore deliberately deferred to any authorized remediation task.

Only this report was added to the repository by the audit. No application CSS, components, tests, existing phase review, deployment, or Git history was changed.

## Approved follow-up: local implementation batches

After the audit, the user approved beginning with shared CSS, buttons and headers, and selected a consistent blue-purple identity for Copilot actions.

Implemented locally:

- Shared `.button-ai` and explicit `.button-secondary` variants; Copilot launch, follow-up, composer, drawer submit and retry use the same AI identity.
- Insight refresh/follow-up controls now receive base button styling and an explicit gap, rather than browser-native rendering.
- Shared standard control heights of 40px desktop / 44px at narrow widths, including the mobile Copilot launcher.
- Shared focus/disabled styling, accessible darker muted text, and resilient header action wrapping.

The user then approved the responsive-clipping/Twin batch. Shared table filters now shrink and wrap with bounded selects, addressing the FinOps filter overflow. Twin export data is collapsed and unmounted initially, and its expanded, keyboard-focusable region is limited to 480px while preserving all data and the existing copy action.

The next approved section/copy batch covers Home, Compliance and Remediation:

- Home's priority queue now precedes supporting metrics and analysis. Evidence warnings remain before the queue; Copilot insights follow the supporting sections.
- Compliance uses the existing pagination controls for loaded violations, governed deviations and drift records. Counts and calculations still use all loaded records. A section navigation links directly to findings, drift, policy administration and exceptions. Risk acceptance identifies the selected violation and follows the visible page selection.
- Remediation's no-plan state uses one full-width selection panel instead of repeating an empty detail panel. Approval, execution and verification controls and independent errors retain their existing behavior.
- Shared section/card headers wrap, use consistent 18px/600 section titles and 14px supporting copy, and allow their copy columns to shrink.
- Rendered-page checks exposed duplicate Copilot insights from the drawer's header portal plus the explicit page panel. Home and Compliance now explicitly own their insight placement; other routes retain their existing behavior pending their own route-group cleanup.

Local verification: lint, all 715 unit tests and the production build pass. Nineteen Playwright checks pass: twelve controlled-CSS regressions and seven actual Next.js page checks with mocked API responses. Compliance navigation, pagination, header text, all rendered workspace children and document width are checked at 1440/820/768/375/320px. Actual Home/Remediation reading order and empty-state composition are checked in Chromium. These are not production-data or Edge checks.

The subsequent approved Exposure batch covers Overview, Defender posture, Patch priorities, CVE detail and KB detail:

- All five routes now have one page-owned Copilot insight panel after operational content rather than duplicate header/page panels.
- Section links share wrapping, touch-target and focus styles. Overview and detail destinations are named/stable; Patch priorities retains a destination even when its source is unavailable.
- The overview presents its advisory patch action before supporting asset counts. Action labels use consistent sentence case.
- Healthy source freshness and Defender generation/evidence identifiers use technical disclosures. Partial/stale disclosures start expanded; coverage, exclusion reasons, material warnings and retries remain outside them.
- CVE/KB handoffs explicitly state that nothing executes from Exposure. Attack-path empty copy now directly distinguishes no observed path from not exploitable.

Exposure-batch verification: lint, all 719 unit tests across 63 files, and the production build pass. All 47 selected Playwright checks pass: prior CSS/page regressions, the five Exposure routes at 1440/820/768/375/320px, and safe evidence/remediation/return keyboard and focus continuity at 375/768/1440px. The existing continuity fixture was aligned with the current search label, resolved-findings checkbox and remediation endpoint. Source-state tests verify healthy disclosure, expanded degraded detail, visible exclusions and scoped retry behavior.

The next approved operational batch covers Connections, standalone Fabric, Services, Situations, and their service/situation detail routes:

- All six routes own one Copilot insight panel after task content, preserving the shared header launcher and drawer.
- Connections has a named connection-registry section. Its Fabric subscription picker now has an accessible label and bounded dimensions matching the standalone picker. Ontology keeps its approved header selector, discovery controls and server eligibility.
- Both Fabric surfaces have wrapping section navigation to layer health, publication lifecycle, governance, ingestion and readiness. Destinations remain present during independent failures; capacity/deployment blockers remain visible.
- The service catalog precedes its supporting risk map. List and detail pages use consistent section headers, concise purpose text and named navigation targets.
- Situation detail retains visible contradictions, unknowns, unresolved links, source trust and append-only audit meaning. Its evidence and audit records now separate assertions, metadata and actions; timeline source names no longer occupy a marker-sized column. Evidence inspection still supports Escape and focus return.
- Screenshot review exposed a fixed three-column Fabric dataset grid that compressed names into letter stacks on narrow screens. Dataset cards now reflow to usable widths and wrap their status/header content.

Latest local verification: lint, all 719 unit tests across 63 files, the production build and all 79 selected Playwright checks pass. The 32 new browser cases cover these six routes at 1440/820/768/375/320px plus independent Fabric and audit failures, including bounded onboarding/scope controls, unavailable ontology eligibility, keyboard section jumps, readable card/timeline widths, and evidence drawer focus return. Updated 375px screenshots were visually reviewed after the readability corrections. Fixtures use populated service/situation records, not live records. The deployed Connections readiness-stage composition is absent from the current source; this batch refines the existing Fabric sections, not that differing deployment.

The next approved workspace batch covers Network, Investigate and Twin:

- Network's existing selected-topology-aware insight follows the active task workspace. Its five views retain their graph, path, policy, pagination and independent retry behavior; each tab now identifies its named active panel. Intended-design and stale-source warnings remain above the task.
- Investigate has named sections and wrapping navigation, consistent section explanations, human-readable entry labels with unchanged internal values, and the shared AI identity for Generate conclusion. Refresh remains neutral. Executive/Engineer uses the prevailing selected-mode treatment and exposes its pressed state.
- Saved investigations remain in browser storage and can be reopened through a keyboard-operable disclosure. The former Audit trail is now explicitly Local activity: browser-session actions, not service-recorded audit history. Shared canonical generation, root-session continuity, uncertainty, degradation and citations are unchanged.
- Twin has one page-owned insight after the workspace and export, stable section navigation, scenario analysis before temporal history, and concise read-only purpose text. Supporting questions are disclosed on demand. Raw export now uses the available page width and retains its existing lazy mount, complete data and 480px scroll bound.
- Investigate and Twin scope controls share the approved 40px/44px minimum heights; summaries reflow without compressing text into narrow metric columns. Existing grid gaps are not doubled by section-navigation margins.

Workspace-batch verification: lint, all 719 unit tests across 63 files, the production build and all 97 selected Playwright checks passed at that point. The 18 new actual-page cases cover three routes at 1440/820/768/375/320px plus independent source failures. They check five-tab task/insight order, section destinations, AI gradient, selected modes, canonical root-session generation and qualifications, save/reopen, native-disclosure keyboard access, Twin scenario payload continuity, export scrolling/lazy unmount and drawer dismissal. Desktop/mobile screenshots and clipped impact/scenario sections were reviewed for readability. Initial focus-offset failures were attributed to layout settling; subsequent repeated regressions identified actual ancestor overflow, corrected in the change batch below. Browser fixtures remain mocked Chromium, not live Edge.

The next approved change batch covers Changes and Predeploy:

- Changes presents a named, paginated Observed changes stream before its single page-owned insight. Loaded counts and Copilot context still cover all loaded events. Existing source links, exact timestamps, missing-evidence qualifications and legacy timeline association destinations remain intact; proximity is not presented as cause.
- Predeploy has named form, recommendation, confidence/unknowns, evidence, effects, blast-radius and history destinations. Recommendation conditions, required approvals, incomplete traversal and scope exclusions remain visible before supporting tables. Assessment remains advisory, not authorization to deploy.
- Source and JSON controls use the shared form styles and standard heights. The source selector stays readable at narrow widths; invalid input and submission payload behavior are preserved. Catalog failure now has its own visible explanation and retry, rather than silently relying on known-source options.
- Recent assessment rows are secondary content in a keyboard-operable disclosure. Independent history errors, loading and empty states remain visible outside it. Existing filters, pagination, graph and evidence remain available.
- Responsive corrections give timeline content its own usable column, allow the Predeploy grid to shrink around intentional table scrollers, and wrap paginator groups without splitting Previous/Next labels. A seven-page 320px case covers the denser navigation state.
- Repeated Investigate checks exposed a real development-banner issue: Fluent's default single-line warning created a 1276px-wide ancestor at a 375px viewport. The hidden-overflow body could still scroll horizontally on focus, shifting the workspace by 38px while `window.scrollX` stayed zero. The banner now uses Fluent's supported multiline layout, without changing authentication or adding overflow hiding. Ancestor-width and scroll-offset assertions prevent this from being mistaken for a transient-only geometry problem again.

Change-batch verification: lint, all 723 unit tests across 65 files, the production build and all 111 selected Playwright checks pass. Four new component cases and fourteen browser cases cover the two routes at 1440/820/768/375/320px, source/history failures, empty observations, validation and payload continuity, history/evidence filters and pagination, section destinations and advisory qualifications. Investigate at 375px also passed five repeated runs after the banner correction. Updated mobile stream, form and recommendation screenshots were reviewed and retained in session artifacts. A subsequent full-page 375px capture no longer reproduces the earlier blank-right-width artifact; this is local evidence, not a live-site or Edge result. The successful build still emits the previously observed MSAL server-render `window is not defined` messages.

The next approved accountability batch covers FinOps, Identity, Resource Health and Governance:

- All four routes keep a single page-owned Copilot insight after task content, with the drawer's automatic header insight suppressed. FinOps and Identity have named overview/list destinations and wrapping section navigation. Health has stable resource-utilization navigation even when inventory is unavailable or empty, plus a CPU comparison destination when samples exist.
- FinOps retains currency, billed-spend period/sync guidance, unavailable metrics and the distinction between unquantified savings and zero. Attribution modes expose their pressed state. Independent attribution failure now has an explicit error and retry, rather than reading as an empty successful grouping; other cost sections remain usable.
- Identity retains scoped search links, privilege/staleness, credential expiry and unresolved-assignment qualifications. Independent owner, stale-access and non-human source failures/loading states no longer masquerade as empty successful results. Each failed source can be retried without reloading unrelated records.
- Health shows how many inventory resources have actually returned metrics; missing metrics are explicitly unassessed, not healthy. Individually hydrated cards precede the supporting CPU chart. Long resource names wrap; the grid remains usable at 320px. The chart preserves readable labels through intentional keyboard-operable scrolling rather than scaling all text down. Coverage warnings and individual retry panels are compact and visible, not large empty-state placeholders. The existing six-request scheduler, obsolete-scope cancellation, refresh and individual retries are unchanged.
- Governance has a named selected workspace and keyboard-operable pressed-state controls. Pack generation and explicit policy saves use ordinary solid-blue primary actions, not the AI gradient; downloads remain neutral. Qualitative pack-card values use the shared text size. Numeric policy fields have standard heights and visible borders using current shared tokens, overriding the legacy editor's undefined color/border variables.
- Pack provenance and partial-coverage warnings remain visible outside the collapsed raw JSON disclosure. The preview is keyboard scrollable and bounded to 480px; generated content and downloadable JSON remain complete. Existing policy-save payloads and explicit operator action boundaries are preserved.
- Visual review caught in-bounds but unreadable mobile table columns and apparently borderless numeric inputs. Scoped table/cell minimum widths now preserve words inside named, keyboard-scrollable table containers. Browser checks assert usable column widths, actual horizontal scroll and return, and visible input borders, rather than accepting page bounds alone.

Accountability-batch verification: lint, all 731 unit tests across 68 files, the production build and all 137 selected Playwright checks pass. Eight new component cases extend the existing health scheduler coverage; twenty-six new browser cases cover four routes at 1440/820/768/375/320px plus six independent failure/empty-state cases. They check currency/unknown values, source-qualified access, attribution/filter/pagination continuity, partial metric coverage and exact-resource retry, readable card/table geometry, named destinations, pack generation/download equality, bounded preview scrolling, and exact mocked policy-save payloads. Final 375px attribution, credential, health-card and policy-editor captures were visually reviewed after corrections and retained in session artifacts. These are deterministic local Chromium results; generation and policy saves were intercepted, with no real provider mutation.

The next approved assistance/discovery batch covers Copilot, Agents and Search:

- All three routes have named task sections and wrapping navigation. Search and Copilot use labeled semantic forms; agent objective/owner and Search controls follow the shared 40px/44px minimum heights.
- Copilot prompts and the agent investigation launch use the shared blue-purple AI identity. Ordinary search/approval actions remain solid blue; suggestions, evidence requests, owner assignment and other secondary decisions are neutral, while stopping an investigation is destructive. Agents now has a direct, task-named page heading.
- Copilot presents degradation, uncertainty, citations, envelope provenance, tool statuses and warnings before supporting tool output. Complete successful tool data remains accessible in a named, keyboard-scrollable disclosure bounded to 480px. Canonical conversion, root-session requests and server thread/revision acceptance remain intact; Shift+Enter retains multiline composition, and pending requests cannot submit a second question.
- The trust boundary is no longer hidden at narrower breakpoints. Browser navigation exposed the old hidden destination; subsequent screenshot review exposed mobile page-padding overriding the fixed composer's bottom reserve. The scoped reserve now survives mobile page padding. Both the last answer and the complete trust panel must end above the fixed composer when scrolled to the bottom.
- Agents presents reconciliation and synthesis before human decisions, supporting activity, evaluation and the full ledger. The ledger is disclosed and keyboard scrollable within 480px. Manifest-backed readiness remains explicit. Independent catalog failure has a retry; decision failures retain the evidence and show an error instead of failing silently. Pending decisions disable competing actions and new investigation launches. Owner/approval payloads, principal scope and the governed-handoff-only guardrail are unchanged; no execution control was added.
- Search retains its intentional Copilot exclusion, supported intent suggestions, query-link auto-search, legacy `items` compatibility, scoped API requests and authorized service/situation/exposure/investigation destinations. Shared pagination distinguishes loaded records from the source count and resets on a new query. Truncation and source/freshness remain visible; complete per-record structured data is available in a named, keyboard-scrollable disclosure bounded to 360px. Subscription context now wraps rather than disappearing behind ellipsis.

Assistance/discovery verification: lint, all 737 unit tests across 70 files, the production build and all 159 selected Playwright checks pass. Six new component cases and twenty-two browser cases cover three routes at 1440/820/768/375/320px plus independent failures, empty/unsupported searches and pending requests/decisions. Checks include real canonical conversion and request payloads, thread continuity, visible qualifications outside closed disclosures, multiline keyboard submission, loaded-result pagination/reset, authorized destinations, exact mocked owner/approval payloads, usable record widths, intentional output scrolling, reachable section destinations, ancestor bounds and final-content/composer clearance. Final mobile composer/trust, search intent/record and agent-decision screenshots were visually reviewed and retained in session artifacts. API calls were intercepted; no real investigation decision, provider mutation or deployment occurred. The current standalone Copilot source has no retained-history composition corresponding to the live deployment; no new history persistence was invented. Successful builds retain the previously observed MSAL server-render messages.

### Final autonomous source-backed completion

The user explicitly requested completion of all remaining recommendations without further approval prompts. Inventory and the remaining source-route reconciliation are implemented locally:

- Inventory uses shared page gutters, section headings, control variants and minimum heights. Named navigation leads to the active summary, records and filters, applicable review workflow and supporting narrative. Records/review precede supporting distributions and the single page-owned insight.
- Provenance follows the active OS, software or Azure source. Missing OS data does not become a healthy-zero summary or contaminate healthy software/Azure views. Partial/unknown source qualifications remain visible. Summary and chart counts explicitly describe loaded, filtered groups rather than claiming complete estate coverage; top charts are actually ordered by count.
- Filters shrink within the page; outer and nested detail tables keep readable minimum column widths inside named, focusable scrollers. Main pagination sits outside horizontal table scrolling. Chart labels and counts reflow instead of disappearing behind ellipsis. Independent normalization/narrative failures expose retries, not empty-success substitutes.
- OS/software/Azure exact drill-downs remain inline beneath the selected group. Forward/backward browser checks uncovered the existing page-zero reload omission; all three pagers now explicitly fetch the first detail page when returning to it. Loaded-detail CSV and fully paginated cross-family CSV preserve their existing, distinct scopes.
- Lifecycle confirmation and mapping review retain explicit operator actions, expected revisions, exact candidate/manual-date payloads and current approval boundaries. Source fingerprints, requested scope, join uncertainty, unknown provisioning state and unlinked software observations remain intact.
- Inventory, Connections and Network now share automatic ArrowLeft/ArrowRight/Home/End tab activation with wraparound and one native tab stop. Disabled tabs are skipped; ordinary Tab navigation remains native.
- Final route reconciliation found Remediation's remaining header-portal placement. Both normal and container-review branches now place one page-owned insight after task content. The container branch also mounts the advisory drawer its follow-up callback previously could not open. Opening it does not authorize or invoke execution.

The source inventory contains exactly **28 routes**. Existing filesystem/registry parity tests remain exhaustive; a shared ownership regression additionally checks all **23 integrated routes** for one explicit insight owner and disabled drawer portals, retaining Network's selected-topology wrapper.

| Source route group | Routes | Coverage and intentional exceptions |
| --- | --- | --- |
| Core operations | `/`, `/compliance`, `/remediation` | Actual-page section/order and empty-state checks; governed Remediation component coverage includes the container branch and advisory drawer. |
| Exposure | `/exposure`, `/exposure/defender-posture`, `/exposure/patch-priorities`, `/exposure/cves/[id]`, `/exposure/kbs/[id]` | Five-width actual-page checks with populated deterministic detail records, source qualifications and handoff continuity. |
| Operational integration | `/connections`, `/connections/fabric`, `/services`, `/services/[name]`, `/situations`, `/situations/[id]` | Five-width actual-page checks, scoped controls, independent failures and readable details. |
| Workspaces | `/network`, `/investigate`, `/twin` | Five-width actual-page checks. Investigate is a dedicated reasoning surface, not a second embedded Copilot launcher. |
| Change review | `/changes`, `/changes/predeploy` | Five-width actual-page checks; observation/advisory and approval meanings retained. |
| Accountability | `/finops`, `/identity`, `/resource-health`, `/governance` | Five-width actual-page checks, independent unavailable states, bounded tables/charts and explicit mocked generation/save payloads. |
| Assistance/discovery | `/copilot`, `/agents`, `/search` | Five-width actual-page checks. Copilot/Agents are dedicated surfaces; Search intentionally has no retained-evidence Copilot adapter. |
| Inventory | `/inventory` | All three views at five widths; filters, root/detail pagination, recovery, source semantics, exact review payloads and both CSV scopes. |
| Legacy alias | `/vulnerabilities` | Redirects to `/exposure/patch-priorities`; no separate UI to restyle. Registry classifies it within the Exposure family. |

**Final local verification:** `npm run lint:fix && npm test` passes with **745 tests across 71 files**; the cumulative ten-spec Playwright run passes **183 checks**; the production build succeeds. Inventory adds five component cases and twenty-two browser cases, shared tab behavior adds two unit and two browser cases, and route-wide insight ownership adds one regression. Existing container-handoff coverage now opens/closes its real advisory drawer while retaining exact handoff payload and no-execution assertions.

Browser checks cover the established 1440/820/768/375/320px matrix, with focused Home/Remediation checks rather than claiming every state at every width. Final Inventory mobile overview/detail captures were visually inspected and retained alongside prior batch captures. APIs and downloads/review decisions were intercepted; no actual lifecycle confirmation, mapping approval, policy save or provider mutation occurred. Initial cumulative runs exposed fractional bounding-box values (360.00003px) and assertions racing native keyboard scrolling. Geometry checks now allow only 0.01px numeric tolerance; keyboard checks await native `scrollend`, verify actual movement in both directions and restore intentional table scroll positions. An earlier Copilot 320px section-jump failure did not recur in five focused repeats or the final cumulative run; the final check also waits for tool-output keyboard scrolling to settle before navigation. Successful production builds retain the pre-existing MSAL server-render `window is not defined` log messages.

The live findings and six-pillar scores remain the **pre-change baseline**, not a post-change live score. Changes have not been deployed or verified on the live host. Browser coverage uses Chromium and mocked API data; this does not fill live-record or Edge coverage gaps. The deployed `/inventory/assets` implementation remains absent from this checkout, so its source-specific clipping cannot honestly be marked fixed. No replacement page, missing history feature, readiness workflow or provider behavior was invented. These refinements do not claim completion of the full Phase 03.1 detail-page design contract or its reliability gates.
