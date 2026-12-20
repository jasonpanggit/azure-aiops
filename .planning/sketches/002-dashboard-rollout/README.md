# Sketch 002 — Dashboard rollout to remaining sections

**Design question:** Now that Exposure ships the analytics-dashboard treatment (Sketch 001,
Variant F: donut charts, bar charts, gauges above the data table), which other sections should
get the same treatment, and what does it look like for them specifically?

The app has 15 top-level sections. Rather than sketch all of them at once, this round covers
the 3 most data-heavy, KPI-driven sections that already use `MetricCard`/`PageHeader` grids and
stand to benefit most: **Compliance**, **Inventory**, **FinOps**.

Grounded in real field names and values from the current pages (`compliance/page.tsx`,
`inventory/page.tsx`, `finops/page.tsx`) and reusing the same CSS tokens, donut-chart pattern,
and bar-chart pattern already implemented in `DonutChart.tsx` / `CountBarChart.tsx` /
`globals.css`.

## Variants

| File | Section | What's added above the existing table/grid |
|---|---|---|
| `compliance.html` | Compliance | Posture-score gauge (mirrors the real `RiskGauge` component's needle+arc+separate-readout pattern — no overlay-on-arc hack), violations-by-rule-type bar chart, severity-mix donut |
| `inventory.html` | Inventory | OS-family-mix donut, top-software-by-install-count bar chart, discovery-coverage rings (AUM / Defender / Resource Graph) |
| `finops.html` | FinOps | Savings-by-category donut, waste-by-resource-type bar chart, spend-trend sparkline |

## Design continuity with Exposure (Sketch 001 / Variant F)

- Same KPI strip → dashboard-charts-row → filterable table structure.
- Same donut-chart visual language (conic-gradient ring + center total + legend rows with counts).
- Same bar-chart visual language (label + track + gradient fill + count).
- Colors reuse the existing severity/tone palette (`--color-critical/high/warning/success/info`)
  plus a new `--color-accent` (purple) for the Inventory OS-mix donut, since compliance's
  critical/high/warning/info set didn't have enough distinct hues for a 4th OS family.

## Correction applied during review

The first pass of the Compliance posture gauge used an SVG-with-absolutely-positioned-text-overlay
pattern (value text placed inside the arc). This reproduced the *exact class of bug* just fixed in
PR #216 (donut center-label misalignment) — the text touched/overlapped the arc stroke. Caught
during visual review and replaced with the same pattern the real `RiskGauge.tsx` component already
uses in production: full-track arc + proportional dasharray fill + needle + **separate readout
below the SVG** (not overlaid on it). This is the proven-safe pattern for this codebase's hand-rolled
gauge/chart components — any future gauge sketch should start from this pattern, not the overlay one.

## Next step

Pick which section(s) to implement for real first (or approve all three), and the same worktree →
PR → deploy workflow used for Exposure will be followed: wire real API data into `DonutChart`/
`CountBarChart`/`RiskGauge` (all already exist and are reusable, no new chart components needed),
verified with existing page tests + tsc + lint before shipping.
