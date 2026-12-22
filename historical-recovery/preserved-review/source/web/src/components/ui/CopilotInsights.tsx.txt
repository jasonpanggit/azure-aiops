"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MarkdownLite } from "@/components/ui/MarkdownLite";
import { StatusBadge } from "@/components/ui/StatusBadge";
import {
  type CopilotEvidenceSnapshotV2 as AdapterCopilotEvidenceSnapshotV2,
} from "@/lib/copilot/page-adapters";
import {
  beginOverviewRequest,
  clearRejectedOverviewRequest,
  finishRejectedOverviewRequest,
  finishOverviewRequest,
  recoverOverviewRequest,
  sameOverviewScope,
  usePendingOverviewRequest,
  verifyOverviewResult,
  type PendingOverviewRequest,
} from "@/lib/copilot/overview-recovery";
import { useOptionalThreadContinuity } from "@/lib/copilot/thread-context";
import type { ScopeSelection } from "@/lib/scope";
import {
  buildCopilotSnapshot,
  canonicalSynthesisCoordinator,
  copilotApi,
  investigatePageInsight,
} from "@/lib/services";
import type {
  CanonicalCopilotResult,
  CanonicalInvestigationSemantics,
  CopilotEvidenceSnapshotV2,
  CopilotPageSnapshot,
} from "@/lib/types";

export type CopilotInsightSnapshot =
  | ReturnType<typeof buildCopilotSnapshot>
  | AdapterCopilotEvidenceSnapshotV2;

interface InsightState {
  narration: string;
  fallbackFindings: string[];
  warning: string;
  grounded: boolean;
}

function humanizeToolName(tool: string): string {
  return tool
    .split("_")
    .filter(Boolean)
    .map((part) => `${part.slice(0, 1).toUpperCase()}${part.slice(1)}`)
    .join(" ");
}

function summarizeToolEvidence(
  tool: string,
  data: unknown,
): string {
  if (data && typeof data === "object" && !Array.isArray(data)) {
    const record = data as Record<string, unknown>;
    for (const key of [
      "summary",
      "finding",
      "issue",
      "recommendation",
      "description",
    ]) {
      const value = record[key];
      if (typeof value === "string" && value.trim()) return value.trim();
    }
    for (const key of ["total_count", "total", "count"]) {
      const value = record[key];
      if (typeof value === "number") {
        return `${humanizeToolName(tool)} returned ${value.toLocaleString()} governed records.`;
      }
    }
  }
  return `${humanizeToolName(tool)} returned governed evidence for this view.`;
}

export interface CopilotInsightsProps {
  snapshot: CopilotInsightSnapshot;
  requestedScope?: ScopeSelection;
  contextLabel?: string;
  question?: string;
  focusCopy?: string;
  onOpenCopilot?: () => void;
  /** Wait until the page has finished its initial overview reads. */
  ready?: boolean;
}

function defaultInsightQuestion(contextLabel?: string): string {
  const context = contextLabel?.trim() || "this operational view";
  return (
    `Give me a concise executive insight for ${context}. Identify the most important ` +
    "current finding, the evidence uncertainty, and the next operator check in 2-4 " +
    "sentences. Use only the supplied evidence."
  );
}

function isCanonicalSnapshot(
  snapshot: CopilotInsightSnapshot,
): snapshot is CopilotEvidenceSnapshotV2 {
  return snapshot.version === "2"
    && "selected_entities" in snapshot
    && "material_claims" in snapshot;
}

async function investigateInsight(
  snapshot: CopilotInsightSnapshot,
  question: string,
  requestedScope: ScopeSelection,
  pending: PendingOverviewRequest | null,
): Promise<{ insight: InsightState; result?: CanonicalCopilotResult }> {
  if (isCanonicalSnapshot(snapshot)) {
    const envelope = await investigatePageInsight(
      {
        contract_version: "1",
        question,
        requested_scope: requestedScope,
        snapshot,
        ...(pending ? { request_key: pending.requestKey } : {}),
      },
      requestedScope,
    );
    const result = envelope.data as CanonicalCopilotResult
      & CanonicalInvestigationSemantics;
    if (pending) verifyOverviewResult(result, pending);
    return { insight: interpretCanonicalInsight(result), result };
  }
  if (snapshot.version === "2") {
    return { insight: {
      narration: "",
      fallbackFindings: [],
      warning: "This page snapshot is awaiting canonical evidence.",
      grounded: false,
    } };
  }

  const envelope = await copilotApi.investigateContext({
    ...(snapshot as CopilotPageSnapshot),
    question,
  });
  const result = envelope.data;
  const narration = result.synthesis?.narration?.trim()
    || result.synthesis?.text?.trim()
    || "";
  return { insight: {
    narration,
    fallbackFindings: narration
      ? []
      : (result.findings ?? [])
        .map((finding) => finding.summary?.trim())
        .filter((summary): summary is string => Boolean(summary))
        .slice(0, 3),
    warning: result.warnings?.[0]
      || result.synthesis?.warning?.trim()
      || "",
    grounded: Boolean(narration && result.synthesis_mode === "foundry"),
  } };
}

function interpretCanonicalInsight(result: CanonicalCopilotResult): InsightState {
  const claims = result.synthesis?.claims ?? [];
  const synthesized = result.synthesis?.status === "synthesized";
  const grounded = synthesized && Boolean(canonicalSynthesisCoordinator(result.synthesis));
  const warnings = [
    result.synthesis?.warning?.trim() ?? "",
    ...(result.uncertainty ?? []).map((item) => item.trim()),
  ].filter(Boolean);
  const toolFallback = result.tool_results
    .filter((toolResult) => toolResult.status === "ok")
    .map((toolResult) => summarizeToolEvidence(toolResult.tool, toolResult.data))
    .slice(0, 3);
  return {
    narration: synthesized
      ? claims.map((claim) => claim.summary.trim()).filter(Boolean).join(" ")
      : "",
    fallbackFindings: synthesized
      ? []
      : [
        ...claims.map((claim) => claim.summary.trim()).filter(Boolean),
        ...toolFallback,
      ].slice(0, 3),
    warning: Array.from(new Set(warnings)).join(" ")
      || (result.fallback_reason
        ? `Operations Copilot fallback: ${result.fallback_reason}.`
        : ""),
    grounded,
  };
}

/** Grounded Operations Copilot insight for one page's bounded evidence snapshot. */
export function CopilotInsights({
  snapshot,
  requestedScope = {},
  contextLabel,
  question: questionOverride,
  focusCopy,
  onOpenCopilot,
  ready = true,
}: CopilotInsightsProps) {
  const [result, setResult] = useState<InsightState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshGeneration, setRefreshGeneration] = useState(0);
  const requestGeneration = useRef(0);
  const threadContinuity = useOptionalThreadContinuity();
  const overview = snapshot?.version === "2"
    && snapshot.page_kind === "resource"
    && snapshot.page_id === "operations-overview";
  const continuityGeneration = overview ? threadContinuity?.generation ?? 0 : 0;
  const isContinuityCurrent = overview ? threadContinuity?.isGenerationCurrent : undefined;
  const appliedContinuityGeneration = useRef(continuityGeneration);
  const dispatchAllowed = useRef(true);
  const resultContext = useRef("");
  const recovery = usePendingOverviewRequest(overview);
  const question = useMemo(
    () => questionOverride || defaultInsightQuestion(contextLabel),
    [contextLabel, questionOverride],
  );
  const snapshotJson = useMemo(() => JSON.stringify(snapshot), [snapshot]);
  const scopeJson = useMemo(
    () => JSON.stringify(requestedScope),
    [requestedScope],
  );
  const resultContextKey = JSON.stringify([continuityGeneration, scopeJson, snapshotJson]);
  const hasEvidence = useMemo(
    () => overview || (snapshot?.version === "2"
      ? (snapshot.evidence?.length ?? 0) > 0
        || (snapshot.coverage?.total_count ?? 0) > 0
      : (snapshot?.evidence?.length ?? 0) > 0),
    [snapshot, overview],
  );

  const refresh = useCallback(() => {
    dispatchAllowed.current = true;
    setRefreshGeneration((current) => current + 1);
  }, []);

  useEffect(() => {
    const generation = ++requestGeneration.current;
    const requestIsCurrent = () => (
      requestGeneration.current === generation
      && (!isContinuityCurrent || isContinuityCurrent(continuityGeneration))
    );
    if (overview && appliedContinuityGeneration.current !== continuityGeneration) {
      appliedContinuityGeneration.current = continuityGeneration;
      dispatchAllowed.current = false;
    }
    if (overview && !dispatchAllowed.current) {
      setLoading(false);
      setResult(null);
      setError("The session changed. Refresh insights after signing in.");
      return () => { requestGeneration.current += 1; };
    }
    if (!ready) {
      setLoading(true);
      setResult(null);
      setError("");
      return () => { requestGeneration.current += 1; };
    }
    if (!hasEvidence) {
      setResult({
        narration: "",
        fallbackFindings: [],
        warning: "No page evidence is available for a grounded insight yet.",
        grounded: false,
      });
      setLoading(false);
      setError("");
      return () => {
        requestGeneration.current += 1;
      };
    }
    const submitted = JSON.parse(snapshotJson) as CopilotInsightSnapshot;
    const scope = JSON.parse(scopeJson) as ScopeSelection;
    setLoading(true);
    setError("");
    const dispatch = () => {
      let pending: PendingOverviewRequest | null = null;
      try {
        if (overview) pending = beginOverviewRequest(scope, "insight");
      } catch (reason) {
        setResult(null);
        setError(reason instanceof Error ? reason.message : "Request recovery is unavailable.");
        setLoading(false);
        return;
      }
      investigateInsight(submitted, question, scope, pending)
        .then(({ insight, result: submittedResult }) => {
          if (!requestIsCurrent()) return;
          if (pending && submittedResult) finishOverviewRequest(pending, submittedResult);
          resultContext.current = resultContextKey;
          setResult(insight);
        })
        .catch((reason: unknown) => {
          if (pending) clearRejectedOverviewRequest(pending, reason);
          if (!requestIsCurrent()) return;
          setResult(null);
          setError(
            reason instanceof Error
              ? reason.message
              : "Operations Copilot insights are unavailable.",
          );
        })
        .finally(() => {
          if (requestIsCurrent()) setLoading(false);
        });
    };
    const timer = overview ? window.setTimeout(dispatch, 0) : null;
    if (timer === null) dispatch();
    return () => {
      requestGeneration.current += 1;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [
    continuityGeneration, hasEvidence, isContinuityCurrent, overview, question,
    ready, refreshGeneration, resultContextKey, scopeJson, snapshotJson,
  ]);

  async function inspectPending() {
    const pending = recovery.pending;
    if (!pending || pending.surface !== "insight" || !sameOverviewScope(pending.scope, requestedScope)) return;
    const generation = requestGeneration.current;
    const requestIsCurrent = () => (
      requestGeneration.current === generation
      && (!isContinuityCurrent || isContinuityCurrent(continuityGeneration))
    );
    setLoading(true);
    setError("");
    try {
      const turn = await recoverOverviewRequest(pending);
      if (!requestIsCurrent()) return;
      if (!turn) {
        setError("The outcome remains unconfirmed. No replacement request was sent.");
        return;
      }
      if (turn.status === "rejected_before_admission") {
        finishRejectedOverviewRequest(pending, turn);
        setResult(null);
        setError("The request was rejected before admission. No provider work was dispatched.");
        return;
      }
      finishOverviewRequest(pending, turn);
      const historical = interpretCanonicalInsight(turn);
      resultContext.current = resultContextKey;
      setResult({
        ...historical,
        warning: ["Recovered historical evidence; it has not been rechecked.", historical.warning]
          .filter(Boolean).join(" "),
      });
    } catch (reason) {
      if (requestIsCurrent()) {
        setError(reason instanceof Error ? reason.message : "Request recovery is unavailable.");
      }
    } finally {
      if (requestIsCurrent()) setLoading(false);
    }
  }

  const visibleResult = overview && resultContext.current !== resultContextKey ? null : result;

  return (
    <article
      className="callout copilot-insights"
      aria-live="polite"
      aria-busy={loading}
    >
      <div className="copilot-insights-heading">
        <strong>Operations Copilot insights</strong>
        <span>{focusCopy || `Grounded in ${contextLabel || "the current page"}.`}</span>
      </div>
      {loading ? (
        <p>{!ready ? "Waiting for overview sources…" : overview
          ? "Checking authorized overview sources…"
          : "Analyzing authoritative page evidence…"}</p>
      ) : visibleResult?.narration ? (
        <>
          <StatusBadge
            label={visibleResult.grounded ? "Grounded LLM insight" : "Grounded insight"}
            tone="success"
            compact
          />
          <div className="copilot-insights-narration">
            <MarkdownLite text={visibleResult.narration} />
          </div>
        </>
      ) : visibleResult?.fallbackFindings.length ? (
        <>
          <StatusBadge label="Evidence-only fallback" tone="warning" compact />
          {visibleResult.fallbackFindings.map((finding) => (
            <p key={finding}>{finding}</p>
          ))}
        </>
      ) : (
        <>
          <StatusBadge label="Insight unavailable" tone="warning" compact />
          <p>
            {error
              || visibleResult?.warning
              || "No grounded insight was produced for this scope."}
          </p>
        </>
      )}
      {visibleResult?.warning && (visibleResult.narration || visibleResult.fallbackFindings.length > 0) && <small>{visibleResult.warning}</small>}
      {overview && (recovery.pending || recovery.error) && (
        <div role="alert">
          <p>
            {recovery.error || (recovery.pending?.surface === "insight"
              ? "The previous insight outcome is unconfirmed. Inspect it before refreshing."
              : "A drawer request is unresolved. Inspect it in the Copilot drawer.")}
          </p>
          {recovery.pending?.surface === "insight" && (
            sameOverviewScope(recovery.pending.scope, requestedScope)
              ? <button type="button" onClick={inspectPending} disabled={loading}>Inspect request outcome</button>
              : <p>Return to the original scope to inspect the request.</p>
          )}
          {error && <small>{error}</small>}
        </div>
      )}
      <div className="button-row">
        <button
          type="button"
          className="button button-secondary"
          onClick={refresh}
          disabled={loading || !ready || Boolean(overview && (recovery.pending || recovery.error))}
        >
          Refresh insights
        </button>
        {onOpenCopilot && (
          <button
            type="button"
            className="button button-ai"
            onClick={onOpenCopilot}
          >
            {overview ? "Ask Copilot" : "Ask a follow-up"}
          </button>
        )}
      </div>
    </article>
  );
}
