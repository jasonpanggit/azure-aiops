import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiRequest } = vi.hoisted(() => ({
  apiRequest: vi.fn(),
}));

vi.mock("./api-client", () => ({
  apiRequest,
  resolveApiBaseUrl: vi.fn(),
}));

import { remediationApi } from "./services";

describe("remediation execution transport", () => {
  beforeEach(() => {
    apiRequest.mockReset();
    apiRequest.mockResolvedValue({ data: { execution_id: "RME-1" } });
  });

  it("sends preview hash, run mode, and rationale in the execute POST body only", async () => {
    const body = {
      preview_hash: "a".repeat(64),
      run_mode: "self_approval" as const,
      authorization_reason: "Authorized after reviewing this exact preview.",
    };

    await remediationApi.execute(
      "plan/one",
      body,
      { subscription: ["sub-1"] },
    );

    expect(apiRequest).toHaveBeenCalledOnce();
    const [path, options] = apiRequest.mock.calls[0];
    expect(path).toBe("/remediation/plans/plan%2Fone/execute");
    expect(path).not.toContain(body.preview_hash);
    expect(path).not.toContain(body.authorization_reason);
    expect(options.method).toBe("POST");
    expect(options.body).toEqual(body);
    expect(options.query.get("subscription")).toBe("sub-1");
    expect(options.query.has("preview_hash")).toBe(false);
    expect(options.query.has("authorization_reason")).toBe(false);
    expect(options.query.has("run_mode")).toBe(false);
  });
});
