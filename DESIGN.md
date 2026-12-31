---
name: Azure AI Operations Workbench
description: Light, dense desktop workbench for Azure operational evidence.
colors:
  brand: "#0f6cbd"
  brand-hover: "#115ea3"
  brand-subtle: "#eff6fc"
  canvas: "#eef2f7"
  surface: "#ffffff"
  surface-subtle: "#fafafa"
  surface-muted: "#f0f2f5"
  text: "#17202a"
  text-secondary: "#56616f"
  text-muted: "#5f6b78"
  border: "#dfe3e8"
  border-strong: "#c9cfd7"
  critical: "#b42318"
  critical-subtle: "#fff1f0"
  high: "#d83b01"
  high-subtle: "#fff4e8"
  warning: "#8a6100"
  warning-subtle: "#fff8e1"
  success: "#107c10"
  success-subtle: "#f1faf1"
  info: "#005a9e"
  info-subtle: "#eef6fc"
  shell-navy: "#0b1d34"
typography:
  headline:
    fontFamily: "Segoe UI Variable, Segoe UI, Arial, sans-serif"
    fontSize: "28px"
    fontWeight: 650
    lineHeight: 1.2
    letterSpacing: "-0.015em"
  title:
    fontFamily: "Segoe UI Variable, Segoe UI, Arial, sans-serif"
    fontSize: "18px"
    fontWeight: 650
    lineHeight: 1.3
    letterSpacing: "-0.015em"
  subtitle:
    fontFamily: "Segoe UI Variable, Segoe UI, Arial, sans-serif"
    fontSize: "15px"
    fontWeight: 650
    lineHeight: 1.35
    letterSpacing: "-0.015em"
  metric:
    fontFamily: "Segoe UI Variable, Segoe UI, Arial, sans-serif"
    fontSize: "30px"
    fontWeight: 650
    lineHeight: 1
  body:
    fontFamily: "Segoe UI Variable, Segoe UI, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.45
  body-small:
    fontFamily: "Segoe UI Variable, Segoe UI, Arial, sans-serif"
    fontSize: "12px"
  label:
    fontFamily: "Segoe UI Variable, Segoe UI, Arial, sans-serif"
    fontSize: "11px"
    fontWeight: 700
    letterSpacing: "0.06em"
rounded:
  sm: "4px"
  md: "8px"
  lg: "12px"
  pill: "999px"
spacing:
  "4": "4px"
  "6": "6px"
  "8": "8px"
  "10": "10px"
  "12": "12px"
  "16": "16px"
  "18": "18px"
  "24": "24px"
  "32": "32px"
components:
  button:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.sm}"
    padding: "8px 12px"
    height: "40px"
  button-hover:
    backgroundColor: "{colors.surface-muted}"
  button-primary:
    backgroundColor: "{colors.brand}"
    textColor: "{colors.surface}"
    rounded: "{rounded.sm}"
    padding: "8px 12px"
  button-primary-hover:
    backgroundColor: "{colors.brand-hover}"
  button-quiet:
    textColor: "{colors.brand}"
    rounded: "{rounded.sm}"
  button-danger:
    backgroundColor: "{colors.critical-subtle}"
    textColor: "{colors.critical}"
    rounded: "{rounded.sm}"
  card:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.md}"
    padding: "19px"
  status-badge:
    backgroundColor: "{colors.surface-muted}"
    textColor: "{colors.text-secondary}"
    rounded: "{rounded.pill}"
    padding: "3px 8px"
  table-header:
    backgroundColor: "{colors.surface-subtle}"
    textColor: "{colors.text-muted}"
    typography: "{typography.label}"
    padding: "14px 20px"
---

# Design System: Azure AI Operations Workbench

## Overview

**Creative North Star: "The Operations Workbench"** (unconfirmed; taken from the app title)

A light interface with a fixed dark-navy top bar, a white left navigation and a pale blue-grey canvas. White, bordered
containers hold tables, metrics and evidence. Type is small and dense. One blue carries actions, links, selection and
focus; other hues mostly report state.

Primary source: `web/src/app/globals.css`. Components: `web/src/components/`. Fluent UI (`webLightTheme`) also wraps
the app and supplies some components; its tokens are not part of the CSS variables recorded here.

**Key Characteristics:**
- Light theme only; no dark theme was found.
- System font stack, mostly 11–14px.
- 4px controls, 8px containers, pill badges.
- Evidence completeness and freshness are printed as text, not colour alone.

## Colors

Neutral blue-greys with one blue accent and a separate set of state colours.

### Primary
- **Brand Blue** (brand): primary buttons, links, active navigation, table row hover (via brand-subtle), focus.

### Neutral
- **Canvas** (canvas): page background.
- **Surface** (surface, surface-subtle, surface-muted): containers; table headers and footers; neutral badges and hover.
- **Ink** (text, text-secondary, text-muted): body, supporting copy, metadata and labels.
- **Rule** (border, border-strong): containers and dividers; controls and dashed empty states.
- **Shell Navy** (shell-navy): start of the top bar gradient (`105deg, #0b1d34, #102f50 58%, #164f6d`).

### State
Each state has a foreground and a subtle background: critical, high, warning, success, info. `status-badge` adds a
matching tinted border written as a literal hex. "Unknown" uses a literal warm grey (`#695b4b` on `#f6f3ef`).

## Typography

**Body and heading font:** Segoe UI Variable (with Segoe UI, Arial, sans-serif). No web font is loaded.
**Monospace:** no single stack (see Unconfirmed).

### Hierarchy
- **Headline** (650, 28px, 1.2): page `h1`.
- **Title** (650, 18px, 1.3): `h2`.
- **Subtitle** (650, 15px, 1.35): `h3`.
- **Metric** (650, 30px, 1): metric card values; numeric tables in Inventory use tabular figures.
- **Body** (400, 14px, 1.45): default. Paragraphs in page and drawer containers use line-height 1.6 with no max width.
- **Small** (12px): the most frequent explicit size; metadata, field labels, metric detail.
- **Label** (700, 11px, 0.06em, uppercase): table headers. Eyebrows use 10px / 0.09em in brand blue.

## Layout

- **Shell:** 56px fixed top bar; 244px fixed sidebar that collapses to a 64px rail on desktop (821px and up).
- **Content:** max width 1920px, centred. `page-container` pads 32px 32px 54px; `page-shell` pads 28px 32px 54px with an
  18px grid gap. Narrow screens use 22px 18px 38px.
- **Rhythm:** 8px, 12px and 16px are the common gaps, followed by 6px, 10px and 4px. There are no spacing variables.
- **Page header:** wrapping row with evidence signal, eyebrow, title, description and metadata; actions on the right.
- **Responsive:** `--control-height` rises from 40px to 44px at 820px and below; grids drop to one column. Breakpoint
  widths vary by feature. Wide tables scroll horizontally.

## Elevation & Depth

Mostly bordered surfaces with one soft card shadow; stronger shadows for overlays and hover.

### Shadow Vocabulary
- **Card** (`0 1px 2px rgb(16 37 63 / 6%), 0 6px 18px rgb(16 37 63 / 5%)`): cards, metric cards, table wrappers.
- **Overlay** (`0 8px 24px rgb(0 0 0 / 18%)`): floating menus and dialogs.
- **Hover lift:** `.card` moves up 1px and actionable metric cards 2px, each with a deeper literal shadow (160ms).

The page container also has two faint radial tints (teal and blue). The copilot drawer sits above a dimmed backdrop.

## Shapes

Controls use 4px (sm), containers 8px (md), badges and shortcut links are pills, dots and avatars are circles. 12px (lg)
appears rarely. Containers usually have a 1px solid border. A 3px left stripe marks metric cards, evidence bars and the
active navigation item. A dashed border marks the empty state panel.

## Components

### Buttons
- **Base / secondary:** white, 1px strong border, 4px radius, 14px/600, minimum height `--control-height`.
- **Primary** (`button-primary`; `button-ai` is styled identically): brand fill, darker on hover.
- **Quiet:** transparent with brand text. **Danger:** critical-subtle fill, critical text. **Light:** white, for dark
  backgrounds.
- **Disabled:** 55% opacity, not-allowed cursor. **Focus:** 3px focus-colour outline, 2px offset.

### Status badges
Pill, 24px minimum height, 11px/600, a 7px dot in the text colour and a text label. Tones: critical, high, warning,
success, info, neutral, unknown.

### Cards / Containers
White, 1px border, 8px radius, card shadow. Card header: 17px 19px with a bottom divider; body: 19px. Metric card:
17px 18px, 124px minimum height, 3px brand stripe, label / value / detail; an unknown value shows an em dash.

### Inputs / Fields
White, 1px strong border, 4px radius, inherited font, labels above at 600 weight. Height is not uniform.

### Navigation
Sidebar links: 38px, 13px/500, 6px radius; hover uses surface-muted; active uses brand text on brand-subtle with a 3px
brand bar. Tab list: muted bordered track, 8px radius, tabs at control height.

### Tables
Uppercase label headers on surface-subtle, 1px row dividers, top-aligned cells. `data-table` pads cells 14px 20px inside
a bordered, shadowed, scrollable wrapper. A footer on surface-subtle holds the range summary and paging.

### Evidence bar and state panel
The evidence bar is a compact bordered strip with a tone-coloured left stripe showing coverage, confidence, source and
freshness. The state panel is centred with a dashed border for empty; partial and stale turn warning-tinted, error
critical-tinted, and those three align left.

## Do's and Don'ts

### Do:
- **Do** use the `--color-*`, `--radius-*`, `--shadow-*` and `--control-height` variables declared in `:root`.
- **Do** reuse `PageHeader`, `StatusBadge`, `MetricCard`, `EvidenceBar`, `StatePanel` and `TablePagination`.
- **Do** pair a status colour with a text label.
- **Do** show missing, stale, partial and unavailable evidence distinctly from empty or healthy (WCAG 2.2 AA and this
  rule come from PRODUCT.md).

### Don't:
- **Don't** copy the undeclared variables or literal fallbacks listed below into new rules.

## Unconfirmed

No interview was held. These are evidence-based placeholders: the North Star name, the colour names, and the mapping of
CSS rules to the headline / title / label roles.

### Observed inconsistencies (not rules)
- **Undeclared variables** are referenced but never defined: `--color-text-primary`, `--color-border-subtle`,
  `--color-surface-hover`, `--color-surface-accent`, `--color-brand-contrast`, `--color-surface-alt`, `--border-subtle`,
  `--font-mono`, `--font-geist-mono`, `--muted-foreground`, `--foreground`.
- **Monospace** stacks differ; Geist font files sit in `app/fonts` but no reference loading them was found.
- **Focus rings** are 2px brand or 3px focus, with differing fallback colours.
- **Control heights** include 36, 38, 40, 44px and `--control-height`.
- **Radii** of 6px, 7px, 8px and 18px are hard-coded beside the tokens.
- **Card and state borders** mix the border token with many literal hexes and left stripes of 3px or 5px.
- **Two table styles** (`data-table`, `operations-table`) differ in border model and header padding.
- **`.segmented-control`** is declared twice with different looks; the declarations cascade together.
- **Evidence bar** `high` tone uses the critical colour, not high.
- **Font weights** 600, 650 and 700 are all used for emphasis.
- **Reduced motion** overrides cover only some feature areas, not the global pulse, card lift or drawer animations.
- **Media queries** mix `max-width` and `width <=` syntax and many breakpoint values.
