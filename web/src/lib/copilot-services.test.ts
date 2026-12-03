import { describe, expect, it, vi } from "vitest";
import { apiRequest } from "@/lib/api-client";
import { copilotApi } from "@/lib/services";

vi.mock("@/lib/api-client", () => ({
  apiRequest: vi.fn(),
  resolveApiBaseUrl: vi.fn(),
}));

describe("copilot request receipts", () => {
  it("requests the rejection-aware format without dropping the scope", async () => {
    await copilotApi.requestReceipt("req/id", { subscription: ["sub-a"] });
    const [path, options] = vi.mocked(apiRequest).mock.calls[0];
    expect(path).toBe("/copilot/requests/req%2Fid");
    expect(options?.query).toBeInstanceOf(URLSearchParams);
    const query = options?.query as URLSearchParams;
    expect(query.get("receipt_format")).toBe("2");
    expect(query.getAll("subscription")).toEqual(["sub-a"]);
  });
});
