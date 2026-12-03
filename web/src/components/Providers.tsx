"use client";

import { AuthError, BrowserUtils, InteractionType } from "@azure/msal-browser";
import { broadcastResponseToMainFrame } from "@azure/msal-browser/redirect-bridge";
import { MsalProvider } from "@azure/msal-react";
import { FluentProvider, MessageBar, MessageBarBody, MessageBarTitle, Spinner, tokens, webLightTheme } from "@fluentui/react-components";
import { usePathname } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { AuthGate } from "@/components/AuthGate";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { getMsalInstance, isMsalConfigured } from "@/lib/auth";

function isAuxiliaryAuthResponse(): boolean {
  if (!isMsalConfigured || typeof window === "undefined" || window.location.pathname !== "/") return false;
  const hash = new URLSearchParams(window.location.hash.slice(1));
  const query = new URLSearchParams(window.location.search);
  if (!hash.has("state") && !query.has("state")) return false;
  try {
    const { libraryState } = BrowserUtils.parseAuthResponseFromUrl();
    return libraryState.meta.interactionType === InteractionType.Popup
      || libraryState.meta.interactionType === InteractionType.Silent;
  } catch (error) {
    if (error instanceof AuthError) return false;
    if (error instanceof TypeError) {
      console.error("Could not classify the sign-in response.");
      return false;
    }
    throw error;
  }
}

function RedirectBridge() {
  const started = useRef(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void broadcastResponseToMainFrame().catch(() => {
      console.error("Could not deliver the sign-in response to the application.");
      setFailed(true);
    });
  }, []);

  return (
    <FluentProvider theme={webLightTheme} style={{ minHeight: "100vh" }}>
      <div style={{ display: "flex", justifyContent: "center", padding: tokens.spacingVerticalXXL }}>
        {failed ? (
          <MessageBar intent="error">
            <MessageBarBody>
              <MessageBarTitle>Sign-in could not be completed</MessageBarTitle>
              Close this window and try again.
            </MessageBarBody>
          </MessageBar>
        ) : <Spinner label="Completing sign-in..." />}
      </div>
    </FluentProvider>
  );
}

/**
 * Composition root for the app shell: MSAL auth provider, Fluent UI theming,
 * and a top-level error boundary. Rendered once from the root layout.
 */
export function Providers({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [mounted, setMounted] = useState(false);
  const [bridgeResponse] = useState(isAuxiliaryAuthResponse);

  useEffect(() => setMounted(true), []);

  // The root redirect must be classified before MsalProvider handles it.
  if (isMsalConfigured && pathname === "/" && !mounted) {
    return (
      <FluentProvider theme={webLightTheme} style={{ minHeight: "100vh" }}>
        <div style={{ display: "flex", justifyContent: "center", padding: tokens.spacingVerticalXXL }}>
          <Spinner label="Restoring session..." />
        </div>
      </FluentProvider>
    );
  }
  if (bridgeResponse) return <RedirectBridge />;

  return <ApplicationProviders>{children}</ApplicationProviders>;
}

function ApplicationProviders({ children }: { children: React.ReactNode }) {
  const msalInstance = useMemo(() => (isMsalConfigured ? getMsalInstance() : null), []);

  const content = (
    <FluentProvider theme={webLightTheme} style={{ minHeight: "100vh" }}>
      <ErrorBoundary>
        <AuthGate>{children}</AuthGate>
      </ErrorBoundary>
    </FluentProvider>
  );

  if (!msalInstance) {
    // No Entra app registration configured — render unauthenticated shell
    // (dev-token mode). AuthGate shows a configuration banner instead of
    // silently pretending sign-in succeeded.
    return content;
  }

  return <MsalProvider instance={msalInstance}>{content}</MsalProvider>;
}
