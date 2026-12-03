"use strict";

const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { randomUUID } = require("node:crypto");
const { createRequire } = require("node:module");

const ROOT = path.resolve(__dirname, "../../../..");
const SESSION_DIR = process.env.PLAYWRIGHT_EDGE_SESSION_DIR ||
  path.join(os.homedir(), ".cache", "copilot-playwright-edge");
const SOCKET_PATH = path.join(SESSION_DIR, "edge.sock");
const LOCK_PATH = path.join(SESSION_DIR, "owner.json");
const MAX_REQUEST_BYTES = 65536;
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);
const AUTH_HOSTS = new Set([
  "login.microsoftonline.com",
  "login.microsoft.com",
  "login.live.com",
  "login.windows.net",
]);
const SENSITIVE_PARAMETER = /^(access_token|id_token|refresh_token|code|sig|signature|secret|password|client_secret)$/i;

class SessionError extends Error {}

function privateDirectory(create) {
  const maxSocketBytes = process.platform === "darwin" ? 103 : 107;
  if (Buffer.byteLength(SOCKET_PATH) > maxSocketBytes) {
    throw new SessionError("The Edge session path is too long; choose a shorter private session directory.");
  }
  if (create) fs.mkdirSync(SESSION_DIR, { recursive: true, mode: 0o700 });
  let info;
  try {
    info = fs.lstatSync(SESSION_DIR);
  } catch (error) {
    if (error.code === "ENOENT") throw new SessionError("No reusable Edge session exists.");
    throw error;
  }
  if (
    !info.isDirectory() || info.isSymbolicLink() ||
    (typeof process.getuid === "function" && info.uid !== process.getuid()) ||
    (info.mode & 0o077) !== 0
  ) {
    throw new SessionError("The Edge session directory must be user-owned and private (0700).");
  }
}

function targetUrl(raw) {
  let url;
  try {
    url = new URL(raw);
  } catch {
    throw new SessionError("An absolute HTTPS URL, or a loopback HTTP URL, is required.");
  }
  if (
    url.username || url.password ||
    (url.protocol !== "https:" &&
      !(url.protocol === "http:" && LOOPBACK_HOSTS.has(url.hostname)))
  ) {
    throw new SessionError("Use HTTPS or loopback HTTP without embedded credentials.");
  }
  if (
    [...url.searchParams.keys()].some((key) => SENSITIVE_PARAMETER.test(key)) ||
    [...new URLSearchParams(url.hash.slice(1)).keys()].some((key) => SENSITIVE_PARAMETER.test(key))
  ) {
    throw new SessionError("Do not pass credentials or authorization codes in a target URL.");
  }
  return url.href;
}

function cdpUrl(raw) {
  let url;
  try {
    url = new URL(raw);
  } catch {
    throw new SessionError("The existing Edge debugging endpoint must be a loopback URL.");
  }
  if (
    !["http:", "ws:"].includes(url.protocol) ||
    !LOOPBACK_HOSTS.has(url.hostname) || url.username || url.password || url.search || url.hash
  ) {
    throw new SessionError("The Edge debugging endpoint must be a loopback URL without credentials or parameters.");
  }
  return url.href;
}

function visibleUrl(raw) {
  if (raw === "about:blank") return raw;
  try {
    const url = new URL(raw);
    if (!["http:", "https:"].includes(url.protocol)) return "(non-HTTP page)";
    if (AUTH_HOSTS.has(url.hostname.toLowerCase())) return url.origin;
    return `${url.origin}${url.pathname}`;
  } catch {
    return "(unavailable)";
  }
}

function errorLabel(error) {
  const message = error && typeof error.message === "string" ? error.message : "";
  const networkError = message.match(/\bnet::(ERR_[A-Z0-9_]+)\b/);
  if (networkError) return `net::${networkError[1]}`;
  for (const value of [error && error.code, error && error.name]) {
    if (typeof value === "string" && /^[A-Za-z0-9_]{1,48}$/.test(value)) return value;
  }
  return "Error";
}

function publicError(error) {
  if (error instanceof SessionError) return error.message;
  return `Edge operation failed (${errorLabel(error)}).`;
}

function requestSession(payload) {
  privateDirectory(false);
  return new Promise((resolve, reject) => {
    const socket = net.createConnection(SOCKET_PATH);
    let response = "";
    socket.setEncoding("utf8");
    socket.setTimeout(35000);
    socket.on("connect", () => socket.write(`${JSON.stringify(payload)}\n`));
    socket.on("data", (chunk) => {
      response += chunk;
      if (response.length > 200000) socket.destroy(new SessionError("Edge response is too large."));
    });
    socket.on("timeout", () => socket.destroy(new SessionError("The Edge session did not respond.")));
    socket.on("error", (error) => {
      if (["ENOENT", "ECONNREFUSED"].includes(error.code)) {
        reject(new SessionError("The reusable Edge session is not reachable."));
      } else {
        reject(error);
      }
    });
    socket.on("end", () => {
      try {
        const reply = JSON.parse(response);
        if (reply.error) reject(new SessionError(reply.error));
        else resolve(reply.result);
      } catch (error) {
        reject(error instanceof SessionError ? error : new SessionError("Invalid Edge session response."));
      }
    });
  });
}

function parseServeOptions(args) {
  let url;
  let cdp;
  let headless = false;
  for (let index = 0; index < args.length; index += 1) {
    if (args[index] === "--url" && !url) url = args[++index];
    else if (args[index] === "--cdp" && !cdp) cdp = args[++index];
    else if (args[index] === "--headless" && !headless) headless = true;
    else throw new SessionError("Usage: serve --url URL [--headless], or serve --cdp LOOPBACK_URL.");
  }
  if ((!url && !cdp) || (url && cdp) || (cdp && headless)) {
    throw new SessionError("Provide one target URL or one existing Edge debugging endpoint.");
  }
  return { url: url ? targetUrl(url) : null, cdp: cdp ? cdpUrl(cdp) : null, headless };
}

function pagesFor(browser) {
  return browser.contexts().flatMap((context) => context.pages()).filter((page) => !page.isClosed());
}

async function assertNotSignIn(page) {
  let url;
  try {
    url = new URL(page.url());
  } catch {
    throw new SessionError("The current page is not ready for interaction.");
  }
  if (
    AUTH_HOSTS.has(url.hostname.toLowerCase()) ||
    /(?:^|\/)(?:login|logon|signin|sign-in|oauth|authorize|sso)(?:\/|$)/i.test(url.pathname)
  ) {
    throw new SessionError("The user must complete sign-in and MFA in the browser.");
  }
  const sensitiveInputs = page.locator(
    'input[type="password"], input[autocomplete="one-time-code"], input[autocomplete="current-password"], input[autocomplete="new-password"]',
  );
  if (await sensitiveInputs.count()) {
    throw new SessionError("The user must complete sign-in and MFA in the browser.");
  }
}

async function serve(options) {
  privateDirectory(true);
  let lock;
  try {
    lock = fs.openSync(LOCK_PATH, "wx", 0o600);
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
    let current;
    try {
      current = await requestSession({ action: "reuse", cdp: options.cdp });
    } catch {
      throw new SessionError(
        "An Edge session is running, starting, or stale; inspect its owner before any cleanup.",
      );
    }
    if (!current.matches) {
      throw new SessionError("The existing controller is attached to a different Edge session; no browser was opened.");
    }
    if (current.status.state === "stopping") {
      throw new SessionError("The Edge session is stopping; wait for cleanup before starting another.");
    }
    console.log(JSON.stringify({ reused: true, ...current.status }));
    return;
  }

  const identity = { pid: process.pid, session_id: randomUUID() };
  fs.writeFileSync(lock, JSON.stringify(identity));
  fs.closeSync(lock);
  let browser;
  let server;
  let ready = false;
  let closing = false;
  let shutdownPromise;
  let ownsSocket = false;
  let initialNavigationFailed = false;
  const connections = new Set();
  let finishStartup;
  const startupFinished = new Promise((resolve) => { finishStartup = resolve; });

  function removeOwnedFiles() {
    let owner;
    try {
      owner = JSON.parse(fs.readFileSync(LOCK_PATH, "utf8"));
    } catch (error) {
      if (error.code === "ENOENT") return;
      throw error;
    }
    if (owner.pid !== identity.pid || owner.session_id !== identity.session_id) {
      throw new SessionError("The Edge session owner changed; refusing cleanup.");
    }
    if (ownsSocket) {
      try {
        const socket = fs.lstatSync(SOCKET_PATH);
        if (!socket.isSocket()) throw new SessionError("Refusing to remove a non-socket session path.");
        fs.unlinkSync(SOCKET_PATH);
      } catch (error) {
        if (error.code !== "ENOENT") throw error;
      }
    }
    fs.unlinkSync(LOCK_PATH);
  }

  function shutdown() {
    if (shutdownPromise) return shutdownPromise;
    closing = true;
    shutdownPromise = (async () => {
      await startupFinished;
      let closeFailure;
      if (browser && browser.isConnected()) {
        try {
          await browser.close();
        } catch (error) {
          closeFailure = error;
        }
      }
      if (server && server.listening) {
        const closed = new Promise((resolve, reject) => {
          server.close((error) => error ? reject(error) : resolve());
        });
        for (const connection of connections) connection.destroy();
        await closed;
      }
      if (closeFailure) {
        throw new SessionError(
          `Could not close the Edge connection (${errorLabel(closeFailure)}); the owner lock was retained for inspection.`,
        );
      }
      removeOwnedFiles();
    })();
    return shutdownPromise;
  }

  function scheduleShutdown() {
    shutdown().catch((error) => {
      console.error(publicError(error));
      process.exitCode = 1;
    });
  }

  async function handle(request) {
    if (!request || typeof request !== "object" || Array.isArray(request)) {
      throw new SessionError("A JSON request object is required.");
    }
    if (request.action === "reuse") {
      return {
        matches: !request.cdp || request.cdp === options.cdp,
        status: await handle({ action: "status" }),
      };
    }
    if (request.action === "status") {
      return {
        pid: process.pid,
        session_id: identity.session_id,
        state: closing ? "stopping" : ready ? "ready" : "starting",
        mode: options.cdp ? "attached" : "managed",
        initial_navigation_failed: initialNavigationFailed,
        pages: browser ? pagesFor(browser).map((page, index) => ({
          index,
          url: visibleUrl(page.url()),
        })) : [],
      };
    }
    if (request.action === "stop") return { stopping: true, mode: options.cdp ? "attached" : "managed" };
    if (closing) throw new SessionError("The Edge session is stopping.");
    if (!ready || !browser || !browser.isConnected()) {
      throw new SessionError("The Edge session is not ready.");
    }
    if (request.action === "new-tab") {
      const target = targetUrl(request.url);
      const contexts = browser.contexts();
      if (!contexts.length) throw new SessionError("The existing browser has no usable context.");
      const page = await contexts[0].newPage();
      try {
        await page.goto(target, { waitUntil: "domcontentloaded", timeout: 30000 });
      } catch (error) {
        await page.close();
        throw error;
      }
      return { page: pagesFor(browser).indexOf(page), url: visibleUrl(page.url()) };
    }
    const pages = pagesFor(browser);
    if (!Number.isInteger(request.page) || request.page < 0 || request.page >= pages.length) {
      throw new SessionError("Select a current page index from status.");
    }
    const page = pages[request.page];
    if (request.action === "navigate") {
      await assertNotSignIn(page);
      await page.goto(targetUrl(request.url), { waitUntil: "domcontentloaded", timeout: 30000 });
      return { url: visibleUrl(page.url()) };
    }
    await assertNotSignIn(page);
    if (request.action === "snapshot") {
      return { snapshot: (await page.locator("body").ariaSnapshot()).slice(0, 30000) };
    }
    if (request.action === "click") {
      const roles = new Set(["button", "link", "menuitem", "option", "tab", "checkbox", "radio"]);
      if (!roles.has(request.role) || typeof request.name !== "string" || request.name.length > 256) {
        throw new SessionError("A supported role and bounded accessible name are required.");
      }
      let element = page.getByRole(request.role, { name: request.name, exact: true });
      if (Number.isInteger(request.index) && request.index >= 0) element = element.nth(request.index);
      await element.click({ timeout: 15000 });
      return { clicked: true };
    }
    if (request.action === "fill") {
      if (
        typeof request.name !== "string" || request.name.length > 256 ||
        typeof request.value !== "string" || request.value.length > 2048
      ) {
        throw new SessionError("A bounded textbox name and value are required.");
      }
      const textbox = page.getByRole("textbox", { name: request.name, exact: true });
      const autocomplete = (await textbox.getAttribute("autocomplete")) || "";
      if (["username", "email", "one-time-code", "current-password", "new-password"].includes(autocomplete)) {
        throw new SessionError("The user must enter credentials and verification codes.");
      }
      await textbox.fill(request.value, { timeout: 15000 });
      return { filled: true };
    }
    throw new SessionError("Unknown Edge session action.");
  }

  process.once("SIGINT", scheduleShutdown);
  process.once("SIGTERM", scheduleShutdown);
  try {
    try {
      fs.lstatSync(SOCKET_PATH);
      throw new SessionError("An existing socket must be inspected before starting Edge.");
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
    server = net.createServer((connection) => {
      connections.add(connection);
      connection.once("close", () => connections.delete(connection));
      connection.setTimeout(35000, () => connection.destroy());
      let input = "";
      let handled = false;
      connection.setEncoding("utf8");
      connection.on("error", (error) => {
        console.error(`Edge client connection failed (${error.code || error.name}).`);
      });
      connection.on("data", (chunk) => {
        if (handled) return;
        input += chunk;
        if (Buffer.byteLength(input) > MAX_REQUEST_BYTES) {
          handled = true;
          connection.end(`${JSON.stringify({ error: "Request is too large." })}\n`);
          return;
        }
        if (!input.includes("\n")) return;
        handled = true;
        let request;
        try {
          request = JSON.parse(input.slice(0, input.indexOf("\n")));
        } catch {
          connection.end(`${JSON.stringify({ error: "Invalid JSON request." })}\n`);
          return;
        }
        handle(request).then(
          (result) => connection.end(`${JSON.stringify({ result })}\n`, () => {
            if (request.action === "stop") scheduleShutdown();
          }),
          (error) => connection.end(`${JSON.stringify({ error: publicError(error) })}\n`),
        );
      });
    });
    await new Promise((resolve, reject) => {
      server.once("error", reject);
      server.listen(SOCKET_PATH, () => {
        server.off("error", reject);
        resolve();
      });
    });
    ownsSocket = true;
    fs.chmodSync(SOCKET_PATH, 0o600);
    server.on("error", (error) => {
      console.error(`Edge server failed (${errorLabel(error)}).`);
      process.exitCode = 1;
      scheduleShutdown();
    });
    const requireFromWeb = createRequire(path.join(ROOT, "web", "package.json"));
    let chromium;
    try {
      ({ chromium } = requireFromWeb("@playwright/test"));
    } catch (error) {
      if (error.code === "MODULE_NOT_FOUND") {
        throw new SessionError("The web workspace's @playwright/test dependency is not installed.");
      }
      throw error;
    }
    if (options.cdp) {
      try {
        browser = await chromium.connectOverCDP(options.cdp, { timeout: 10000 });
      } catch (error) {
        throw new SessionError(
          `Could not connect to the supplied Edge debugging endpoint (${errorLabel(error)}); no browser was opened.`,
        );
      }
    } else {
      browser = await chromium.launch({ channel: "msedge", headless: options.headless });
    }
    if (closing) {
      await browser.close();
      return;
    }
    if (options.cdp) {
      const session = await browser.newBrowserCDPSession();
      const version = await session.send("Browser.getVersion");
      await session.detach();
      if (!String(version.product || "").startsWith("Edg/")) {
        throw new SessionError("The supplied debugging endpoint is not Microsoft Edge.");
      }
    } else {
      const context = await browser.newContext();
      const page = await context.newPage();
      try {
        await page.goto(options.url, { waitUntil: "domcontentloaded", timeout: 30000 });
      } catch (error) {
        initialNavigationFailed = true;
        console.error(`Initial navigation failed (${errorLabel(error)}); the Edge session remains available.`);
      }
    }
    if (closing) return;
    browser.once("disconnected", () => {
      if (!closing) scheduleShutdown();
    });
    ready = true;
    console.log(JSON.stringify({ ready: true, pid: process.pid, session_id: identity.session_id }));
  } catch (error) {
    finishStartup();
    await shutdown();
    throw error;
  } finally {
    finishStartup();
  }
}

async function main() {
  const [command, ...args] = process.argv.slice(2);
  if (command === "serve") return serve(parseServeOptions(args));
  if (command === "status" && !args.length) {
    console.log(JSON.stringify(await requestSession({ action: "status" })));
    return;
  }
  if (command === "stop" && !args.length) {
    console.log(JSON.stringify(await requestSession({ action: "stop" })));
    return;
  }
  if (command === "call" && args.length === 1) {
    let request;
    try {
      request = JSON.parse(args[0]);
    } catch {
      throw new SessionError("The call argument must be a JSON object.");
    }
    console.log(JSON.stringify(await requestSession(request)));
    return;
  }
  throw new SessionError("Usage: edge-session.cjs {serve|status|call|stop}.");
}

if (require.main === module) {
  main().catch((error) => {
    console.error(publicError(error));
    process.exitCode = 1;
  });
}
