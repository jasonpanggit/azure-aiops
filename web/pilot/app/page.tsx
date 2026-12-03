"use client";

import { broadcastResponseToMainFrame } from "@azure/msal-browser/redirect-bridge";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

/** Handle the registered MSAL root callback before redirecting ordinary visits. */
export default function Home() {
  const router = useRouter();
  const started = useRef(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const parts = [window.location.search, window.location.hash.slice(1)];
    const callbackKeys = ["code", "state", "error", "error_description", "access_token", "id_token"];
    if (parts.some((part) => {
      const params = new URLSearchParams(part);
      return callbackKeys.some((key) => params.has(key));
    })) {
      void broadcastResponseToMainFrame().catch(() => setFailed(true));
      return;
    }
    router.replace("/data-agent-pilot");
  }, [router]);

  return <p role="status">{failed ? "Sign-in callback could not be completed." : "Opening pilot…"}</p>;
}
