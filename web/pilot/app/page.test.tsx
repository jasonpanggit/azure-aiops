import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ bridge: vi.fn(), replace: vi.fn() }));
vi.mock("@azure/msal-browser/redirect-bridge", () => ({
  broadcastResponseToMainFrame: mocks.bridge,
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: mocks.replace }),
}));

import Home from "./page";

beforeEach(() => {
  vi.clearAllMocks();
  mocks.bridge.mockResolvedValue(undefined);
});
afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
});

it.each([
  "/?code=query-fixture&state=state-fixture",
  "/#code=fragment-fixture&state=state-fixture",
])("handles the callback in place for %s", async (url) => {
  window.history.replaceState(null, "", url);
  render(<StrictMode><Home /></StrictMode>);
  await waitFor(() => expect(mocks.bridge).toHaveBeenCalledTimes(1));
  expect(mocks.replace).not.toHaveBeenCalled();
  expect(window.location.search + window.location.hash).toBe(url.slice(1));
});

it("redirects ordinary root visits to the pilot page", async () => {
  window.history.replaceState(null, "", "/?view=welcome#section");
  render(<StrictMode><Home /></StrictMode>);
  await waitFor(() => expect(mocks.replace).toHaveBeenCalledTimes(1));
  expect(mocks.replace).toHaveBeenCalledWith("/data-agent-pilot");
  expect(mocks.bridge).not.toHaveBeenCalled();
});

it("does not redirect or log a malformed callback when the bridge rejects it", async () => {
  window.history.replaceState(null, "", "/?code=private-fixture");
  mocks.bridge.mockRejectedValue(new Error("private-fixture"));
  const log = vi.spyOn(console, "error");
  render(<Home />);
  expect(await screen.findByText("Sign-in callback could not be completed.")).toBeInTheDocument();
  expect(mocks.replace).not.toHaveBeenCalled();
  expect(log).not.toHaveBeenCalled();
});
