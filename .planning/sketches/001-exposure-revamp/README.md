# Sketch 001 — Exposure page revamp

**Design question:** What should the polished, "wow the audience" direction for the Exposure section (Overview / Defender exposure / Patch priorities) look like?

Grounded in the real deployed patch-priorities data (KB5122874, KB5123099, KB890830, vm1/vm2, Critical/High severities) and the app's current brand tokens (`--color-brand: #0f6cbd`, existing severity palette).

## Variants

| File | Direction | Vibe |
|---|---|---|
| `a-refined-enterprise.html` | Light, restrained, close to current brand but tightened spacing, KPI strip, rank chips, severity pills, single-line truncated resource IDs, segmented control + pill filters | Professional, low-risk, "Microsoft admin console done right" |
| `b-risk-driven.html` | Dark mode, gradient risk-score hero card, glowing severity pills, radial rank badges | Dramatic, SOC/security-command-center feel — highest "wow" factor |
| `c-modern-cards.html` | Light, card-per-row layout (no traditional table), donut-ring KPIs, pill tabs, gradient "Ask Copilot" CTA | Modern SaaS dashboard, most visually distinct from current app |

## What's fixed in every variant (from the reported bug)
- Checkbox no longer touches/overlaps a section border — the "Include installed/resolved" toggle now sits inside its own padded row with breathing room above/below.
- KPI/stat strip added above the table so the page reads as a dashboard, not just a data grid.
- Rank shown as a visual chip/badge instead of a plain number.
- Severity shown as a colored chip/dot instead of buried in body text.
- Resource ID truncated to one line with hover tooltip (carried over from PR #214).

## Next step
Pick one variant (or mix elements, e.g. "B's severity styling + A's overall light layout") and I'll implement it for real across the actual Next.js pages (Overview, Defender exposure, Patch priorities), verified with tests + Playwright before shipping.
