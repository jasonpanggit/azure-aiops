import { render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  broadcast: vi.fn(),
  getInstance: vi.fn(() => ({})),
  pathname: "/",
}));

vi.mock("@azure/msal-browser/redirect-bridge", () => ({
  broadcastResponseToMainFrame: mocks.broadcast,
}));
vi.mock("@azure/msal-react", () => ({
  MsalProvider: ({ children }: { children: React.ReactNode }) => <div data-testid="msal-provider">{children}</div>,
}));
vi.mock("next/navigation", () => ({ usePathname: () => mocks.pathname }));
vi.mock("@/lib/auth", () => ({ isMsalConfigured: true, getMsalInstance: mocks.getInstance }));
vi.mock("@/components/AuthGate", () => ({ AuthGate: ({ children }: { children: React.ReactNode }) => children }));
vi.mock("@/components/ErrorBoundary", () => ({ ErrorBoundary: ({ children }: { children: React.ReactNode }) => children }));

import { Providers } from "./Providers";

function callback(interactionType: string, query = false) {
  const state = btoa(JSON.stringify({ id: "local-test", meta: { interactionType } }));
  const response = new URLSearchParams({ code: "synthetic-code", state }).toString();
  window.history.replaceState(null, "", `/${query ? "?" : "#"}${response}`);
}

beforeEach(() => {
  mocks.pathname = "/";
  mocks.broadcast.mockReset().mockResolvedValue(undefined);
  mocks.getInstance.mockClear();
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    unobserve() {}
    disconnect() {}
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("MSAL redirect bridge", () => {
  it("renders ordinary root navigation through the existing provider", async () => {
    render(<Providers>Workbench</Providers>);
    expect(await screen.findByTestId("msal-provider")).toHaveTextContent("Workbench");
    expect(mocks.broadcast).not.toHaveBeenCalled();
  });

  it("broadcasts a popup callback outside MsalProvider only once in Strict Mode", async () => {
    callback("popup");
    render(<StrictMode><Providers>Workbench</Providers></StrictMode>);
    await waitFor(() => expect(mocks.broadcast).toHaveBeenCalledTimes(1));
    expect(screen.queryByTestId("msal-provider")).not.toBeInTheDocument();
    expect(mocks.getInstance).not.toHaveBeenCalled();
  });

  it("broadcasts a silent iframe response carried in the query string", async () => {
    callback("silent", true);
    render(<Providers>Workbench</Providers>);
    await waitFor(() => expect(mocks.broadcast).toHaveBeenCalledTimes(1));
    expect(screen.queryByTestId("msal-provider")).not.toBeInTheDocument();
  });

  it("leaves a normal redirect callback to MsalProvider", async () => {
    callback("redirect");
    render(<Providers>Workbench</Providers>);
    expect(await screen.findByTestId("msal-provider")).toBeInTheDocument();
    expect(mocks.broadcast).not.toHaveBeenCalled();
  });

  it("leaves malformed state to the existing sign-in error handling", async () => {
    window.history.replaceState(null, "", "/#code=synthetic-code&state=invalid");
    render(<Providers>Workbench</Providers>);
    expect(await screen.findByTestId("msal-provider")).toBeInTheDocument();
    expect(mocks.broadcast).not.toHaveBeenCalled();
  });

  it("leaves a null decoded state to the existing sign-in error handling", async () => {
    window.history.replaceState(null, "", `/#code=synthetic-code&state=${btoa("null")}`);
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    render(<Providers>Workbench</Providers>);
    expect(await screen.findByTestId("msal-provider")).toBeInTheDocument();
    expect(mocks.broadcast).not.toHaveBeenCalled();
    expect(log).toHaveBeenCalledWith("Could not classify the sign-in response.");
  });

  it("does not intercept unrelated routes", async () => {
    mocks.pathname = "/copilot";
    window.history.replaceState(null, "", "/copilot?state=ordinary");
    render(<Providers>Workbench</Providers>);
    expect(await screen.findByTestId("msal-provider")).toBeInTheDocument();
    expect(mocks.broadcast).not.toHaveBeenCalled();
  });

  it("shows a sanitized recovery message when the bridge fails", async () => {
    callback("popup");
    mocks.broadcast.mockRejectedValueOnce(new Error("synthetic-secret"));
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    render(<Providers>Workbench</Providers>);
    expect(await screen.findByText("Sign-in could not be completed")).toBeInTheDocument();
    expect(screen.getByText("Close this window and try again.")).toBeInTheDocument();
    expect(log).toHaveBeenCalledWith("Could not deliver the sign-in response to the application.");
    expect(document.body).not.toHaveTextContent("synthetic-secret");
  });
});
