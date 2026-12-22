"use client";

import { useEffect, useMemo, useState } from "react";
import { CopilotDrawer } from "@/components/ui/CopilotDrawer";
import { CopilotInsights } from "@/components/ui/CopilotInsights";
import { CopilotDrawerButton } from "@/components/ui/CopilotDrawerButton";
import { EvidenceBar } from "@/components/ui/EvidenceBar";
import { MetricCard } from "@/components/ui/MetricCard";
import { PageHeader } from "@/components/ui/PageHeader";
import { RiskGauge } from "@/components/ui/RiskGauge";
import { StatePanel } from "@/components/ui/StatePanel";
import { StatusBadge, statusTone } from "@/components/ui/StatusBadge";
import { StructuredData } from "@/components/ui/StructuredData";
import { useScope } from "@/lib/scope-context";
import { twinApi } from "@/lib/services";
import { buildTwinCopilotContext } from "@/lib/copilot/page-adapters";
import type {
  Envelope,
  TwinComparison,
  TwinExport,
  TwinScenarioResult,
  TwinSnapshot,
  TwinTraversal,
} from "@/lib/types";

const SCENARIOS = [
  "firewall_failure",
  "route_change",
  "subscription_outage",
  "cve_exploitation",
  "patch_deployment",
  "architecture_remediation",
] as const;

function entityCount(snapshot: Envelope<TwinSnapshot> | null, kind: string): number {
  return snapshot?.data.entities.filter((entity) => entity.kind === kind).length ?? 0;
}

function firstResource(snapshot: Envelope<TwinSnapshot> | null): string {
  const resource = snapshot?.data.entities.find((entity) => entity.kind === "resource");
  return resource?.id.replace(/^resource:/, "") ?? "";
}

function riskScore(snapshot: Envelope<TwinSnapshot> | null): number {
  const point = snapshot?.data.temporal.risk_trend[0];
  return typeof point?.risk_score === "number" ? point.risk_score : 0;
}

/** Current and historical operating-state twin for impact, scenario, and traversal analysis. */
export default function OperationalTwinPage() {
  const { scope } = useScope();
  const [snapshot, setSnapshot] = useState<Envelope<TwinSnapshot> | null>(null);
  const [comparison, setComparison] = useState<Envelope<TwinComparison> | null>(null);
  const [scenarioType, setScenarioType] = useState<(typeof SCENARIOS)[number]>("firewall_failure");
  const [scenario, setScenario] = useState<Envelope<TwinScenarioResult> | null>(null);
  const [traversal, setTraversal] = useState<Envelope<TwinTraversal> | null>(null);
  const [exported, setExported] = useState<Envelope<TwinExport> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [copilotOpen, setCopilotOpen] = useState(false);
  const [exportExpanded, setExportExpanded] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    Promise.allSettled([twinApi.graph(scope), twinApi.compare(scope)]).then(([graphResult, compareResult]) => {
      if (!active) return;
      if (graphResult.status === "fulfilled") {
        setSnapshot(graphResult.value);
      } else {
        setError(graphResult.reason instanceof Error ? graphResult.reason.message : "Unable to load operational twin");
      }
      if (compareResult.status === "fulfilled") setComparison(compareResult.value);
      setLoading(false);
    });
    return () => {
      active = false;
    };
  }, [scope]);

  const selectedResource = useMemo(() => firstResource(snapshot), [snapshot]);

  useEffect(() => {
    if (!selectedResource) return;
    let active = true;
    Promise.allSettled([
      twinApi.scenario(scenarioType, selectedResource, scope),
      twinApi.traverse(selectedResource, scope),
      twinApi.export(scope),
    ]).then(([scenarioResult, traversalResult, exportResult]) => {
      if (!active) return;
      if (scenarioResult.status === "fulfilled") setScenario(scenarioResult.value);
      if (traversalResult.status === "fulfilled") setTraversal(traversalResult.value);
      if (exportResult.status === "fulfilled") setExported(exportResult.value);
    });
    return () => {
      active = false;
    };
  }, [scenarioType, scope, selectedResource]);

  const risk = riskScore(snapshot);

  // Read-only contextual Copilot over the already-loaded request-time twin.
  // Entity/relationship/temporal/scenario/traversal identities keep provenance
  // and bounds; unsupported edges and historical evidence stay uncertain rather
  // than asserted; no row carries mutation authority (D-03, D-04, D-08, D-09).
  const twinData = snapshot?.data ?? null;
  const twinAvailable = !error && Boolean(snapshot);
  const twinCopilot = buildTwinCopilotContext({
    scope,
    twinId: twinData?.twin_id ?? "operational-twin",
    version: twinData?.version,
    previousVersion: twinData?.previous_version,
    observedAt: twinData?.observed_at,
    liveObservedAt: snapshot?.live_observed_at,
    confidence: twinData?.confidence,
    entities: (twinData?.entities ?? []).map((entity) => {
      const properties = entity.properties ?? {};
      const resourceId = typeof properties.resource_id === "string" ? properties.resource_id : undefined;
      const businessService = typeof properties.business_service === "string" ? properties.business_service : undefined;
      return {
        id: entity.id,
        kind: entity.kind,
        name: entity.name,
        version: entity.version,
        state: entity.state,
        confidence: entity.confidence,
        business_service: businessService,
        resource_id: resourceId,
      };
    }),
    entitiesTotal: twinData?.entities.length ?? 0,
    relationships: (twinData?.relationships ?? []).map((relationship) => ({
      id: relationship.id,
      source: relationship.source,
      target: relationship.target,
      type: relationship.type,
      confidence: relationship.confidence,
    })),
    relationshipsTotal: twinData?.relationships.length ?? 0,
    timeline: (twinData?.timeline ?? []).map((event) => ({
      timestamp: event.timestamp,
      type: event.type,
      entity: event.entity,
      summary: event.summary,
    })),
    timelineTotal: twinData?.timeline.length ?? 0,
    traversal: traversal
      ? {
          resource_id: traversal.data.resource_id,
          path: traversal.data.path.map((entity) => ({ id: entity.id, kind: entity.kind, name: entity.name })),
          business_consequence: traversal.data.business_consequence,
        }
      : null,
    scenario: scenario
      ? {
          scenario: scenario.data.scenario,
          target: scenario.data.target,
          likely_impact: scenario.data.likely_impact,
          risk_delta: scenario.data.risk_delta,
          impacted_count: scenario.data.impacted_entities.length,
          assumptions: scenario.data.assumptions,
        }
      : null,
    selectedResourceId: selectedResource || null,
    available: twinAvailable,
    freshness: twinAvailable ? "fresh" : "unavailable",
    staleTemporalEvidence: comparison?.data.previous_version
      ? [`previous revision ${comparison.data.previous_version}`]
      : [],
    evidence: snapshot?.evidence ?? [],
  });

  return (
    <main className="page-container twin-workspace operational-page" aria-label="Operational Digital Twin">
      <PageHeader
        eyebrow="Operational context"
        title="Operational digital twin"
        description="Explore current dependencies, compare revisions, and estimate scenario impact. This request-time model is advisory."
        actions={
          <div className="twin-header-actions" aria-label="Twin actions">
            <CopilotDrawerButton onClick={() => setCopilotOpen(true)} label="Ask Copilot about the twin" />
            <button className="button" type="button" onClick={() => void twinApi.graph(scope).then(setSnapshot)}>
              Refresh current state
            </button>
            <button
              className="button"
              type="button"
              onClick={() => {
                const payload = JSON.stringify(exported?.data ?? snapshot?.data ?? {}, null, 2);
                if (typeof navigator !== "undefined") void navigator.clipboard?.writeText(payload);
              }}
            >
              Copy export
            </button>
          </div>
        }
      />

      {error ? <StatePanel title="Twin unavailable" message={error} tone="error" /> : null}
      {loading ? <StatePanel title="Loading twin" message="Composing live operational state with semantic graph context." tone="loading" /> : null}
      {snapshot ? (
        <EvidenceBar
          evidence={snapshot.evidence}
          knowledgeVersion={snapshot.knowledge_version}
          warnings={snapshot.warnings}
          liveObservedAt={snapshot.live_observed_at}
          sourceStatus={snapshot.source_status}
        />
      ) : null}

      <nav className="section-nav" aria-label="Twin sections">
        <a href="#twin-model">Twin model</a>
        <a href="#twin-traversal">Business impact</a>
        <a href="#twin-scenario">Scenario analysis</a>
        <a href="#twin-temporal">Temporal view</a>
        <a href="#twin-dependencies">Dependency evolution</a>
        <a href="#twin-questions">Questions to explore</a>
        <a href="#twin-export">Raw twin export</a>
      </nav>

      <div className="predeploy-summary">
        <section className="card">
          <div className="card-header">
            <h2>Risk trend</h2>
          </div>
          <div className="card-body risk-gauge-body">
            <RiskGauge score={risk} label="Scenario-weighted risk" detail="Current twin risk signal" />
          </div>
        </section>
        <section className="metric-grid" aria-label="Twin summary">
          <MetricCard label="Entities" value={snapshot?.data.entities.length ?? 0} detail="Canonical current-state nodes" />
          <MetricCard label="Dependencies" value={snapshot?.data.relationships.length ?? 0} detail="Semantic and topology links" />
          <MetricCard label="Changes" value={snapshot?.data.temporal.change_history.length ?? 0} detail="Temporal events in the latest revision" />
        </section>
      </div>

      <section className="workspace-grid twin-grid">
        <section id="twin-model" className="card" aria-labelledby="twin-model-heading">
          <div className="card-header"><div><h2 id="twin-model-heading">Twin model</h2><p>Review represented entities, relationships, revision, and confidence.</p></div><StatusBadge label={`${snapshot?.data.confidence ?? "unknown"} confidence`} tone={statusTone(snapshot?.data.confidence)} /></div>
          <div className="card-body">
          <div className="entity-pill-row" aria-label="Twin entity counts">
            {["business_service", "application", "environment", "subscription", "resource", "vulnerability", "incident", "remediation", "owner"].map((kind) => (
              <span key={kind} className="entity-pill">
                {kind.replace("_", " ")} <strong>{entityCount(snapshot, kind)}</strong>
              </span>
            ))}
          </div>
          <p className="muted">
            Version {snapshot?.data.version ?? "unknown"} is derived at request time; AIOps supplies the semantic model while operational state remains live.
          </p>
          </div>
        </section>

        <section id="twin-traversal" className="card" aria-labelledby="twin-traversal-heading">
          <div className="card-header"><div><h2 id="twin-traversal-heading">Business impact traversal</h2><p>Trace a resource to its applications, services, owners, and reported consequences.</p></div></div>
          <div className="card-body">
          {traversal ? (
            <>
              <p className="panel-lead">{traversal.data.resource_id}</p>
              <ol className="timeline-list">
                {traversal.data.path.map((entity) => (
                  <li key={entity.id}>
                    <strong>{entity.kind.replace("_", " ")}</strong>
                    <span>{entity.name}</span>
                  </li>
                ))}
              </ol>
              <p className="muted">Consequence: {traversal.data.business_consequence.join(" -> ")}</p>
            </>
          ) : (
            <p className="muted">No resource traversal is available for the current scope.</p>
          )}
          </div>
        </section>

        <section id="twin-scenario" className="card" aria-labelledby="twin-scenario-heading">
          <div className="card-header"><div><h2 id="twin-scenario-heading">Scenario analysis</h2><p>Estimate impact without executing infrastructure changes. Validate assumptions before acting.</p></div></div>
          <div className="card-body">
          <label className="field-label" htmlFor="scenario">
            Scenario
          </label>
          <select id="scenario" value={scenarioType} onChange={(event) => setScenarioType(event.target.value as (typeof SCENARIOS)[number])}>
            {SCENARIOS.map((item) => (
              <option key={item} value={item}>
                {item.replaceAll("_", " ")}
              </option>
            ))}
          </select>
          <p className="panel-lead">{scenario?.data.likely_impact ?? "Select a scenario to estimate impact."}</p>
          <div className="split-kpis">
            <MetricCard label="Risk delta" value={scenario?.data.risk_delta ?? 0} detail="Estimated change" />
            <MetricCard label="Impacted" value={scenario?.data.impacted_entities.length ?? 0} detail="Related twin entities" />
          </div>
          </div>
        </section>

        <section id="twin-temporal" className="card" aria-labelledby="twin-temporal-heading">
          <div className="card-header"><div><h2 id="twin-temporal-heading">Temporal view</h2><p>Compare revisions and review the latest observed changes.</p></div></div>
          <div className="card-body">
          <p className="panel-lead">{comparison?.data.summary ?? "No comparison loaded."}</p>
          <ol className="timeline-list">
            {(snapshot?.data.timeline ?? []).slice(0, 6).map((event, index) => (
              <li key={`${event.type}-${event.timestamp}-${index}`}>
                <strong>{event.type.replaceAll("_", " ")}</strong>
                <span>{event.summary}</span>
                <small>{event.timestamp}</small>
              </li>
            ))}
          </ol>
          </div>
        </section>

        <section id="twin-dependencies" className="card" aria-labelledby="twin-dependencies-heading">
          <div className="card-header"><div><h2 id="twin-dependencies-heading">Dependency evolution</h2><p>Compare current and prior relationship counts by type.</p></div></div>
          <div className="card-body">
          <div className="compact-table" role="table" aria-label="Dependency evolution">
            {(snapshot?.data.temporal.dependency_evolution ?? []).slice(0, 8).map((row) => (
              <div className="compact-row" role="row" key={String(row.relationship_type)}>
                <span>{String(row.relationship_type).replaceAll("_", " ")}</span>
                <strong>{String(row.current_count)} current</strong>
                <small>{String(row.previous_count)} prior</small>
              </div>
            ))}
          </div>
          </div>
        </section>

        <section id="twin-questions" className="card" aria-labelledby="twin-questions-heading">
          <div className="card-header"><div><h2 id="twin-questions-heading">Questions to explore</h2><p>Use these prompts to investigate the twin with Copilot.</p></div></div>
          <div className="card-body">
          <details className="source-section-details">
            <summary>View suggested questions</summary>
          <div className="recommended-action-list">
            {[
              "Which business services are affected if this route changes?",
              "What changed since the previous twin revision?",
              "Simulate CVE exploitation for internet-reachable resources.",
              "Draft a validation checklist for the selected remediation.",
            ].map((question) => (
              <span key={question}>{question}</span>
            ))}
          </div>
          </details>
          </div>
        </section>
      </section>

      <section id="twin-export" className="card" aria-labelledby="twin-export-heading">
          <div className="card-header"><div><h2 id="twin-export-heading">Raw twin export</h2><p>Inspect the complete exported state. Use Copy export to copy the full payload.</p></div></div>
          <div className="card-body">
            <details
              className="twin-export-details"
              onToggle={(event) => setExportExpanded(event.currentTarget.open)}
            >
              <summary>Inspect export data</summary>
              {exportExpanded && (
                <div
                  className="twin-export-data"
                  role="region"
                  aria-label="Raw twin export data"
                  tabIndex={0}
                >
                  <StructuredData value={exported?.data ?? snapshot?.data ?? {}} />
                </div>
              )}
            </details>
          </div>
      </section>

      <CopilotInsights
        snapshot={twinCopilot.snapshot}
        requestedScope={twinCopilot.requestedScope}
        contextLabel="Operational twin"
        onOpenCopilot={() => setCopilotOpen(true)}
      />

      <CopilotDrawer
        showPageInsight={false}
        open={copilotOpen}
        onClose={() => setCopilotOpen(false)}
        contextLabel="Operational twin"
        requestedScope={twinCopilot.requestedScope}
        snapshot={twinCopilot.snapshot}
        starterQuestions={twinCopilot.starterQuestions}
      />
    </main>
  );
}
