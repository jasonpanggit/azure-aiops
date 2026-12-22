import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { describe, expect, it } from "vitest";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const pilot = resolve(root, "pilot");

function files(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = resolve(directory, entry.name);
    return entry.isDirectory() ? files(path) : [path];
  });
}

describe("pilot project boundary", () => {
  it("defines only the root and pilot page routes", () => {
    expect(files(resolve(pilot, "app")).filter((path) => !path.endsWith(".test.tsx"))
      .map((path) => path.slice(pilot.length + 1)).sort())
      .toEqual(["app/data-agent-pilot/page.tsx", "app/layout.tsx", "app/page.tsx"]);
  });

  it("has a closed source import graph without the Operations shell or general API client", () => {
    const allowed = new Set([
      "pilot/app/layout.tsx", "pilot/app/page.tsx", "pilot/app/data-agent-pilot/page.tsx",
      "pilot/config.mjs", "pilot/data-agent-delegation.ts", "src/lib/data-agent-claims.ts",
      "src/lib/data-agent-pilot-auth.ts",
    ].map((path) => resolve(root, path)));
    const external = new Set(["react", "next/navigation", "@azure/msal-browser", "@azure/msal-browser/redirect-bridge"]);
    const visited = new Set<string>();
    const walk = (path: string) => {
      expect(allowed.has(path), path).toBe(true);
      if (visited.has(path)) return;
      visited.add(path);
      const source = ts.createSourceFile(path, readFileSync(path, "utf8"), ts.ScriptTarget.Latest, true);
      const visit = (node: ts.Node) => {
        expect(ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword
          || (ts.isIdentifier(node.expression) && node.expression.text === "require")), path).toBe(false);
        if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
          const specifier = node.moduleSpecifier;
          if (specifier && ts.isStringLiteral(specifier)) {
            if (!specifier.text.startsWith(".")) expect(external.has(specifier.text), specifier.text).toBe(true);
            else {
              const target = resolve(dirname(path), specifier.text);
              const candidate = [...allowed].find((item) => item === target || item === `${target}.ts` || item === `${target}.tsx`);
              expect(candidate, specifier.text).toBeDefined();
              if (candidate) walk(candidate);
            }
          }
        }
        ts.forEachChild(node, visit);
      };
      visit(source);
    };
    walk(resolve(pilot, "app/layout.tsx"));
    walk(resolve(pilot, "app/page.tsx"));
    walk(resolve(pilot, "app/data-agent-pilot/page.tsx"));
    expect(visited).toEqual(allowed);
  });

  it("refuses configuration loading unless distinct verified HTTPS origins are supplied", () => {
    const load = (pilotOrigin: string, productionOrigin: string) => execFileSync(process.execPath, [
      "--input-type=module", "-e", `await import(${JSON.stringify(`file://${resolve(pilot, "next.config.mjs")}`)})`,
    ], {
      env: { ...process.env, NEXT_PUBLIC_DATA_AGENT_API_BASE_URL: pilotOrigin, DATA_AGENT_PRODUCTION_API_ORIGIN: productionOrigin },
      stdio: "pipe",
    });
    expect(() => load("", "https://prod.example.test")).toThrow();
    expect(() => load("https://pilot.example.test", "")).toThrow();
    expect(() => load("https://prod.example.test", "https://prod.example.test:443/")).toThrow();
    expect(() => load("http://pilot.example.test", "https://prod.example.test")).toThrow();
    expect(() => load("https://pilot.example.test", "https://prod.example.test")).not.toThrow();
  });
});
