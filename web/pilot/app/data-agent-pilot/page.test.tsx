import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  initialize: vi.fn(), setActiveAccount: vi.fn(),
  getActiveAccount: vi.fn(), loginPopup: vi.fn(), start: vi.fn(), submit: vi.fn(),
  continueWithPopup: vi.fn(), takeAnswer: vi.fn(), dispose: vi.fn(), bridge: vi.fn(),
}));
vi.mock("@azure/msal-browser/redirect-bridge", () => ({ broadcastResponseToMainFrame: mocks.bridge }));
vi.mock("../../../src/lib/data-agent-pilot-auth", () => ({
  apiLoginRequest: { scopes: ["primary"] }, isMsalConfigured: true, pilotBrowserSafe: () => true,
  getActiveAccount: mocks.getActiveAccount,
  getPilotMsal: () => ({
    initialize: mocks.initialize, setActiveAccount: mocks.setActiveAccount, loginPopup: mocks.loginPopup,
  }),
}));
vi.mock("../../data-agent-delegation", () => ({
  PILOT_QUESTION: "How many rows are in the ontology_entities table in the current context lakehouse?",
  DataAgentDelegationCheck: class {
    start = mocks.start;
    submit = mocks.submit;
    continueWithPopup = mocks.continueWithPopup;
    takeAnswer = mocks.takeAnswer;
    dispose = mocks.dispose;
  },
}));

beforeEach(() => {
  vi.resetModules();
  vi.clearAllMocks();
  vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_API_BASE_URL", "https://pilot-api.example.test");
  vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", "api://dedicated/scope");
  mocks.initialize.mockResolvedValue(undefined);
  mocks.bridge.mockResolvedValue(undefined);
  mocks.getActiveAccount.mockReturnValue({ homeAccountId: "account" });
  mocks.start.mockResolvedValue("prepared");
  mocks.submit.mockResolvedValue("passed");
  mocks.takeAnswer.mockReturnValue({ text: "42", warnings: ["Unverified"] });
});
afterEach(() => { cleanup(); vi.unstubAllEnvs(); window.history.replaceState(null, "", "/"); });

it("separates preparation from the fixed, one-shot pilot query", async () => {
  const { default: Page } = await import("./page");
  render(<Page />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Prepare sign-in" })).toBeEnabled());
  expect(screen.getByText("How many rows are in the ontology_entities table in the current context lakehouse?")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeDisabled();
  expect(mocks.start).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Prepare sign-in" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeEnabled());
  expect(mocks.submit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
  expect(await screen.findByText("42")).toBeInTheDocument();
  expect(mocks.start).toHaveBeenCalledTimes(1);
  expect(mocks.submit).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Prepare sign-in" })).toBeDisabled();
  expect(screen.getByText("Unverified")).toBeInTheDocument();
  expect(screen.queryByText(/Operations/i)).not.toBeInTheDocument();
});

it("offers sign-in but does not query without an account", async () => {
  mocks.getActiveAccount.mockReturnValue(null);
  const { default: Page } = await import("./page");
  render(<Page />);
  expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Ask Data Agent" })).not.toBeInTheDocument();
  expect(mocks.start).not.toHaveBeenCalled();
});

it("signs in with a popup and retains the returned account in memory", async () => {
  mocks.getActiveAccount.mockReturnValue(null);
  const account = { homeAccountId: "account" };
  mocks.loginPopup.mockResolvedValue({ account });
  const { default: Page } = await import("./page");
  render(<Page />);
  fireEvent.click(await screen.findByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(mocks.setActiveAccount).toHaveBeenCalledWith(account));
  expect(mocks.loginPopup).toHaveBeenCalledWith({ scopes: ["primary"] });
  expect(screen.getByRole("button", { name: "Prepare sign-in" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeDisabled();
  expect(mocks.start).not.toHaveBeenCalled();
});

it("finishes an interactive preparation without submitting", async () => {
  mocks.start.mockResolvedValue("interaction");
  mocks.continueWithPopup.mockResolvedValue("prepared");
  const { default: Page } = await import("./page");
  render(<Page />);
  fireEvent.click(await screen.findByRole("button", { name: "Prepare sign-in" }));
  fireEvent.click(await screen.findByRole("button", { name: "Continue sign-in" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeEnabled());
  expect(mocks.submit).not.toHaveBeenCalled();
});

it("does not allow a second submit after a failed attempt", async () => {
  mocks.submit.mockResolvedValue("unavailable");
  const { default: Page } = await import("./page");
  render(<Page />);
  fireEvent.click(await screen.findByRole("button", { name: "Prepare sign-in" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Ask Data Agent" }));
  expect(await screen.findByText("The pilot is unavailable.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Ask Data Agent" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Prepare sign-in" })).toBeDisabled();
  expect(mocks.submit).toHaveBeenCalledTimes(1);
});

it("fails closed before MSAL initialization if the dedicated origin is missing", async () => {
  vi.stubEnv("NEXT_PUBLIC_DATA_AGENT_API_BASE_URL", "");
  const { default: Page } = await import("./page");
  render(<Page />);
  expect(await screen.findByText("The pilot is unavailable.")).toBeInTheDocument();
  expect(mocks.initialize).not.toHaveBeenCalled();
  expect(mocks.start).not.toHaveBeenCalled();
});

it("hands an MSAL popup callback to the bridge without starting the app", async () => {
  window.history.replaceState(null, "", "/#code=fixture&state=fixture");
  const { default: Page } = await import("./page");
  render(<Page />);
  await waitFor(() => expect(mocks.bridge).toHaveBeenCalledTimes(1));
  expect(mocks.initialize).not.toHaveBeenCalled();
  expect(mocks.start).not.toHaveBeenCalled();
});
