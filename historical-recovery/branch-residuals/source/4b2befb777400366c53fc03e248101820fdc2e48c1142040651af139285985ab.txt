"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { EvidenceBar } from "@/components/ui/EvidenceBar";
import { MarkdownLite } from "@/components/ui/MarkdownLite";
import { PageHeader } from "@/components/ui/PageHeader";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { StructuredData } from "@/components/ui/StructuredData";
import {
  DataAgentDelegationCheck,
  type DelegationCheckStatus,
} from "@/lib/data-agent-delegation";
import { useScope } from "@/lib/scope-context";
import { scopeToSearchParams } from "@/lib/scope";
import {
  askCanonicalInvestigation,
  toCanonicalInvestigationView,
  ROOT_COPILOT_SESSION,
  SUPPORTED_SEARCH_PHRASES,
} from "@/lib/services";
import type { CanonicalCopilotCitation, EvidenceItem } from "@/lib/types";
import type { CopilotAnswer, CopilotToolCall } from "@/lib/services";
import { useOptionalThreadContinuity } from "@/lib/copilot/thread-context";

interface ChatTurn {
  question: string;
  source?: "fabric";
  scopeKey?: string;
  fabricAnswer?: string;
  toolCalls?: CopilotToolCall[];
  narration?: CopilotAnswer | null;
  evidence?: EvidenceItem[];
  knowledgeVersion?: string;
  warnings?: string[];
  degraded?: boolean;
  degradationNote?: string;
  citations?: CanonicalCopilotCitation[];
  uncertainty?: string[];
  error?: string;
}

interface ActiveDataAgentQuery {
  question: string;
  scopeKey: string;
  controller: AbortController;
  check: DataAgentDelegationCheck;
}

const TOOL_STATUS_TONE: Record<string, "success" | "warning" | "critical" | "info"> = {
  ok: "success",
  empty: "info",
  unavailable: "warning",
  denied: "critical",
};

/** Contextual operational Copilot with a prerender-safe query-context boundary. */
export default function CopilotPage() {
  return (
    <Suspense fallback={<div className="page-container"><div className="state-panel state-loading">Preparing Operations Copilot…</div></div>}>
      <CopilotContent />
    </Suspense>
  );
}

function CopilotContent() {
  const { scope } = useScope();
  const searchParams = useSearchParams();
  const threadContinuity = useOptionalThreadContinuity();
  const contextLabel = searchParams.get("situation") ?? searchParams.get("service");
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [loading, setLoading] = useState(false);
  const [source, setSource] = useState<"copilot" | "fabric">("copilot");
  const [needsSignIn, setNeedsSignIn] = useState(false);
  const [scopeNotice, setScopeNotice] = useState(false);
  const activeDataAgent = useRef<ActiveDataAgentQuery | null>(null);
  const scopeKey = scopeToSearchParams(scope).toString();
  const currentScopeKey = useRef(scopeKey);
  const previousScopeKey = useRef(scopeKey);
  currentScopeKey.current = scopeKey;

  useEffect(() => () => {
    activeDataAgent.current?.controller.abort();
    activeDataAgent.current?.check.dispose();
    activeDataAgent.current = null;
  }, []);

  useEffect(() => {
    if (previousScopeKey.current === scopeKey) return;
    previousScopeKey.current = scopeKey;
    setTurns((existing) => existing.filter((turn) => turn.source !== "fabric"));
    const current = activeDataAgent.current;
    if (!current) return;
    activeDataAgent.current = null;
    current.controller.abort();
    current.check.dispose();
    setNeedsSignIn(false);
    setLoading(false);
    setScopeNotice(true);
  }, [scopeKey]);

  const starterPrompts = useMemo(
    () =>
      contextLabel
        ? [`resources related to business service ${contextLabel}`, "resources missing ownership", "servers with failed patches"]
        : [...SUPPORTED_SEARCH_PHRASES.slice(0, 4)],
    [contextLabel]
  );

  function finishDataAgent(current: ActiveDataAgentQuery, status: DelegationCheckStatus) {
    if (activeDataAgent.current !== current || current.scopeKey !== currentScopeKey.current) return;
    if (status === "interaction") {
      setLoading(false);
      setNeedsSignIn(true);
      return;
    }
    const answer = status === "passed" ? current.check.takeAnswer() : null;
    current.check.dispose();
    activeDataAgent.current = null;
    setNeedsSignIn(false);
    setLoading(false);
    if (answer) {
      setTurns((existing) => [...existing, {
        question: current.question,
        source: "fabric",
        scopeKey: current.scopeKey,
        fabricAnswer: answer.text,
        warnings: answer.warnings,
      }]);
      return;
    }
    const error = status === "denied"
      ? "Fabric Data Agent access was denied. Check your Fabric access and application scope."
      : status === "cancelled"
        ? "Fabric Data Agent request cancelled."
        : "Fabric Data Agent is unavailable. Check your connection and Fabric capacity, then try again.";
    setTurns((existing) => [...existing, { question: current.question, source: "fabric", scopeKey: current.scopeKey, error }]);
  }

  function continueDataAgent() {
    const current = activeDataAgent.current;
    if (!current || loading) return;
    const result = current.check.continueWithPopup();
    setNeedsSignIn(false);
    setLoading(true);
    void result.then((status) => finishDataAgent(current, status));
  }

  function cancelDataAgent() {
    const current = activeDataAgent.current;
    if (!current) return;
    activeDataAgent.current = null;
    current.controller.abort();
    current.check.dispose();
    setNeedsSignIn(false);
    setLoading(false);
    setTurns((existing) => [
      ...existing,
      { question: current.question, source: "fabric", scopeKey: current.scopeKey, error: "Fabric Data Agent request cancelled." },
    ]);
  }

  async function ask(value = question) {
    const nextQuestion = value.trim();
    if (!nextQuestion || loading || activeDataAgent.current) return;
    setQuestion("");
    setLoading(true);
    if (source === "fabric") {
      const controller = new AbortController();
      const current = {
        question: nextQuestion,
        scopeKey,
        controller,
        check: new DataAgentDelegationCheck(controller.signal, { question: nextQuestion, scope }),
      };
      activeDataAgent.current = current;
      setScopeNotice(false);
      void current.check.start().then((status) => finishDataAgent(current, status));
      return;
    }
    try {
      // Standalone requests may omit page context; the shared canonical helper
      // submits through the root thread so this surface shares one authorized,
      // principal-scoped thread with the workspace and drawer.
      const envelope = await askCanonicalInvestigation(nextQuestion, scope, {
        sessionId: ROOT_COPILOT_SESSION,
      });
      const view = toCanonicalInvestigationView(envelope.data);
      if (view.threadId && view.threadRevision) {
        threadContinuity?.acceptServerState({ threadId: view.threadId, threadRevision: view.threadRevision });
      }
      setTurns((current) => [
        ...current,
        {
          question: nextQuestion,
          toolCalls: view.toolCalls,
          narration: view.narration,
          evidence: envelope.evidence,
          knowledgeVersion: envelope.knowledge_version,
          warnings: envelope.warnings,
          degraded: view.degraded,
          degradationNote: view.degradationNote,
          citations: view.citations,
          uncertainty: view.uncertainty,
        },
      ]);
    } catch (reason) {
      setTurns((current) => [
        ...current,
        { question: nextQuestion, error: reason instanceof Error ? reason.message : "Copilot could not answer this request." },
      ]);
    } finally {
      setLoading(false);
    }
  }

  const prefillQuestion = searchParams.get("q");
  const autoAsked = useRef(false);

  useEffect(() => {
    if (prefillQuestion && !autoAsked.current) {
      autoAsked.current = true;
      ask(prefillQuestion);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefillQuestion]);

  return (
    <div className="page-container operational-page copilot-page">
      <PageHeader
        eyebrow="Evidence-based assistance"
        title="Operations Copilot"
        description={source === "fabric"
          ? "Ask the Fabric Data Agent using your signed-in access."
          : "Ask a scoped operational question and review the evidence behind the answer."}
        metadata={
          <>
            <StatusBadge label="Read only" tone="info" />
            {contextLabel && <span>Context: {contextLabel}</span>}
          </>
        }
      />

      <nav className="section-nav" aria-label="Copilot sections">
        <a href="#copilot-conversation">Conversation</a>
        <a href="#copilot-composer">Ask a question</a>
        <a href="#copilot-trust">Trust boundary</a>
      </nav>

      <div className="copilot-source">
        <div className="segmented-control" role="group" aria-label="Answer source">
          <button type="button" className={source === "copilot" ? "segmented-active" : ""} aria-pressed={source === "copilot"} onClick={() => setSource("copilot")} disabled={loading || needsSignIn}>Operations Copilot</button>
          <button type="button" className={source === "fabric" ? "segmented-active" : ""} aria-pressed={source === "fabric"} onClick={() => setSource("fabric")} disabled={loading || needsSignIn}>Fabric Data Agent</button>
        </div>
        {source === "fabric" && <p>Uses your signed-in Fabric access. Only an unrestricted application scope is supported.</p>}
      </div>
      {source === "fabric" && scopeNotice && <p role="status">Fabric Data Agent request cancelled because the application scope changed.</p>}

      <div className="copilot-layout">
        <section id="copilot-conversation" className="copilot-thread" aria-labelledby="copilot-conversation-heading">
          <div className="section-heading">
            <div><h2 id="copilot-conversation-heading">Conversation</h2><p>Review answers, uncertainty and sources before acting.</p></div>
          </div>
          {turns.length === 0 && (
            <div className="copilot-welcome">
              <div className="copilot-mark">AI</div>
              <h3>Start with an operational question</h3>
              <p>{source === "fabric"
                ? "Fabric answers are returned directly and are not verified Copilot evidence."
                : "Copilot uses the same governed knowledge and operating scope as the rest of the workbench."}</p>
              <div className="copilot-prompts">
                {starterPrompts.map((prompt) => (
                  <button className="button button-ai" type="button" key={prompt} onClick={() => ask(prompt)} disabled={loading || needsSignIn}>
                    {prompt}
                    <span>→</span>
                  </button>
                ))}
              </div>
            </div>
          )}

          {turns.filter((turn) => turn.source !== "fabric" || turn.scopeKey === scopeKey).map((turn, index) => (
            <div className="copilot-turn" key={`${turn.question}-${index}`}>
              <div className="copilot-question"><span>You</span><p>{turn.question}</p></div>
              <div className={`copilot-answer${turn.error ? " copilot-answer-error" : ""}`}>
                <div className="copilot-answer-label"><span className="copilot-mark">AI</span><strong>{turn.source === "fabric" ? "Fabric Data Agent" : "Operations Copilot"}</strong>{turn.narration && <StatusBadge label={turn.narration.model || turn.narration.agent_name} tone="success" compact />}</div>
                {turn.error ? (
                  <p role="alert">{turn.error}</p>
                ) : turn.source === "fabric" ? (
                  <>
                    {turn.fabricAnswer && <MarkdownLite text={turn.fabricAnswer} />}
                    <p className="copilot-fallback-note">Fabric Data Agent output is not verified Copilot evidence.</p>
                    {turn.warnings?.filter((warning) => warning !== "Fabric Data Agent output is not verified Copilot evidence.").map((warning) => (
                      <p className="copilot-fallback-note" key={warning}>{warning}</p>
                    ))}
                  </>
                ) : (
                  <>
                    {turn.narration && (
                      <MarkdownLite text={turn.narration.text} />
                    )}
                    {!turn.toolCalls?.length && !turn.narration && <p>No matching operational context was found in this scope.</p>}
                  </>
                )}
                {!turn.error && turn.degraded && turn.degradationNote && (
                  <p className="copilot-fallback-note" role="alert" aria-label="Copilot degradation">
                    {turn.degradationNote}
                  </p>
                )}
                {!turn.error && turn.uncertainty?.length ? (
                  <div className="copilot-uncertainty" aria-label="Copilot uncertainty">
                    <StatusBadge label="Uncertainty" tone="warning" compact />
                    <ul>
                      {turn.uncertainty.map((item) => <li key={item}>{item}</li>)}
                    </ul>
                  </div>
                ) : null}
                {!turn.error && turn.citations?.length ? (
                  <div className="copilot-citations" aria-label="Copilot citations">
                    <StatusBadge label="Citations" tone="info" compact />
                    <ul>
                      {turn.citations.map((citation) => (
                        <li key={citation.citation_id}>
                          {citation.source}
                          {citation.status ? <span className="muted"> — {citation.status}</span> : null}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                {!turn.error && turn.source !== "fabric" && (
                  <EvidenceBar
                    evidence={turn.evidence}
                    knowledgeVersion={turn.knowledgeVersion}
                    warnings={turn.warnings}
                  />
                )}
                {!turn.error && turn.toolCalls?.length ? (
                  <div className="copilot-tool-calls">
                    {turn.toolCalls.map((call, callIndex) => (
                      <div className="copilot-tool-call" key={`${call.tool}-${callIndex}`}>
                        <div className="copilot-tool-call-header">
                          <StatusBadge label={call.tool} tone="neutral" compact />
                          <StatusBadge label={call.status} tone={TOOL_STATUS_TONE[call.status] ?? "neutral"} compact />
                        </div>
                        {call.warning && <p className="copilot-tool-warning">{call.warning}</p>}
                        {call.status === "ok" && call.data != null && (
                          <details className="technical-disclosure">
                            <summary>Inspect tool output</summary>
                            <div className="copilot-tool-output" tabIndex={0} role="region" aria-label={`Output from ${call.tool}`}>
                              <StructuredData value={call.data} />
                            </div>
                          </details>
                        )}
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>
            </div>
          ))}
          {loading && <div className="copilot-thinking" role="status"><span /><span /><span /> {source === "fabric" ? "Querying Fabric Data Agent" : "Reviewing evidence"}</div>}
        </section>

        <aside id="copilot-trust" className="copilot-boundary card" aria-label="Trust boundary">
          <details className="copilot-boundary-details" open>
            <summary>
              <span>
                <strong>Trust boundary</strong>
                <small>What Copilot can and cannot do</small>
              </span>
            </summary>
            <div className="card-body">
              <dl>
                <div><dt>{source === "fabric" ? "Fabric access" : "Grounded"}</dt><dd>{source === "fabric" ? "Uses your signed-in Fabric access and requires an unrestricted application scope." : "Uses supported, governed tools in the selected scope."}</dd></div>
                <div><dt>{source === "fabric" ? "Output" : "Transparent"}</dt><dd>{source === "fabric" ? "Returned directly by Fabric; verify it before acting." : "Shows status, evidence, confidence, and freshness."}</dd></div>
                <div><dt>Advisory</dt><dd>{source === "fabric" ? "Does not execute remediation." : "Does not invent answers or execute remediation."}</dd></div>
              </dl>
            </div>
          </details>
        </aside>
      </div>

      <form id="copilot-composer" className={`copilot-composer${needsSignIn || (loading && activeDataAgent.current) ? " copilot-composer-active" : ""}`} aria-label={source === "fabric" ? "Ask Fabric Data Agent" : "Ask Operations Copilot"} onSubmit={(event) => { event.preventDefault(); ask(); }}>
        {needsSignIn && (
          <div className="copilot-sign-in">
            <p role="status" aria-live="polite">Additional sign-in is required to query Fabric as your current account.</p>
            <div className="button-row">
              <button type="button" className="button button-secondary" onClick={continueDataAgent}>Continue sign-in</button>
              <button type="button" className="button button-quiet" onClick={cancelDataAgent}>Cancel request</button>
            </div>
          </div>
        )}
        <textarea
          aria-label="Operational question"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              ask();
            }
          }}
          placeholder={source === "fabric"
            ? "Ask about your Fabric data"
            : "Ask about applications, ownership, failed patches, critical infrastructure, or business service context"}
          maxLength={source === "fabric" ? 2000 : undefined}
          rows={2}
        />
        <button type="submit" className="button button-ai" disabled={loading || needsSignIn || !question.trim()}>
          {source === "fabric" ? "Ask Data Agent" : "Ask Copilot"}
        </button>
        {loading && activeDataAgent.current && (
          <button type="button" className="button button-quiet" onClick={cancelDataAgent}>Cancel request</button>
        )}
      </form>
    </div>
  );
}
