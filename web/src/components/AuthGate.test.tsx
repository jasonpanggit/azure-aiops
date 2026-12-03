import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  addEventCallback: vi.fn(),
  removeEventCallback: vi.fn(),
  handleRedirectPromise: vi.fn(),
}));

vi.mock("@azure/msal-browser", () => ({
  EventType: { ACQUIRE_TOKEN_FAILURE: "acquireTokenFailure" },
  InteractionStatus: { Startup: "startup", HandleRedirect: "redirect", None: "none" },
}));
vi.mock("@azure/msal-react", () => ({
  AuthenticatedTemplate: () => null,
  UnauthenticatedTemplate: ({ children }: { children: React.ReactNode }) => children,
  useIsAuthenticated: () => false,
  useMsal: () => ({
    instance: {
      addEventCallback: mocks.addEventCallback,
      removeEventCallback: mocks.removeEventCallback,
      handleRedirectPromise: mocks.handleRedirectPromise,
    },
    inProgress: "none",
  }),
}));
vi.mock("@/lib/auth", () => ({
  apiLoginRequest: { scopes: ["scope"] },
  isMsalConfigured: true,
}));

import { AuthGate } from "./AuthGate";

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    unobserve() {}
    disconnect() {}
  });
  mocks.addEventCallback.mockReturnValue("event-handler");
  mocks.handleRedirectPromise.mockResolvedValue(null);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("AuthGate token failures", () => {
  it("renders ordinary sign-in errors", () => {
    render(<AuthGate>Protected content</AuthGate>);
    const callback = mocks.addEventCallback.mock.calls[0][0] as (event: unknown) => void;
    act(() => callback({
      eventType: "acquireTokenFailure",
      error: { errorMessage: "Ordinary sign-in error" },
    }));
    expect(screen.getByText("Ordinary sign-in error")).toBeInTheDocument();
  });
});
