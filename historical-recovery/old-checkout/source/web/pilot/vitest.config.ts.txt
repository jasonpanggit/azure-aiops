import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

export default defineConfig({
  root: fileURLToPath(new URL("..", import.meta.url)),
  plugins: [react()],
  cacheDir: fileURLToPath(new URL("./.test-cache", import.meta.url)),
  test: { environment: "jsdom", globals: true, include: ["pilot/**/*.test.{ts,tsx}"] },
});
