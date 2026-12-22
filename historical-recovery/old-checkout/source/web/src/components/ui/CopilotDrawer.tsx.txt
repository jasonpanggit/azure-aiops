"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CopilotInsights } from "@/components/ui/CopilotInsights";
import { EvidenceBar } from "@/components/ui/EvidenceBar";
import { MarkdownLite } from "@/components/ui/MarkdownLite";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { StructuredData } from "@/components/ui/StructuredData";
import {
  type ThreadContinuityContextValue,
  useOptionalThreadContinuity,
} from "@/lib/copilot/thread-context";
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
import { useScope } from "@/lib/scope-context";
import { canonicalSynthesisCoordinator, copilotApi } from "@/lib/services";
import type { CopilotAnswer, CopilotToolCall } from "@/lib/services";
import { buildCopilotSnapshot } from "@/lib/services";
import {
  investigateCanonical,
  type CanonicalCopilotCitation,
  type CanonicalCopilotResult,
  type CopilotEvidenceSnapshotV2,
} from "@/lib/copilot/page-adapters";
import type { ScopeSelection } from "@/lib/scope";
import { ApiError } from "@/lib/types";
import type { CopilotContextFinding, EvidenceItem } from "@/lib/types";

interface ChatTurn {
  question: string;
  toolCalls?: CopilotToolCall[];
  narration?: CopilotAnswer | null;
  evidence?: EvidenceItem[];
  knowledgeVersion?: string;
  warnings?: string[];
  error?: string;
  findings?: CopilotContextFinding[];
  synthesisMode?: "foundry" | "deterministic" | "unattributed";
  snapshot?: ReturnType<typeof buildCopilotSnapshot> | CopilotEvidenceSnapshotV2;
  policyStatus?: CanonicalCopilotResult["policy_status"];
  fallbackReason?: string;
  uncertainty?: string[];
  coverage?: CanonicalCopilotResult["coverage"];
  citations?: ServerSuppliedCitation[];
  summaryClaims?: string[];
  rejectedBeforeAdmission?: boolean;
}

type ServerSuppliedCitation = CanonicalCopilotCitation & {
  observation_status?: unknown;
};

const TOOL_STATUS_TONE: Record<string, "success" | "warning" | "critical" | "info"> = {
  ok: "success",
  empty: "info",
  unavailable: "warning",
  denied: "critical",
};

/** A starter question that may bypass the planner with a known tool + arguments,
 * so the drawer's first turn is deterministically grounded in the record the
 * caller opened it from (e.g. this exact CVE id) rather than left to a
 * keyword-based guess. */
export interface CopilotStarterQuestion {
  label: string;
  specialistId?: string;
  tool?: string;
  toolArguments?: Record<string, unknown>;
}

export interface CopilotDrawerProps {
  open: boolean;
  onClose: () => void;
  /** Short label shown in the drawer header, e.g. "CVE-2024-12345". */
  contextLabel?: string;
  /** Context-aware starter questions, optionally pre-bound to a known tool. */
  starterQuestions: CopilotStarterQuestion[];
  /** Exact bounded state rendered by the calling page. */
  snapshot?: ReturnType<typeof buildCopilotSnapshot> | CopilotEvidenceSnapshotV2;
  /** Scope observed by the page; the server independently reauthorizes it. */
  requestedScope?: ScopeSelection;
  /** Disable when the page owns an explicit insight panel and its placement. */
  showPageInsight?: boolean;
}

/**
 * Slide-in Operations Copilot panel usable from any page. Unlike the
 * standalone `/copilot` page, this keeps the caller's page visible so an
 * operator can ask about the exact record they are looking at (a CVE, a
 * service, a change) without losing their place. Starter questions can pin a
 * known governed tool (e.g. `cve_detail`) so the first answer is grounded in
 * that specific record and its ontology-derived dependencies rather than a
 * generic keyword search.
 */
const MIN_WIDTH = 420;
const MAX_WIDTH = 1100;
const WIDE_WIDTH = 760;
const THREAD_RESET_MESSAGE = "This investigation is no longer available. Start a new investigation to continue.";
const INERT_THREAD_CONTINUITY: ThreadContinuityContextValue = {
  thread: null,
  requiresServerRevalidation: false,
  resetReason: null,
  generation: 0,
  isGenerationCurrent: () => true,
  acceptServerState: () => true,
  resetContinuity: () => undefined,
};

function uniqueWarnings(...groups: Array<string[] | undefined>): string[] {
  return Array.from(new Set(
    groups
      .flatMap((group) => group ?? [])
      .map((warning) => warning.trim())
      .filter(Boolean),
  ));
}

function stableJson(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map(stableJson).sort().join(",")}]`;
  }
  if (value && typeof value === "object") {
    return `{${Object.entries(value)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, item]) => `${JSON.stringify(key)}:${stableJson(item)}`)
      .join(",")}}`;
  }
  return JSON.stringify(value);
}

function isCanonicalSnapshot(
  snapshot: CopilotDrawerProps["snapshot"],
): snapshot is CopilotEvidenceSnapshotV2 {
  return snapshot?.version === "2";
}

function serverEvidenceState(observationStatus: unknown): {
  label: string;
  tone: "success" | "warning" | "info";
} | null {
  if (typeof observationStatus !== "string") return null;
  switch (observationStatus.trim().toLowerCase()) {
    case "historical":
    case "historical_scope_restricted":
      return { label: "Historical evidence", tone: "warning" };
    case "revalidated":
    case "rechecked":
      return { label: "Revalidated evidence", tone: "success" };
    case "current":
      return { label: "Current evidence", tone: "info" };
    default:
      return null;
  }
}

function ServerEvidenceStateBadge({
  observationStatus,
}: {
  observationStatus: unknown;
}) {
  const state = serverEvidenceState(observationStatus);
  return state
    ? <StatusBadge label={state.label} tone={state.tone} compact />
    : null;
}

function overviewTurn(
  result: CanonicalCopilotResult,
  evidence: EvidenceItem[],
  warnings: string[],
  snapshot: CopilotEvidenceSnapshotV2,
  historical = false,
): ChatTurn {
  const claims = result.synthesis?.claims ?? [];
  const text = claims.map((claim) => claim.summary.trim()).filter(Boolean).join(" ");
  const synthesized = result.synthesis?.status === "synthesized" && Boolean(text);
  const coordinator = canonicalSynthesisCoordinator(result.synthesis);
  return {
    question: result.question ?? "",
    toolCalls: result.tool_results.map((call) => ({
      tool: call.tool,
      arguments: {},
      status: call.status === "partial" ? "unavailable" : call.status,
      data: call.data,
      evidence: [],
      warning: call.warning,
    })),
    narration: synthesized ? {
      text,
      agent_name: coordinator?.name ?? "Executive synthesis",
      model: coordinator?.model ?? "Canonical",
      grounded: true,
    } : null,
    summaryClaims: synthesized ? [] : claims.map((claim) => claim.summary.trim()).filter(Boolean),
    synthesisMode: synthesized ? (coordinator ? "foundry" : undefined) : "deterministic",
    evidence,
    warnings: uniqueWarnings(warnings, historical ? ["Recovered historical evidence; it has not been rechecked."] : []),
    policyStatus: result.policy_status,
    fallbackReason: result.fallback_reason,
    uncertainty: result.uncertainty,
    citations: result.citations,
    snapshot,
  };
}

export function CopilotDrawer({
  open,
  onClose,
  contextLabel,
  starterQuestions,
  snapshot,
  requestedScope,
  showPageInsight = true,
}: CopilotDrawerProps) {
  const { scope } = useScope();
  const providedThreadContinuity = useOptionalThreadContinuity();
  const threadContinuity = providedThreadContinuity ?? INERT_THREAD_CONTINUITY;
  const effectiveRequestedScope = requestedScope ?? scope;
  const canonicalSnapshot = isCanonicalSnapshot(snapshot) ? snapshot : null;
  const overview = canonicalSnapshot?.page_kind === "resource"
    && canonicalSnapshot.page_id === "operations-overview";
  const recovery = usePendingOverviewRequest(overview);
  const [localOverviewThread, setLocalOverviewThread] = useState<{
    threadId: string;
    threadRevision: number;
  } | null>(null);
  const contextFingerprint = stableJson({
    scope: effectiveRequestedScope,
    snapshot: snapshot ?? null,
  });
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [transcriptFingerprint, setTranscriptFingerprint] = useState(contextFingerprint);
  const [loading, setLoading] = useState(false);
  const [stage, setStage] = useState<"idle" | "loading" | "partial" | "fallback" | "error">("idle");
  const [lastSnapshot, setLastSnapshot] = useState<CopilotDrawerProps["snapshot"] | null>(null);
  const [lastQuestion, setLastQuestion] = useState("");
  const [width, setWidth] = useState(MIN_WIDTH);
  const [insightHost, setInsightHost] = useState<Element | null>(null);
  const sessionId = useRef(`drawer-${Math.random().toString(36).slice(2)}-${Date.now()}`);
  const contextFingerprintRef = useRef(contextFingerprint);
  const requestGeneration = useRef(0);
  const requestInFlight = useRef(false);
  const activeRequestFingerprint = useRef<string | null>(null);
  const liveContinuityGeneration = useRef(threadContinuity.generation);
  const appliedContinuityGeneration = useRef(threadContinuity.generation);
  const panelRef = useRef<HTMLDivElement>(null);
  const resizing = useRef(false);
  if (liveContinuityGeneration.current !== threadContinuity.generation) {
    liveContinuityGeneration.current = threadContinuity.generation;
  }

  useEffect(() => {
    setInsightHost(document.querySelector("[data-copilot-insights-slot]"));
  }, []);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    if (open) {
      document.addEventListener("keydown", onKeyDown);
      panelRef.current?.focus();
    }
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => () => {
    requestGeneration.current += 1;
    requestInFlight.current = false;
    activeRequestFingerprint.current = null;
  }, []);

  useEffect(() => {
    function onPointerMove(event: PointerEvent) {
      if (!resizing.current) return;
      const next = Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, window.innerWidth - event.clientX));
      setWidth(next);
    }
    function onPointerUp() {
      resizing.current = false;
    }
    document.addEventListener("pointermove", onPointerMove);
    document.addEventListener("pointerup", onPointerUp);
    return () => {
      document.removeEventListener("pointermove", onPointerMove);
      document.removeEventListener("pointerup", onPointerUp);
    };
  }, []);

  useEffect(() => {
    if (contextFingerprintRef.current === contextFingerprint) return;
    requestGeneration.current += 1;
    contextFingerprintRef.current = contextFingerprint;
    requestInFlight.current = false;
    activeRequestFingerprint.current = null;
    setTurns([]);
    setTranscriptFingerprint(contextFingerprint);
    setQuestion("");
    setLastSnapshot(null);
    setLastQuestion("");
    setLoading(false);
    setStage("idle");
  }, [contextFingerprint]);

  useEffect(() => {
    if (
      appliedContinuityGeneration.current
      === threadContinuity.generation
    ) {
      return;
    }
    appliedContinuityGeneration.current = threadContinuity.generation;
    requestGeneration.current += 1;
    requestInFlight.current = false;
    activeRequestFingerprint.current = null;
    setTurns([]);
    setTranscriptFingerprint(contextFingerprint);
    setQuestion("");
    setLastSnapshot(null);
    setLastQuestion("");
    setLoading(false);
    setStage("idle");
  }, [contextFingerprint, threadContinuity.generation]);

  async function ask(
    value: string,
    tool?: string,
    toolArguments?: Record<string, unknown>,
    specialistId?: string,
  ) {
    const nextQuestion = value.trim();
    if (!nextQuestion || requestInFlight.current) return;
    requestInFlight.current = true;
    setQuestion("");
    setLoading(true);
    setStage("loading");
    setTranscriptFingerprint(contextFingerprint);
    const submittedContextFingerprint = contextFingerprint;
    const submittedGeneration = requestGeneration.current;
    const submittedContinuityGeneration = liveContinuityGeneration.current;
    activeRequestFingerprint.current = submittedContextFingerprint;
    const requestIsCurrent = () => (
      requestGeneration.current === submittedGeneration
      && contextFingerprintRef.current === submittedContextFingerprint
      && liveContinuityGeneration.current === submittedContinuityGeneration
      && threadContinuity.isGenerationCurrent(submittedContinuityGeneration)
    );
    setLastQuestion(nextQuestion);
    let pending: PendingOverviewRequest | null = null;
    try {
      if (canonicalSnapshot) {
        setLastSnapshot(canonicalSnapshot);
        const currentThread = overview && !providedThreadContinuity
          ? localOverviewThread
          : threadContinuity.thread;
        pending = overview
          ? beginOverviewRequest(effectiveRequestedScope, "drawer", currentThread)
          : null;
        const envelope = await investigateCanonical(
            {
              contract_version: "1",
              question: nextQuestion,
              requested_scope: effectiveRequestedScope,
              snapshot: canonicalSnapshot,
              ...(currentThread
                ? {
                    thread_id: currentThread.threadId,
                    ...(overview
                      ? { expected_thread_revision: currentThread.threadRevision }
                      : {}),
                  }
                : {}),
              ...(pending ? { request_key: pending.requestKey } : {}),
              ...(!overview && specialistId && tool
                ? {
                    hint: {
                      specialist_id: specialistId,
                      tool,
                      arguments: toolArguments ?? {},
                    },
                  }
                : {}),
            },
            effectiveRequestedScope,
          );
        if (!requestIsCurrent()) return;
        const result = envelope.data;
        if (pending) verifyOverviewResult(result, pending);
        if (!threadContinuity.acceptServerState(
          {
            threadId: result.thread_id,
            threadRevision: result.thread_revision,
          },
          submittedContinuityGeneration,
          pending ? currentThread : undefined,
        )) {
          if (pending) throw new Error("The active conversation changed. Its continuity was not replaced.");
          return;
        }
        if (pending) {
          if (!providedThreadContinuity) {
            setLocalOverviewThread({
              threadId: result.thread_id,
              threadRevision: result.thread_revision,
            });
          }
          finishOverviewRequest(pending, result);
          setTurns((current) => [
            ...current,
            overviewTurn(result, envelope.evidence ?? [], envelope.warnings ?? [], canonicalSnapshot),
          ]);
          setStage(result.status === "partial" ? "partial" : "idle");
          return;
        }
        setTurns((current) => [
          ...current,
          {
            question: nextQuestion,
            toolCalls: result.tool_results.map((call) => ({
              tool: call.tool,
              arguments: {},
              status: call.status === "partial" ? "unavailable" : call.status,
              data: call.data,
              evidence: [],
              warning: call.warning,
            })),
            evidence: envelope.evidence ?? [],
            knowledgeVersion: envelope.knowledge_version,
            warnings: uniqueWarnings(envelope.warnings),
            policyStatus: result.policy_status,
            fallbackReason: result.fallback_reason,
            uncertainty: result.uncertainty,
            coverage: result.coverage,
            citations: result.citations,
            snapshot: canonicalSnapshot,
          },
        ]);
        setStage(result.policy_status === "fallback" ? "fallback" : result.status === "partial" ? "partial" : "idle");
        return;
      }
      const legacySnapshot = snapshot?.version === "1" ? snapshot : undefined;
      const submittedSnapshot = legacySnapshot
        ? { ...legacySnapshot, question: nextQuestion }
        : buildCopilotSnapshot({ pageKind: "resource", pageId: "legacy-drawer", scope, question: nextQuestion });
      setLastSnapshot(submittedSnapshot);
      const envelope = legacySnapshot
        ? await copilotApi.investigateContext(submittedSnapshot)
        : await copilotApi.investigate(nextQuestion, scope, { sessionId: sessionId.current, tool, toolArguments });
      if (!requestIsCurrent()) return;
      const result = envelope.data as typeof envelope.data & {
        answer?: CopilotAnswer | null;
        synthesis?: {
          mode?: "foundry" | "deterministic" | "unattributed";
          narration?: string;
          warning?: string;
        } | null;
        synthesis_mode?: "foundry" | "deterministic" | "unattributed";
        synthesis_agent?: string;
        findings?: CopilotContextFinding[];
        stages?: string[];
      };
      const contextualNarration = result.synthesis?.narration?.trim()
        ? {
            text: result.synthesis.narration,
            agent_name: result.synthesis_agent || (
              result.synthesis.mode === "foundry" ? "Foundry specialist"
                : result.synthesis.mode === "unattributed" ? "Unattributed" : "deterministic"
            ),
            model: result.synthesis.mode === "foundry" ? "Foundry"
              : result.synthesis.mode === "unattributed" ? "Unattributed" : "Deterministic",
            grounded: true,
          }
        : null;
      const narration = result.answer ?? contextualNarration;
      const synthesisMode = result.synthesis_mode ?? result.synthesis?.mode;
      setTurns((current) => [
        ...current,
        {
          question: nextQuestion,
          toolCalls: envelope.data.tool_calls,
          narration,
          evidence: envelope.evidence ?? [],
          knowledgeVersion: envelope.knowledge_version,
          warnings: uniqueWarnings(envelope.warnings, result.warnings),
          findings: narration ? undefined : result.findings,
          synthesisMode,
          snapshot: submittedSnapshot,
        },
      ]);
      setStage(synthesisMode === "deterministic" ? "fallback" : result.findings?.some((finding) => finding.status !== "verified") ? "partial" : "idle");
    } catch (reason) {
      const rejectedBeforeAdmission = pending !== null
        && clearRejectedOverviewRequest(pending, reason);
      if (!requestIsCurrent()) return;
      const isThreadReset = (
        canonicalSnapshot
        && !overview
        && reason instanceof ApiError
        && reason.status === 404
        && reason.code === "not_found"
        && reason.details?.field === "thread_id"
      );
      if (isThreadReset) {
        threadContinuity.resetContinuity("not_found");
        if (providedThreadContinuity) return;
      }
      setTurns((current) => [
        ...current,
        {
          question: nextQuestion,
          error: isThreadReset
            ? THREAD_RESET_MESSAGE
            : reason instanceof Error
              ? reason.message
              : "Copilot could not answer this request.",
          rejectedBeforeAdmission,
        },
      ]);
      setStage("error");
    } finally {
      if (requestIsCurrent()) {
        requestInFlight.current = false;
        activeRequestFingerprint.current = null;
        setLoading(false);
      }
    }
  }

  async function inspectPending() {
    const pending = recovery.pending;
    if (
      !overview
      || !canonicalSnapshot
      || !pending
      || pending.surface !== "drawer"
      || !sameOverviewScope(pending.scope, effectiveRequestedScope)
      || requestInFlight.current
    ) return;
    requestInFlight.current = true;
    const generation = requestGeneration.current;
    const continuityGeneration = liveContinuityGeneration.current;
    const fingerprint = contextFingerprint;
    const currentThread = providedThreadContinuity
      ? threadContinuity.thread
      : localOverviewThread;
    const requestIsCurrent = () => (
      requestGeneration.current === generation
      && contextFingerprintRef.current === fingerprint
      && liveContinuityGeneration.current === continuityGeneration
      && threadContinuity.isGenerationCurrent(continuityGeneration)
    );
    activeRequestFingerprint.current = fingerprint;
    setTranscriptFingerprint(fingerprint);
    setLoading(true);
    setStage("loading");
    try {
      const turn = await recoverOverviewRequest(pending);
      if (!requestIsCurrent()) return;
      if (!turn) {
        setTurns((current) => [...current, {
          question: "Inspect previous request",
          error: "The outcome remains unconfirmed. History inspection is bounded; no replacement request was sent.",
        }]);
        setStage("error");
        return;
      }
      if (turn.status === "rejected_before_admission") {
        finishRejectedOverviewRequest(pending, turn);
        setTurns((current) => [...current, {
          question: "Inspect previous request",
          error: "The server confirmed that this request was rejected before admission.",
          rejectedBeforeAdmission: true,
        }]);
        setStage("error");
        return;
      }
      if (currentThread && (
        currentThread.threadId !== turn.thread_id
        || (
          currentThread.threadRevision !== pending.expectedRevision
          && currentThread.threadRevision !== turn.thread_revision
        )
      )) {
        throw new Error("The active conversation changed. Its continuity was not replaced.");
      }
      if (!threadContinuity.acceptServerState(
        { threadId: turn.thread_id, threadRevision: turn.thread_revision },
        continuityGeneration,
        currentThread,
      )) {
        throw new Error("The active conversation changed. Its continuity was not replaced.");
      }
      if (!providedThreadContinuity) {
        setLocalOverviewThread({ threadId: turn.thread_id, threadRevision: turn.thread_revision });
      }
      finishOverviewRequest(pending, turn);
      const evidence = turn.tool_results
        .flatMap((call) => call.evidence)
        .filter((item): item is EvidenceItem => (
          item !== null && typeof item === "object" && "source_engine" in item
        ));
      setTurns((current) => [
        ...current,
        overviewTurn(turn, evidence, [], canonicalSnapshot, true),
      ]);
      setStage("partial");
    } catch (reason) {
      if (requestIsCurrent()) {
        setTurns((current) => [...current, {
          question: "Inspect previous request",
          error: reason instanceof Error ? reason.message : "Request recovery is unavailable.",
        }]);
        setStage("error");
      }
    } finally {
      if (requestIsCurrent()) {
        requestInFlight.current = false;
        activeRequestFingerprint.current = null;
        setLoading(false);
      }
    }
  }

  const continuityIsCurrent = appliedContinuityGeneration.current === threadContinuity.generation;
  const visibleTurns = transcriptFingerprint === contextFingerprint && continuityIsCurrent ? turns : [];
  const visibleLoading = loading
    && continuityIsCurrent
    && activeRequestFingerprint.current === contextFingerprint;
  const visibleStage = transcriptFingerprint === contextFingerprint && continuityIsCurrent ? stage : "idle";
  const overviewBlocked = Boolean(overview && (recovery.pending || recovery.error));

  return (
    <>
      {showPageInsight
        && insightHost
        && snapshot
        && snapshot.page_kind !== "network"
        && createPortal(
          <CopilotInsights
            snapshot={snapshot}
            requestedScope={effectiveRequestedScope}
            contextLabel={contextLabel}
          />,
          insightHost,
        )}
      {open && (
        <>
          <button className="copilot-drawer-backdrop" aria-label="Close Operations Copilot" onClick={onClose} />
          <aside
            className="copilot-drawer"
            role="dialog"
            aria-label="Operations Copilot"
            aria-modal="false"
            ref={panelRef}
            tabIndex={-1}
            style={{ width }}
          >
        <div
          className="copilot-drawer-resize-handle"
          onPointerDown={(event) => {
            event.preventDefault();
            resizing.current = true;
          }}
          title="Drag to resize"
        />
        <div className="copilot-drawer-header">
          <div className="copilot-drawer-title">
            <span className="copilot-mark">AI</span>
            <div>
              <h2>Operations Copilot</h2>
              {contextLabel && <p>{contextLabel}</p>}
            </div>
          </div>
          <div className="copilot-drawer-header-actions">
            <button
              type="button"
              className="copilot-drawer-expand"
              aria-label={width > MIN_WIDTH + 40 ? "Narrow panel" : "Widen panel"}
              title={width > MIN_WIDTH + 40 ? "Narrow panel" : "Widen panel"}
              onClick={() => setWidth((current) => (current > MIN_WIDTH + 40 ? MIN_WIDTH : WIDE_WIDTH))}
            >
              {width > MIN_WIDTH + 40 ? "⤡" : "⤢"}
            </button>
            <button type="button" className="copilot-drawer-close" aria-label="Close" onClick={onClose}>
              ×
            </button>
          </div>
        </div>

        <div className="copilot-drawer-body">
          {visibleTurns.length === 0 && (
            <div className="copilot-drawer-welcome">
              <p>Ask about this view. Answers stay scoped, grounded, and reviewable.</p>
              <div className="copilot-prompts">
                {starterQuestions.map((prompt) => (
                  <button
                    type="button"
                    key={prompt.label}
                    onClick={() => ask(prompt.label, prompt.tool, prompt.toolArguments, prompt.specialistId)}
                    disabled={visibleLoading || overviewBlocked}
                  >
                    {prompt.label}
                    <span>→</span>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="copilot-live-status" role="status" aria-live="polite">
            {visibleLoading && "Gathering the visible page evidence and checking governed sources…"}
            {!visibleLoading && visibleStage === "fallback" && "Deterministic evidence is available; Foundry narration was not produced."}
            {!visibleLoading && visibleStage === "partial" && "Partial evidence: review freshness and source warnings before relying on this result."}
            {!visibleLoading && visibleStage === "error" && (overview
              ? visibleTurns[visibleTurns.length - 1]?.rejectedBeforeAdmission
                ? "The request was rejected before admission. No provider work was dispatched."
                : "The request outcome may be unconfirmed. Inspect it before starting another."
              : "The request failed. Retry the same bounded page snapshot.")}
          </div>
          {overview && (recovery.pending || recovery.error) && (
            <div className="copilot-fallback-note" role="alert">
              <p>{recovery.error || (recovery.pending?.surface === "drawer"
                ? "A previous request is unresolved. Inspect its outcome before sending another."
                : "An overview insight request is unresolved. Inspect it on the insight card.")}</p>
              {recovery.pending?.surface === "drawer" && (
                sameOverviewScope(recovery.pending.scope, effectiveRequestedScope)
                  ? <button type="button" onClick={inspectPending} disabled={visibleLoading}>Inspect request outcome</button>
                  : <p>Return to the original scope to inspect the request.</p>
              )}
            </div>
          )}
          {providedThreadContinuity?.resetReason === "not_found" && (
            <p className="copilot-fallback-note" role="alert">
              {THREAD_RESET_MESSAGE}
            </p>
          )}
          {visibleTurns.map((turn, index) => (
            <div className="copilot-turn" key={`${turn.question}-${index}`}>
              <div className="copilot-question"><span>You</span><p>{turn.question}</p></div>
              <div className={`copilot-answer${turn.error ? " copilot-answer-error" : ""}`}>
                <div className="copilot-answer-label">
                  <span className="copilot-mark">AI</span>
                  <strong>Copilot</strong>
                  {turn.narration && <StatusBadge label={turn.narration.model || turn.narration.agent_name} tone="success" compact />}
                </div>
                {turn.error ? (
                  <p>{turn.error}</p>
                ) : (
                  <>
                    {turn.narration && (
                      <>
                        {turn.synthesisMode === "foundry" && <p className="copilot-synthesis-mode">Narrated by {turn.narration.agent_name}.</p>}
                        <MarkdownLite text={turn.narration.text} />
                      </>
                    )}
                    {!turn.narration && turn.toolCalls?.some((call) => call.status === "ok") && (
                      <p className="copilot-fallback-note">
                        {turn.policyStatus
                          ? "Showing governed results directly because optional narration is unavailable."
                          : "Showing governed tool results directly because narration is unavailable."}
                      </p>
                    )}
                    {turn.coverage && (
                      <div className="copilot-coverage" aria-label="Investigation coverage">
                        <strong>{turn.coverage.visible_count} of {turn.coverage.total_count} visible records</strong>
                        <span>{turn.coverage.complete ? "Complete visible coverage" : "Partial visible coverage"}</span>
                      </div>
                    )}
                    {turn.uncertainty?.length ? (
                      <div className="copilot-uncertainty" aria-label="Investigation uncertainty">
                        <strong>Uncertainty</strong>
                        <ul>
                          {turn.uncertainty.map((item) => <li key={item}>{item}</li>)}
                        </ul>
                      </div>
                    ) : null}
                    {turn.summaryClaims?.length ? (
                      <div className="copilot-findings" aria-label="Scoped overview findings">
                        {turn.summaryClaims.map((claim) => <p key={claim}>{claim}</p>)}
                      </div>
                    ) : null}
                    {turn.findings?.length ? (
                      <div className="copilot-findings" aria-label="Context findings">
                        {turn.findings.map((finding) => (
                          <article className={`copilot-finding copilot-finding-${finding.status}`} key={finding.finding_id}>
                            <strong>{finding.status === "verified" ? "Verified finding" : finding.status === "hypothesis" ? "Hypothesis" : "Evidence status"}</strong>
                            <p>{finding.summary}</p>
                            <small>Check {finding.check_id} · Evidence: {finding.evidence_refs.join(", ") || "not named"} · {finding.next_check}</small>
                          </article>
                        ))}
                      </div>
                    ) : turn.toolCalls?.length ? (
                      <div className="copilot-tool-calls">
                        {turn.toolCalls.map((call, callIndex) => (
                          <details className="copilot-tool-call" key={`${call.tool}-${callIndex}`} open={callIndex === 0}>
                            <summary>
                              <StatusBadge label={call.tool} tone="neutral" compact />
                              <StatusBadge label={call.status} tone={TOOL_STATUS_TONE[call.status] ?? "neutral"} compact />
                            </summary>
                            {call.warning && <p className="copilot-tool-warning">{call.warning}</p>}
                            {call.status === "ok" && call.data != null && (
                              <div className="copilot-tool-result">
                                <StructuredData value={call.data} />
                              </div>
                            )}
                          </details>
                        ))}
                      </div>
                    ) : (
                      !turn.narration && <p>No matching context was found in this scope.</p>
                    )}
                    {turn.citations?.length ? (
                      <div className="copilot-citations" aria-label="Investigation citations">
                        <strong>Citations</strong>
                        <ul>
                          {turn.citations.map((citation) => (
                            <li key={citation.citation_id}>
                              <code>{citation.citation_id}</code>
                              <span>{citation.source}</span>
                              <ServerEvidenceStateBadge
                                observationStatus={citation.observation_status}
                              />
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                  </>
                )}
                {!turn.error && (
                  <EvidenceBar evidence={turn.evidence} knowledgeVersion={turn.knowledgeVersion} warnings={turn.warnings} />
                )}
              </div>
            </div>
          ))}
          {visibleLoading && <div className="copilot-thinking"><span /><span /><span /> Correlating evidence and validating sources</div>}
        </div>

        <div className="copilot-drawer-composer">
          <textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            disabled={visibleLoading || overviewBlocked}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !visibleLoading && !overviewBlocked) {
                event.preventDefault();
                ask(question);
              }
            }}
            placeholder="Ask about this record's impact, ownership, or recommended action"
            rows={2}
          />
          <button type="button" className="button button-ai" onClick={() => ask(question)} disabled={visibleLoading || overviewBlocked || !question.trim()}>
            Send
          </button>
          {!overview && visibleStage === "error" && lastSnapshot && (
            <button type="button" className="button button-ai" onClick={() => ask(lastQuestion)} disabled={visibleLoading}>
              Retry
            </button>
          )}
        </div>
          </aside>
        </>
      )}
    </>
  );
}
