import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ replace: vi.fn(), post: vi.fn(), close: vi.fn(), channel: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: mocks.replace }) }));

import Home from "./page";

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("BroadcastChannel", class {
    constructor(name: string) { mocks.channel(name); }
    postMessage = mocks.post;
    close = mocks.close;
  });
  vi.spyOn(window, "close").mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it.each(["query", "fragment"])("delivers a real MSAL %s popup response from the root", async (location) => {
  const state = Buffer.from(JSON.stringify({ id: "fixture-channel", meta: { interactionType: "popup" } })).toString("base64url");
  const payload = new URLSearchParams({ code: "fixture-code", state }).toString();
  window.history.replaceState(null, "", `/${location === "query" ? "?" : "#"}${payload}`);
  render(<Home />);
  await waitFor(() => expect(mocks.post).toHaveBeenCalledWith({ v: 1, payload }));
  expect(mocks.channel).toHaveBeenCalledWith("fixture-channel");
  expect(mocks.close).toHaveBeenCalledTimes(1);
  expect(window.location.search + window.location.hash).toBe("");
  expect(mocks.replace).not.toHaveBeenCalled();
});
