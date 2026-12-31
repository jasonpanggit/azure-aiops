# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Three primary users, all on desktop:

- Operations engineers and SREs who investigate and remediate.
- Cloud architects who review the estate, its risk and posture.
- Service owners and managers who watch risk and accountability.

Persona-specific support is not built yet; it is planned as Phase 17. Stewards also approve ontology and business
mappings.

## Product Purpose

An Azure operations workbench that connects resource inventory, operational evidence, Microsoft Fabric and
AI-assisted investigation. Users inspect scope-aware findings, review cited recommendations, approve supported
remediation and follow execution and verification records.

## Positioning

An operational context graph over Azure and enterprise sources that stay authoritative: every relationship is an
assertion with a source, confidence and observation time, and deterministic evidence ranks above AI inference.

## Operating Context

Investigation, exposure and patch review, change analysis, service reliability, network topology, governance and
remediation approval, over data from Azure Resource Graph, Azure Monitor, Defender and OneLake.

## Capabilities and Constraints

- Next.js 14 / React 18 frontend with a FastAPI backend.
- Read-only by default; a change to Azure needs explicit approval.
- Missing, stale, degraded and unavailable sources are distinct from successful or empty results.
- A capability can be implemented but not live-qualified; the UI must not imply otherwise.

## Evidence on Hand

Synthetic fixtures for local runs and a dev Azure environment. No testimonials, customer data, benchmarks or
pricing exist; do not invent them.

## Product Principles

1. Evidence before inference, with source and freshness visible.
2. Never present missing or stale data as healthy or empty.
3. Nothing changes without approval, and what happened stays traceable.
4. Source systems remain the systems of record.

## Accessibility & Inclusion

WCAG 2.2 AA. Desktop first; smaller screens only need to stay readable.
