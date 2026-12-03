"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { CopilotDrawer } from "@/components/ui/CopilotDrawer";
import { CopilotInsights } from "@/components/ui/CopilotInsights";
import { CopilotDrawerButton } from "@/components/ui/CopilotDrawerButton";
import { MetricCard } from "@/components/ui/MetricCard";
import { MetricSparkline } from "@/components/ui/MetricSparkline";
import { PageHeader } from "@/components/ui/PageHeader";
import { StatePanel } from "@/components/ui/StatePanel";
import { StatusBadge, statusTone } from "@/components/ui/StatusBadge";
import { UtilizationBarChart } from "@/components/ui/UtilizationBarChart";
import { buildResourceHealthCopilotContext } from "@/lib/copilot/page-adapters";
import type { ScopeSelection } from "@/lib/scope";
import { useScope } from "@/lib/scope-context";
import { inventoryApi, resourceHealthApi } from "@/lib/services";
import type {
  EvidenceItem,
  FlatInventoryResource,
  ResourceHealthSnapshot,
  ResourceUtilization,
} from "@/lib/types";

const MAX_ACTIVE_HEALTH_REQUESTS = 6;
const SUPPORTED_RESOURCE_TYPES = new Set([
  "microsoft.compute/virtualmachines",
  "microsoft.app/containerapps",
]);

interface CardHealth {
  loading: boolean;
  data: ResourceUtilization | null;
  snapshot: ResourceHealthSnapshot | null;
  evidence: EvidenceItem[];
  error: string | null;
}

interface HealthJob {
  key: string;
  resourceId: string;
  scope: ScopeSelection;
  generation: number;
  forceRefresh: boolean;
}

function formatBytes(value: number | null): string {
  if (value == null) return "—";
  if (value >= 1_073_741_824) return `${(value / 1_073_741_824).toFixed(1)} GB`;
  if (value >= 1_048_576) return `${(value / 1_048_576).toFixed(1)} MB`;
  if (value >= 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${value.toFixed(0)} B`;
}

function formatPercent(value: number | null): string {
  return value == null ? "—" : `${value.toFixed(1)}%`;
}

function resourceKey(resourceId: string): string {
  return resourceId.toLocaleLowerCase();
}

function errorMessage(error: unknown): string {
  return error instanceof Error && error.message
    ? error.message
    : "Could not load live health.";
}

function ResourceCard({
  resource,
  health,
  onRetry,
}: {
  resource: FlatInventoryResource;
  health: CardHealth | undefined;
  onRetry: () => void;
}) {
  const detail = health?.data;
  return (
    <article className="card health-resource-card" aria-label={resource.resource_name}>
      <div className="health-resource-header">
        <div className="health-resource-title">
          <h3>{resource.resource_name}</h3>
          <div className="cell-subtext">{resource.resource_group}</div>
        </div>
        {detail ? (
          <StatusBadge
            label={detail.status}
            tone={statusTone(detail.status)}
            compact
          />
        ) : null}
      </div>

      {health?.loading ? (
        <div
          className="cell-subtext"
          role="status"
          aria-label={`Loading health for ${resource.resource_name}`}
        >
          Fetching live utilization…
        </div>
      ) : null}

      {health?.error ? (
        <div
          className="state-panel state-error"
          role="alert"
          aria-label={`Health error for ${resource.resource_name}`}
        >
          <p>{health.error}</p>
          <button
            type="button"
            className="button button-secondary"
            aria-label={`Retry health for ${resource.resource_name}`}
            onClick={onRetry}
          >
            Retry
          </button>
        </div>
      ) : null}

      {detail ? (
        <>
          <div className="health-resource-cpu">
            <MetricSparkline data={detail.cpu_series ?? []} max={100} />
            <div>
              <div style={{ fontSize: "1.25rem", fontWeight: 700 }}>
                {formatPercent(detail.cpu_percent)}
              </div>
              <div className="cell-subtext">CPU</div>
            </div>
          </div>

          <div className="health-resource-metrics">
            <span className="cell-subtext">
              Memory: {formatPercent(detail.memory_percent)}
            </span>
            <span className="cell-subtext">
              Disk free: {formatPercent(detail.disk_free_percent)}
            </span>
            <span className="cell-subtext">
              Net in: {formatBytes(detail.network_in_bytes)}
            </span>
            <span className="cell-subtext">
              Net out: {formatBytes(detail.network_out_bytes)}
            </span>
            <span className="cell-subtext">
              Disk read: {formatBytes(detail.disk_read_bytes)}
            </span>
            <span className="cell-subtext">
              Disk write: {formatBytes(detail.disk_write_bytes)}
            </span>
          </div>

          <div className="cell-subtext">
            {detail.error ? detail.error : `Observed ${detail.observed_at}`}
          </div>
        </>
      ) : null}
    </article>
  );
}

/**
 * Inventory-first compute utilization with independently hydrated health cards.
 *
 * One page-lifetime scheduler owns all initial, retry, refresh, and scope-change
 * requests. Aborted requests continue occupying their slots until their
 * promises settle, keeping the global active request count at six or fewer.
 */
export default function ResourceHealthPage() {
  const { scope } = useScope();
  const [resources, setResources] = useState<FlatInventoryResource[]>([]);
  const [inventoryLoading, setInventoryLoading] = useState(true);
  const [inventoryError, setInventoryError] = useState<string | null>(null);
  const [healthById, setHealthById] = useState<Record<string, CardHealth>>({});
  const [copilotOpen, setCopilotOpen] = useState(false);

  const mountedRef = useRef(true);
  const generationRef = useRef(0);
  const queueRef = useRef<HealthJob[]>([]);
  const activeCountRef = useRef(0);
  const requestSequenceRef = useRef(0);
  const activeControllersRef = useRef(new Map<number, AbortController>());

  const pump = useCallback(() => {
    if (!mountedRef.current) return;
    while (
      activeCountRef.current < MAX_ACTIVE_HEALTH_REQUESTS &&
      queueRef.current.length > 0
    ) {
      const job = queueRef.current.shift();
      if (!job || job.generation !== generationRef.current) continue;

      const controller = new AbortController();
      const requestId = requestSequenceRef.current + 1;
      requestSequenceRef.current = requestId;
      activeControllersRef.current.set(requestId, controller);
      activeCountRef.current += 1;

      let request: ReturnType<typeof resourceHealthApi.resource>;
      try {
        request = resourceHealthApi.resource(
          job.resourceId,
          job.scope,
          job.forceRefresh,
          { signal: controller.signal },
        );
      } catch (error) {
        request = Promise.reject(error);
      }

      void request
        .then((response) => {
          if (
            !mountedRef.current ||
            controller.signal.aborted ||
            job.generation !== generationRef.current
          ) {
            return;
          }
          const detail = response.data.resources[0];
          if (!detail) {
            throw new Error("No live health data was returned for this resource.");
          }
          setHealthById((current) => ({
            ...current,
            [job.key]: {
              loading: false,
              data: detail,
              snapshot: response.data,
              evidence: response.evidence,
              error: detail.error || null,
            },
          }));
        })
        .catch((error: unknown) => {
          if (
            !mountedRef.current ||
            controller.signal.aborted ||
            job.generation !== generationRef.current
          ) {
            return;
          }
          setHealthById((current) => ({
            ...current,
            [job.key]: {
              loading: false,
              data: null,
              snapshot: null,
              evidence: [],
              error: errorMessage(error),
            },
          }));
        })
        .finally(() => {
          activeControllersRef.current.delete(requestId);
          activeCountRef.current -= 1;
          pump();
        });
    }
  }, []);

  const startGeneration = useCallback(
    (
      nextResources: FlatInventoryResource[],
      requestScope: ScopeSelection,
      forceRefresh: boolean,
    ) => {
      const generation = generationRef.current + 1;
      generationRef.current = generation;
      queueRef.current = [];
      activeControllersRef.current.forEach((controller) => controller.abort());

      const nextHealth: Record<string, CardHealth> = {};
      const jobs: HealthJob[] = [];
      for (const resource of nextResources) {
        const key = resourceKey(resource.resource_id);
        nextHealth[key] = {
          loading: true,
          data: null,
          snapshot: null,
          evidence: [],
          error: null,
        };
        jobs.push({
          key,
          resourceId: resource.resource_id,
          scope: requestScope,
          generation,
          forceRefresh,
        });
      }
      setHealthById(nextHealth);
      queueRef.current = jobs;
      pump();
    },
    [pump],
  );

  useEffect(() => {
    mountedRef.current = true;
    const activeControllers = activeControllersRef.current;
    return () => {
      mountedRef.current = false;
      generationRef.current += 1;
      queueRef.current = [];
      activeControllers.forEach((controller) => controller.abort());
    };
  }, []);

  useEffect(() => {
    const generation = generationRef.current + 1;
    generationRef.current = generation;
    queueRef.current = [];
    activeControllersRef.current.forEach((controller) => controller.abort());
    setResources([]);
    setHealthById({});
    setInventoryError(null);
    setInventoryLoading(true);

    void inventoryApi
      .resources(scope, 0, 500)
      .then((response) => {
        if (!mountedRef.current || generation !== generationRef.current) return;
        const unique = new Map<string, FlatInventoryResource>();
        for (const resource of response.data.resources) {
          if (
            !SUPPORTED_RESOURCE_TYPES.has(
              resource.resource_type.toLocaleLowerCase(),
            )
          ) {
            continue;
          }
          const key = resourceKey(resource.resource_id);
          if (!unique.has(key)) unique.set(key, resource);
        }
        const nextResources = Array.from(unique.values());
        setResources(nextResources);
        setInventoryLoading(false);

        const nextHealth: Record<string, CardHealth> = {};
        for (const resource of nextResources) {
          const key = resourceKey(resource.resource_id);
          nextHealth[key] = {
            loading: true,
            data: null,
            snapshot: null,
            evidence: [],
            error: null,
          };
          queueRef.current.push({
            key,
            resourceId: resource.resource_id,
            scope,
            generation,
            forceRefresh: false,
          });
        }
        setHealthById(nextHealth);
        pump();
      })
      .catch((error: unknown) => {
        if (!mountedRef.current || generation !== generationRef.current) return;
        setInventoryError(errorMessage(error));
        setInventoryLoading(false);
      });
  }, [pump, scope]);

  const handleRefresh = useCallback(() => {
    startGeneration(resources, scope, true);
  }, [resources, scope, startGeneration]);

  const retryResource = useCallback(
    (resource: FlatInventoryResource) => {
      const key = resourceKey(resource.resource_id);
      setHealthById((current) => ({
        ...current,
        [key]: {
          loading: true,
          data: null,
          snapshot: null,
          evidence: [],
          error: null,
        },
      }));
      queueRef.current.push({
        key,
        resourceId: resource.resource_id,
        scope,
        generation: generationRef.current,
        forceRefresh: true,
      });
      pump();
    },
    [pump, scope],
  );

  const successfulSnapshots = useMemo(
    () =>
      resources
        .map((resource) => healthById[resourceKey(resource.resource_id)]?.snapshot)
        .filter((snapshot): snapshot is ResourceHealthSnapshot => Boolean(snapshot)),
    [healthById, resources],
  );
  const details = useMemo(
    () =>
      successfulSnapshots.flatMap((snapshot) => snapshot.resources.slice(0, 1)),
    [successfulSnapshots],
  );
  const summary = useMemo(
    () => ({
      total: resources.length,
      critical: details.filter((resource) => resource.status === "critical").length,
      warning: details.filter((resource) => resource.status === "warning").length,
      healthy: details.filter((resource) => resource.status === "healthy").length,
      unknown: details.filter((resource) => resource.status === "unknown").length,
    }),
    [details, resources.length],
  );
  const warnings = useMemo(
    () =>
      Array.from(
        new Set(successfulSnapshots.flatMap((snapshot) => snapshot.warnings)),
      ),
    [successfulSnapshots],
  );
  const unavailableMetrics = useMemo(
    () =>
      Array.from(
        new Set(
          successfulSnapshots.flatMap(
            (snapshot) => snapshot.unavailable_metrics,
          ),
        ),
      ),
    [successfulSnapshots],
  );
  const latestSnapshot = successfulSnapshots.at(-1);
  const evidence = useMemo(
    () =>
      resources.flatMap(
        (resource) =>
          healthById[resourceKey(resource.resource_id)]?.evidence ?? [],
      ),
    [healthById, resources],
  );
  const healthAvailable = details.length > 0;
  const resourceHealthCopilot = buildResourceHealthCopilotContext({
    scope,
    resources: details.map((resource) => ({
      resource_id: resource.resource_id,
      resource_name: resource.resource_name,
      resource_type: resource.resource_type,
      status: resource.status,
      cpu_percent: resource.cpu_percent,
      memory_percent: resource.memory_percent,
      disk_free_percent: resource.disk_free_percent,
      observed_at: resource.observed_at,
      unavailable_metrics: resource.unavailable_metrics ?? [],
      series_point_count: resource.cpu_series?.length ?? 0,
    })),
    loadedCount: details.length,
    totalCount: resources.length,
    summary,
    available: healthAvailable,
    cached:
      successfulSnapshots.length > 0 &&
      successfulSnapshots.every((snapshot) => snapshot.cached),
    observedAt: latestSnapshot?.observed_at,
    freshness: healthAvailable ? "fresh" : "unavailable",
    unavailableMetrics,
    warnings,
    evidence,
  });

  return (
    <div className="page-container operational-page health-workspace">
      <PageHeader
        eyebrow="Resource health"
        title="CPU, disk, and network pressure"
        description="Review Azure Monitor utilization for virtual machines and Container Apps in scope. Each resource loads independently; missing metrics are not evidence of healthy operation."
        metadata={
          <>
            <span>{summary.total} in scope</span>
            <span>{details.length} returned metrics</span>
            <span>{summary.critical} critical</span>
            <span>{summary.warning} warning</span>
            {latestSnapshot ? (
              <span>
                {successfulSnapshots.every((snapshot) => snapshot.cached)
                  ? "Cached"
                  : "Live"}{" "}
                · observed {latestSnapshot.observed_at}
              </span>
            ) : null}
          </>
        }
        actions={
          <div className="page-header-actions-group">
            <CopilotDrawerButton
              onClick={() => setCopilotOpen(true)}
              label="Ask Copilot about resource health"
            />
            <button
              type="button"
              className="button button-secondary"
              onClick={handleRefresh}
              disabled={inventoryLoading || resources.length === 0}
            >
              Refresh now
            </button>
          </div>
        }
      />

      <nav className="section-nav" aria-label="Health sections">
        <a href="#health-resources">Resource utilization</a>
        {!inventoryLoading && !inventoryError && details.length > 0 && <a href="#health-comparison">CPU comparison</a>}
      </nav>

      {unavailableMetrics.length > 0 ? (
        <StatePanel
          title="Some metrics are unavailable"
          message="Memory % and disk free % need either a Log Analytics workspace with classic guest performance counters, or an Azure Monitor Workspace receiving OpenTelemetry host metrics; neither was discovered for this scope."
          tone="partial"
        />
      ) : null}

      <section id="health-resources" aria-labelledby="health-resources-heading">
        <div className="section-header">
          <div>
            <h2 id="health-resources-heading">Resource utilization</h2>
            <p>Review returned metrics and retry individual failures. Resources without metrics remain unassessed.</p>
          </div>
          <span>{details.length} of {resources.length} resources returned metrics</span>
        </div>

      {inventoryLoading ? (
        <StatePanel
          title="Loading compute inventory…"
          message="Resolving the authorized resources in the current scope."
          tone="loading"
        />
      ) : null}

      {!inventoryLoading && inventoryError ? (
        <StatePanel
          title="Resource inventory is unavailable"
          message={inventoryError}
          tone="error"
        />
      ) : null}

      {!inventoryLoading && !inventoryError && resources.length === 0 ? (
        <StatePanel
          title="No compute resources found in scope"
          message="No virtual machines or Container Apps matched the current scope."
          tone="empty"
        />
      ) : null}

      {!inventoryLoading && !inventoryError && resources.length > 0 ? (
        <>
          <div className="metric-grid">
            <MetricCard
              label="Resources in scope"
              value={summary.total}
              detail="In current scope"
            />
            <MetricCard
              label="Critical"
              value={summary.critical}
              detail="CPU ≥ 90%"
              tone={summary.critical > 0 ? "critical" : "default"}
            />
            <MetricCard
              label="Warning"
              value={summary.warning}
              detail="CPU ≥ 70%"
              tone={summary.warning > 0 ? "warning" : "default"}
            />
            <MetricCard
              label="Healthy"
              value={summary.healthy}
              detail="CPU below 70%"
              tone="success"
            />
          </div>

          {warnings.length > 0 ? (
            <div className="health-source-warnings" role="status">
              <h3>Metric coverage warnings</h3>
              <ul>
                {warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="health-resource-grid">
            {resources.map((resource) => (
              <ResourceCard
                key={resourceKey(resource.resource_id)}
                resource={resource}
                health={healthById[resourceKey(resource.resource_id)]}
                onRetry={() => retryResource(resource)}
              />
            ))}
          </div>
        </>
      ) : null}
      </section>

      {!inventoryLoading && !inventoryError && details.length > 0 && (
        <section id="health-comparison" className="card" aria-labelledby="health-comparison-heading">
          <div className="card-header">
            <div>
              <h2 id="health-comparison-heading">CPU comparison</h2>
              <p>Compare returned CPU samples. Unavailable values are not zero. Scroll the chart to see all labels on narrow screens.</p>
            </div>
          </div>
          <div className="card-body">
            <div className="table-scroll health-chart-scroll" tabIndex={0} role="region" aria-label="Scrollable CPU chart">
              <UtilizationBarChart data={details.map((resource) => ({
                id: resource.resource_id,
                label: resource.resource_name,
                value: resource.cpu_percent,
              }))} />
            </div>
          </div>
        </section>
      )}

      <CopilotInsights
        snapshot={resourceHealthCopilot.snapshot}
        requestedScope={resourceHealthCopilot.requestedScope}
        contextLabel="Resource health"
        onOpenCopilot={() => setCopilotOpen(true)}
      />

      <CopilotDrawer
        showPageInsight={false}
        open={copilotOpen}
        onClose={() => setCopilotOpen(false)}
        contextLabel="Resource health"
        requestedScope={resourceHealthCopilot.requestedScope}
        snapshot={resourceHealthCopilot.snapshot}
        starterQuestions={resourceHealthCopilot.starterQuestions}
      />
    </div>
  );
}
