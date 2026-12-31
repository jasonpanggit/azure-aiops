"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";
import {
  DataAgentDelegationCheck,
  isDataAgentDelegationConfigured,
  type DataAgentAnswer,
  type DelegationCheckStatus,
} from "@/lib/data-agent-delegation";

type ViewStatus = DelegationCheckStatus | "idle" | "pending";
type Mode = "check" | "query";

const MESSAGES: Record<ViewStatus, string> = {
  idle: "",
  pending: "Checking delegation…",
  passed: "The delegation exchange succeeded. This does not establish Data Agent access, queryability, source isolation, or enrichment.",
  denied: "Delegation was denied for this account.",
  unavailable: "The delegation check is unavailable. Try again later or contact an administrator.",
  interaction: "Additional sign-in is required. Continue only if you want to retry this check.",
  cancelled: "Delegation check cancelled.",
};

const QUERY_MESSAGES: Record<ViewStatus, string> = {
  idle: "",
  pending: "Asking the Data Agent… This can take up to two minutes.",
  passed: "The Data Agent answered.",
  denied: "Your question was denied for this account.",
  unavailable: "The Data Agent is unavailable. It may be switched off in Settings. Try again later or contact an administrator.",
  interaction: "Additional sign-in is required. Continue only if you want to retry this question.",
  cancelled: "Question cancelled.",
};

/** Optional, user-initiated delegation diagnostic and question box alongside Fabric readiness. */
export function DataAgentDelegationDiagnostic() {
  const [view, setView] = useState<{ mode: Mode; status: ViewStatus }>({ mode: "check", status: "idle" });
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<DataAgentAnswer | null>(null);
  const active = useRef<{ mode: Mode; controller: AbortController; check: DataAgentDelegationCheck } | null>(null);

  useEffect(() => () => {
    active.current?.controller.abort();
    active.current?.check.dispose();
    active.current = null;
  }, []);

  if (!isDataAgentDelegationConfigured()) return null;

  const finish = (current: NonNullable<typeof active.current>, result: DelegationCheckStatus) => {
    if (active.current !== current) return;
    setView({ mode: current.mode, status: result });
    if (result !== "interaction") {
      if (current.mode === "query") setAnswer(current.check.takeAnswer());
      current.check.dispose();
      active.current = null;
    }
  };

  const begin = (mode: Mode) => {
    if (active.current) return;
    const controller = new AbortController();
    // The query always carries an empty scope: any selected dimension makes the
    // effective scope restricted, which the API refuses even for unrestricted users.
    const query = mode === "query" ? { question: question.trim(), scope: {} } : null;
    const current = { mode, controller, check: new DataAgentDelegationCheck(controller.signal, query) };
    active.current = current;
    setAnswer(null);
    setView({ mode, status: "pending" });
    void current.check.start().then((result) => finish(current, result));
  };

  const ask = (event: FormEvent) => {
    event.preventDefault();
    if (question.trim()) begin("query");
  };

  const retry = () => {
    const current = active.current;
    if (!current) return;
    const result = current.check.continueWithPopup();
    setView({ mode: current.mode, status: "pending" });
    void result.then((outcome) => finish(current, outcome));
  };

  const cancel = () => {
    const current = active.current;
    if (!current) return;
    active.current = null;
    current.controller.abort();
    current.check.dispose();
    setView({ mode: current.mode, status: "cancelled" });
  };

  const busy = view.status === "pending" || view.status === "interaction";
  const statusFor = (mode: Mode): ViewStatus => (view.mode === mode ? view.status : "idle");
  const followUp = (mode: Mode, cancelLabel: string) => (
    <>
      {statusFor(mode) === "interaction" && (
        <button type="button" className="button button-secondary" onClick={retry}>Continue sign-in</button>
      )}
      {(statusFor(mode) === "pending" || statusFor(mode) === "interaction") && (
        <button type="button" className="button button-quiet" onClick={cancel}>{cancelLabel}</button>
      )}
    </>
  );

  return (
    <section aria-labelledby="data-agent-delegation-heading">
      <h3 id="data-agent-delegation-heading">Data Agent delegation diagnostic</h3>
      <p>This optional account-level check verifies delegation only. It does not establish Data Agent access or source isolation for any scope.</p>
      <div className="button-row">
        <button type="button" className="button button-secondary" onClick={() => begin("check")} disabled={busy}>
          Check delegation
        </button>
        {followUp("check", "Cancel check")}
      </div>
      <p role="status" aria-live="polite" aria-atomic="true">{MESSAGES[statusFor("check")]}</p>
      <form aria-labelledby="data-agent-query-heading" onSubmit={ask}>
        <h3 id="data-agent-query-heading">Ask the Data Agent</h3>
        <p id="data-agent-query-note">
          Your question is not limited to the scope selected in the app. It is asked under your own sign-in and needs unrestricted access.
        </p>
        <label className="governance-settings-reason">
          Question for the Data Agent
          <textarea
            rows={3}
            maxLength={2000}
            value={question}
            disabled={busy}
            aria-describedby="data-agent-query-note"
            onChange={(event) => setQuestion(event.target.value)}
          />
        </label>
        <div className="button-row">
          <button type="submit" className="button button-secondary" disabled={busy || !question.trim()}>
            Ask Data Agent
          </button>
          {followUp("query", "Cancel question")}
        </div>
        {/* A live region without role="status" keeps one named status on the diagnostic. */}
        <p aria-live="polite" aria-atomic="true">{QUERY_MESSAGES[statusFor("query")]}</p>
      </form>
      {answer && <DataAgentAnswerView answer={answer} />}
    </section>
  );
}

type Finding = { summary: string; resources: string[]; sources: string[]; limited: string };

const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];

function finding(line: string): Finding | null {
  let value: Record<string, unknown>;
  try {
    value = JSON.parse(line);
  } catch {
    return null;
  }
  if (!value || typeof value.summary !== "string") return null;
  const citations = Array.isArray(value.citations) ? value.citations : [];
  return {
    summary: value.summary,
    resources: strings(value.resource_ids).map((id) => id.split("/").filter(Boolean).pop() ?? id),
    sources: Array.from(new Set(citations.map((item) => (
      [item?.gold_table, item?.as_of && `as of ${item.as_of}`].filter(Boolean).join(", ")
    )).filter(Boolean))),
    // Anything short of an explicit pass is shown as limited.
    limited: value.scope_ok === true && value.degraded === false
      ? ""
      : String(value.degraded_reason || "The Data Agent did not confirm this answer is complete and within scope."),
  };
}

/** The agent answers with one JSON finding per line; any other text is shown as it came. */
function DataAgentAnswerView({ answer }: { answer: DataAgentAnswer }) {
  const findings: Finding[] = [];
  const rest: string[] = [];
  for (const line of answer.text.split("\n")) {
    const parsed = line.trimStart().startsWith("{") ? finding(line) : null;
    if (parsed) findings.push(parsed);
    else rest.push(line);
  }
  const text = rest.join("\n").trim();
  const wrap = { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } as const;

  return (
    <section aria-labelledby="data-agent-answer-heading">
      <h4 id="data-agent-answer-heading">Data Agent answer</h4>
      {answer.warnings.map((warning, index) => <p key={index}><strong>{warning}</strong></p>)}
      {findings.map((item, index) => (
        <div key={index}>
          <p style={wrap}>{item.summary}</p>
          {item.resources.length > 0 && <p style={wrap}>Resources: {item.resources.join(", ")}</p>}
          {item.sources.length > 0 && <p style={wrap}>Sources: {item.sources.join("; ")}</p>}
          {item.limited && <p style={wrap}><strong>Limited answer:</strong> {item.limited}</p>}
        </div>
      ))}
      {text && <p style={wrap}>{text}</p>}
    </section>
  );
}
