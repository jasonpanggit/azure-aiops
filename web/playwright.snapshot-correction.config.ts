import { defineConfig, devices } from "@playwright/test";

/** Isolated, offline snapshot-correction browser checks; never reuse an existing server. */
export default defineConfig({
  testDir: "./e2e",
  testMatch: ["snapshot-correction.spec.ts", "incident-scenario-drawer.spec.ts"],
  fullyParallel: false,
  forbidOnly: true,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:3107",
    trace: "off",
  },
  webServer: {
    command: "npm run dev -- --hostname 127.0.0.1 --port 3107",
    url: "http://127.0.0.1:3107",
    reuseExistingServer: false,
    timeout: 120_000,
    env: {
      NEXT_PUBLIC_ENTRA_CLIENT_ID: "",
      AIOPS_DEV_TOKEN: "local-e2e-snapshot-test-token",
    },
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
