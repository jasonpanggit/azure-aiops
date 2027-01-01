"use client";

import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import {
  DataAgentDelegationCheck,
  isDataAgentDelegationConfigured,
  type DataAgentAnswer,
  type DelegationCheckStatus,
} from "@/lib/data-agent-delegation";

type ViewStatus = DelegationCheckStatus | "idle" | "pending";
type Mode = "check" | "query";
type Active = {
  mode: Mode;
  controller: AbortController;
  check: DataAgentDelegationCheck;
  question: string;
  startedAt: number;
};
type Answered = DataAgentAnswer & { question: string; seconds: number };

const secondsSince = (startedAt: number | undefined) =>
  startedAt === undefined ? 0 : Math.round((Date.now() - startedAt) / 1000);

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

/** Question box for the Data Agent, with its optional sign-in check. */
export function DataAgentDelegationDiagnostic() {
  const [view, setView] = useState<{ mode: Mode; status: ViewStatus }>({ mode: "check", status: "idle" });
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<Answered | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const active = useRef<Active | null>(null);
  const waiting = view.mode === "query" && view.status === "pending";

  useEffect(() => () => {
    active.current?.controller.abort();
    active.current?.check.dispose();
    active.current = null;
  }, []);

  useEffect(() => {
    if (!waiting) return;
    const tick = () => setElapsed(secondsSince(active.current?.startedAt));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [waiting]);

  if (!isDataAgentDelegationConfigured()) return null;

  const finish = (current: Active, result: DelegationCheckStatus) => {
    if (active.current !== current) return;
    setView({ mode: current.mode, status: result });
    if (result !== "interaction") {
      if (current.mode === "query") {
        const reply = current.check.takeAnswer();
        setAnswer(reply && { ...reply, question: current.question, seconds: secondsSince(current.startedAt) });
      }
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
    const current = {
      mode,
      controller,
      check: new DataAgentDelegationCheck(controller.signal, query),
      question: query?.question ?? "",
      startedAt: Date.now(),
    };
    active.current = current;
    setAnswer(null);
    setElapsed(0);
    setView({ mode, status: "pending" });
    void current.check.start().then((result) => finish(current, result));
  };

  const ask = (event: FormEvent) => {
    event.preventDefault();
    if (question.trim()) begin("query");
  };

  const askOnShortcut = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && question.trim()) {
      event.preventDefault();
      begin("query");
    }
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
    <section id="ask-data-agent" className="card data-agent" aria-labelledby="data-agent-query-heading">
      <div className="card-header">
        <div>
          <h2 id="data-agent-query-heading">Ask the Data Agent</h2>
          <p id="data-agent-query-note">
            Your question is not limited to the scope selected in the app. It is asked under your own sign-in and needs unrestricted access.
          </p>
        </div>
      </div>
      <div className="card-body">
        <form aria-labelledby="data-agent-query-heading" onSubmit={ask}>
          <label htmlFor="data-agent-question">Question for the Data Agent</label>
          <textarea
            id="data-agent-question"
            rows={3}
            maxLength={2000}
            value={question}
            disabled={busy}
            placeholder="For example: What depends on my-virtual-network?"
            aria-describedby="data-agent-query-note"
            onChange={(event) => setQuestion(event.target.value)}
            onKeyDown={askOnShortcut}
          />
          <div className="button-row">
            <button type="submit" className="button button-primary" disabled={busy || !question.trim()}>
              Ask Data Agent
            </button>
            {followUp("query", "Cancel question")}
            {/* Outside the live region so that it is not announced every second. */}
            {waiting && <span className="data-agent-meta" aria-hidden="true">{elapsed} s</span>}
          </div>
          {/* A live region without role="status" keeps one named status on the card. */}
          <p className="data-agent-status" aria-live="polite" aria-atomic="true">{QUERY_MESSAGES[statusFor("query")]}</p>
        </form>
        {answer && <DataAgentAnswerView answer={answer} />}
        <details className="data-agent-check">
          <summary>Sign-in check</summary>
          <h3>Data Agent delegation diagnostic</h3>
          <p>This optional account-level check verifies delegation only. It does not establish Data Agent access or source isolation for any scope.</p>
          <div className="button-row">
            <button type="button" className="button button-secondary" onClick={() => begin("check")} disabled={busy}>
              Check delegation
            </button>
            {followUp("check", "Cancel check")}
          </div>
          <p role="status" aria-live="polite" aria-atomic="true">{MESSAGES[statusFor("check")]}</p>
        </details>
      </div>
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

const ARM_ID_PREFIX = /\/subscriptions\/[^/\s`]+\/resourceGroups\/([^/\s`]+)\/providers\/[^/\s`]+\//gi;
const SUBSCRIPTION_ID = /\/subscriptions\/([^/\s`]+)/gi;
const INLINE_MARKUP = /(\*\*[^*\n]+\*\*|`[^`\n]+`)/;
const FILE_NOTICE = /^File\(s\) .+ (?:was|were) generated as a result of the query\.?$/;
const OMITTED_OUTPUT = "Non-text Data Agent output was omitted.";

/** Drops the subscription and provider from resource IDs, unless that could confuse two subscriptions. */
function shortenResourceIds(text: string): string {
  const subscriptions = new Set(Array.from(text.matchAll(SUBSCRIPTION_ID), (match) => match[1].toLowerCase()));
  return subscriptions.size === 1 ? text.replace(ARM_ID_PREFIX, "…/$1/") : text;
}

/**
 * The text exactly as given, keeping its lines, with only bold and inline code applied.
 * Full markdown rendering would eat wildcards and join lines in operational answers.
 */
function AnswerText({ text }: { text: string }) {
  return (
    <div className="data-agent-text">
      {text.split(INLINE_MARKUP).map((part, index) => {
        // Splitting on a capture group puts the marked-up runs at the odd positions.
        if (index % 2 === 0) return part;
        return part.startsWith("`")
          ? <code key={index} className="markdown-lite-code">{part.slice(1, -1)}</code>
          : <strong key={index}>{part.slice(2, -2)}</strong>;
      })}
    </div>
  );
}

/**
 * The agent answers with one JSON finding per line or with markdown-like prose.
 * Long resource IDs in prose are shortened for reading; the text as returned stays under Details.
 */
function DataAgentAnswerView({ answer }: { answer: Answered }) {
  const findings: Finding[] = [];
  const prose: string[] = [];
  const notices: string[] = answer.warnings.filter((warning) => warning === OMITTED_OUTPUT);
  for (const line of answer.text.split("\n")) {
    const parsed = line.trimStart().startsWith("{") ? finding(line) : null;
    if (parsed) findings.push(parsed);
    else if (FILE_NOTICE.test(line.trim())) notices.push(line.trim());
    else prose.push(line);
  }
  const returned = prose.join("\n").trim();
  // Findings are shown as fields rather than as returned, so their prose is left whole.
  const text = findings.length ? returned : shortenResourceIds(returned);
  // Findings show only some fields of what was returned, so the original is always offered for them.
  const changed = findings.length > 0 || text !== answer.text.trim() || INLINE_MARKUP.test(text);

  return (
    <section className="data-agent-answer" aria-labelledby="data-agent-answer-heading">
      <h3 id="data-agent-answer-heading">Data Agent answer</h3>
      <p className="data-agent-meta">Answered in {answer.seconds} s · {answer.question}</p>
      {answer.warnings.filter((warning) => warning !== OMITTED_OUTPUT).map((warning, index) => (
        <p key={index} className="data-agent-caveat">{warning}</p>
      ))}
      {findings.map((item, index) => (
        <div key={index} className="data-agent-finding">
          <p>{item.summary}</p>
          {item.resources.length > 0 && <p className="data-agent-meta">Resources: {item.resources.join(", ")}</p>}
          {item.sources.length > 0 && <p className="data-agent-meta">Sources: {item.sources.join("; ")}</p>}
          {item.limited && <p className="data-agent-caveat">Limited answer: {item.limited}</p>}
        </div>
      ))}
      {text && <AnswerText text={text} />}
      {(notices.length > 0 || changed) && (
        <details>
          <summary>Details</summary>
          {notices.map((notice, index) => <p key={index} className="data-agent-meta">{notice}</p>)}
          {changed && <pre role="region" tabIndex={0} aria-label="Answer as returned">{answer.text}</pre>}
        </details>
      )}
    </section>
  );
}
