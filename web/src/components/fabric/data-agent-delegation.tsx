"use client";

import { useEffect, useRef, useState } from "react";
import {
  DataAgentDelegationCheck,
  isDataAgentDelegationConfigured,
  type DelegationCheckStatus,
} from "@/lib/data-agent-delegation";

type ViewStatus = DelegationCheckStatus | "idle" | "pending";

const MESSAGES: Record<ViewStatus, string> = {
  idle: "",
  pending: "Checking delegation…",
  passed: "The delegation exchange succeeded. This does not establish Data Agent access, queryability, source isolation, or enrichment.",
  denied: "Delegation was denied for this account.",
  unavailable: "The delegation check is unavailable. Try again later or contact an administrator.",
  interaction: "Additional sign-in is required. Continue only if you want to retry this check.",
  cancelled: "Delegation check cancelled.",
};

/** Optional, user-initiated delegation diagnostic alongside Fabric readiness. */
export function DataAgentDelegationDiagnostic() {
  const [status, setStatus] = useState<ViewStatus>("idle");
  const active = useRef<{ controller: AbortController; check: DataAgentDelegationCheck } | null>(null);

  useEffect(() => () => {
    active.current?.controller.abort();
    active.current?.check.dispose();
    active.current = null;
  }, []);

  if (!isDataAgentDelegationConfigured()) return null;

  const finish = (current: NonNullable<typeof active.current>, result: DelegationCheckStatus) => {
    if (active.current !== current) return;
    setStatus(result);
    if (result !== "interaction") {
      current.check.dispose();
      active.current = null;
    }
  };

  const begin = () => {
    if (active.current) return;
    const controller = new AbortController();
    const current = { controller, check: new DataAgentDelegationCheck(controller.signal) };
    active.current = current;
    setStatus("pending");
    void current.check.start().then((result) => finish(current, result));
  };

  const retry = () => {
    const current = active.current;
    if (!current) return;
    const result = current.check.continueWithPopup();
    setStatus("pending");
    void result.then((outcome) => finish(current, outcome));
  };

  const cancel = () => {
    const current = active.current;
    if (!current) return;
    active.current = null;
    current.controller.abort();
    current.check.dispose();
    setStatus("cancelled");
  };

  return (
    <section aria-labelledby="data-agent-delegation-heading">
      <h3 id="data-agent-delegation-heading">Data Agent delegation diagnostic</h3>
      <p>This optional account-level check verifies delegation only. It does not establish Data Agent access or source isolation for any scope.</p>
      <div className="button-row">
        <button type="button" className="button button-secondary" onClick={begin} disabled={status === "pending" || status === "interaction"}>
          Check delegation
        </button>
        {status === "interaction" && (
          <button type="button" className="button button-secondary" onClick={retry}>Continue sign-in</button>
        )}
        {(status === "pending" || status === "interaction") && (
          <button type="button" className="button button-quiet" onClick={cancel}>Cancel check</button>
        )}
      </div>
      <p role="status" aria-live="polite" aria-atomic="true">{MESSAGES[status]}</p>
    </section>
  );
}
