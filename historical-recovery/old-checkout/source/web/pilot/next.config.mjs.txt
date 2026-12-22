import { fileURLToPath } from "node:url";
import { distinctApiOrigins } from "./config.mjs";

if (!distinctApiOrigins(process.env.NEXT_PUBLIC_DATA_AGENT_API_BASE_URL, process.env.DATA_AGENT_PRODUCTION_API_ORIGIN)) {
  throw new Error("Distinct HTTPS pilot and verified production API origins are required.");
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  images: { unoptimized: true },
  experimental: {
    externalDir: true,
    outputFileTracingRoot: fileURLToPath(new URL("..", import.meta.url)),
  },
};

export default nextConfig;
