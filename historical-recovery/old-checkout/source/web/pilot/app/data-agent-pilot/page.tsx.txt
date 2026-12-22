"use client";

import { useEffect, useRef, useState } from "react";
import { broadcastResponseToMainFrame } from "@azure/msal-browser/redirect-bridge";
import {
  DataAgentDelegationCheck,
  PILOT_QUESTION,
  type DataAgentAnswer,
  type DelegationCheckStatus,
} from "../../data-agent-delegation";
import { apiLoginRequest, getActiveAccount, getPilotMsal, isMsalConfigured, pilotBrowserSafe } from "../../../src/lib/data-agent-pilot-auth";
import { validDedicatedApiBase } from "../../config.mjs";

type Status = "initializing" | "sign-in" | "ready" | "pending" | DelegationCheckStatus;
const configurationReady = isMsalConfigured
  && validDedicatedApiBase(process.env.NEXT_PUBLIC_DATA_AGENT_API_BASE_URL)
  && Boolean(process.env.NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE);

/** The isolated, user-initiated Fabric Data Agent pilot. */
export default function PilotPage() {
  const [status, setStatus] = useState<Status>("initializing");
  const [answer, setAnswer] = useState<DataAgentAnswer | null>(null);
  const active = useRef<{ controller: AbortController; check: DataAgentDelegationCheck } | null>(null);
  const submitted = useRef(false);

  useEffect(() => {
    let mounted = true;
    const hash = new URLSearchParams(window.location.hash.slice(1));
    const query = new URLSearchParams(window.location.search);
    if (window.opener || window.parent !== window || [hash, query].some((params) =>
      params.has("state") && (params.has("code") || params.has("error")))) {
      void broadcastResponseToMainFrame().catch(() => {});
      return;
    }
    if (!configurationReady || !pilotBrowserSafe()) {
      setStatus("unavailable");
      return;
    }
    void (async () => {
      try {
        const client = getPilotMsal();
        await client.initialize();
        if (mounted) setStatus(getActiveAccount() ? "ready" : "sign-in");
      } catch {
        if (mounted) setStatus("unavailable");
      }
    })();
    return () => {
      mounted = false;
      active.current?.controller.abort();
      active.current?.check.dispose();
      active.current = null;
    };
  }, []);

  const finish = (current: NonNullable<typeof active.current>, result: DelegationCheckStatus) => {
    if (active.current !== current) return;
    if (result === "passed") setAnswer(current.check.takeAnswer());
    setStatus(result);
    if (result !== "interaction" && result !== "prepared") {
      current.check.dispose();
      active.current = null;
    }
  };
  const prepare = () => {
    if (status !== "ready" || active.current || submitted.current) return;
    const controller = new AbortController();
    const current = { controller, check: new DataAgentDelegationCheck(controller.signal) };
    active.current = current;
    setAnswer(null);
    setStatus("pending");
    void current.check.start().then((result) => finish(current, result));
  };
  const ask = () => {
    const current = active.current;
    if (!current || status !== "prepared" || submitted.current) return;
    submitted.current = true;
    setStatus("pending");
    void current.check.submit().then((result) => finish(current, result));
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
    <main>
      <h1>Fabric Data Agent pilot</h1>
      <p>Answers are unverified. Requests use the account&apos;s unrestricted scope; access remains subject to authorization.</p>
      {status === "sign-in" && <button type="button" onClick={() => {
        if (!pilotBrowserSafe()) {
          setStatus("unavailable");
          return;
        }
        setStatus("pending");
        const client = getPilotMsal();
        void client.loginPopup(apiLoginRequest).then((result) => {
          if (!result.account) {
            setStatus("unavailable");
            return;
          }
          client.setActiveAccount(result.account);
          setStatus("ready");
        }).catch(() => setStatus("unavailable"));
      }}>Sign in</button>}
      {status !== "initializing" && status !== "sign-in" && (
        <>
          <p>{PILOT_QUESTION}</p>
          <button type="button" onClick={prepare} disabled={status !== "ready" || submitted.current}>Prepare sign-in</button>{" "}
          <button type="button" onClick={ask} disabled={status !== "prepared" || submitted.current}>Ask Data Agent</button>
        </>
      )}
      {status === "interaction" && <button type="button" onClick={() => {
        const current = active.current;
        if (!current) return;
        const pending = current.check.continueWithPopup();
        setStatus("pending");
        void pending.then((result) => finish(current, result));
      }}>Continue sign-in</button>}
      {(status === "pending" || status === "interaction") && active.current && <button type="button" onClick={cancel}>Cancel</button>}
      <p role="status" aria-live="polite">
        {status === "initializing" ? "Preparing sign-in…" : status === "pending" ? "Working…"
          : status === "interaction" ? "Additional sign-in is required."
            : status === "denied" ? "The request was denied."
              : status === "unavailable" ? "The pilot is unavailable."
                : status === "cancelled" ? "Request cancelled." : ""}
      </p>
      {answer && <section><h2>Unverified answer</h2><p style={{ whiteSpace: "pre-wrap" }}>{answer.text}</p>
        {answer.warnings.map((warning, index) => <p key={index}>{warning}</p>)}
      </section>}
    </main>
  );
}
