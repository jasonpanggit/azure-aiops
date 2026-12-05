'use strict';

const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const http = require('node:http');
const test = require('node:test');

const {
  BridgeError,
  StdioRequestQueue,
  createHttpServer,
  createInboundAuthenticator,
} = require('../scripts/mcp-stdio-http-bridge');

let jose;
try {
  jose = require('jose');
} catch (error) {
  if (error.code !== 'MODULE_NOT_FOUND') throw error;
}

class FakeWritable extends EventEmitter {
  constructor() {
    super();
    this.writes = [];
  }

  write(value, callback) {
    this.writes.push(value);
    if (callback) setImmediate(callback);
    return true;
  }
}

class FakeChild extends EventEmitter {
  constructor() {
    super();
    this.stdin = new FakeWritable();
    this.stdout = new EventEmitter();
    this.killed = false;
  }

  kill() {
    if (this.killed) return;
    this.killed = true;
    setImmediate(() => this.emit('exit', null, 'SIGTERM'));
  }
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
const TEST_GATEWAY_ASSERTION = 'test-gateway-assertion-1234567890';

function respond(child, payload) {
  child.stdout.emit('data', Buffer.from(`${JSON.stringify(payload)}\n`));
}

function createHarness(options = {}) {
  const children = [];
  const queue = new StdioRequestQueue({
    spawnChild: () => {
      const child = new FakeChild();
      children.push(child);
      return child;
    },
    logger: { error() {}, info() {} },
    requestTimeoutMs: 250,
    queueTimeoutMs: 100,
    restartDelayMs: 0,
    enforceInitialization: false,
    ...options,
  });
  return { children, queue };
}

async function startHttpServer(t, queue, options = { authenticate: async () => true }) {
  const server = createHttpServer(queue, options);
  t.after(() => new Promise((resolve) => server.close(resolve)));
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  return server;
}

function postHttpChunks(server, chunks, assertion = null, extraHeaders = {}) {
  const address = server.address();
  return new Promise((resolve, reject) => {
    const headers = { 'Content-Type': 'application/json', ...extraHeaders };
    if (assertion !== null) {
      headers['X-AIOps-Gateway-Assertion'] = assertion;
    }
    const request = http.request({
      host: '127.0.0.1',
      port: address.port,
      path: '/',
      method: 'POST',
      headers,
    }, (response) => {
      const responseChunks = [];
      response.on('data', (chunk) => responseChunks.push(chunk));
      response.on('end', () => resolve({
        body: Buffer.concat(responseChunks).toString('utf8'),
        statusCode: response.statusCode,
      }));
    });
    request.on('error', reject);
    for (let index = 0; index < chunks.length - 1; index += 1) {
      request.write(chunks[index]);
    }
    request.end(chunks.at(-1));
  });
}

test('serializes concurrent JSON-RPC requests through one stdio child', async (t) => {
  const { children, queue } = createHarness();
  t.after(() => queue.stop());
  const child = children[0];

  const first = queue.request({ jsonrpc: '2.0', id: 1, method: 'first' });
  const second = queue.request({ jsonrpc: '2.0', id: 2, method: 'second' });
  await tick();

  assert.equal(child.stdin.writes.length, 1);
  assert.match(child.stdin.writes[0], /"id":1/);

  respond(child, { jsonrpc: '2.0', id: 1, result: { value: 'first' } });
  assert.match(await first, /"value":"first"/);
  await tick();

  assert.equal(child.stdin.writes.length, 2);
  assert.match(child.stdin.writes[1], /"id":2/);
  respond(child, { jsonrpc: '2.0', id: 2, result: { value: 'second' } });
  assert.match(await second, /"value":"second"/);
});

test('orders notifications between requests without waiting for a response', async (t) => {
  const { children, queue } = createHarness();
  t.after(() => queue.stop());
  const child = children[0];

  const initialize = queue.request({
    jsonrpc: '2.0',
    id: 'init',
    method: 'initialize',
  });
  const initialized = queue.notification({
    jsonrpc: '2.0',
    method: 'notifications/initialized',
  });
  const listTools = queue.request({
    jsonrpc: '2.0',
    id: 'tools',
    method: 'tools/list',
  });

  await tick();
  assert.equal(child.stdin.writes.length, 1);
  respond(child, { jsonrpc: '2.0', id: 'init', result: {} });
  await initialize;
  await initialized;
  await tick();

  assert.equal(child.stdin.writes.length, 3);
  assert.match(child.stdin.writes[1], /notifications\/initialized/);
  assert.match(child.stdin.writes[2], /tools\/list/);
  respond(child, { jsonrpc: '2.0', id: 'tools', result: { tools: [] } });
  await listTools;
});

test('fails and restarts on a mismatched JSON-RPC response id', async (t) => {
  const { children, queue } = createHarness();
  t.after(() => queue.stop());

  const request = queue.request({ jsonrpc: '2.0', id: 7, method: 'tools/list' });
  await tick();
  respond(children[0], { jsonrpc: '2.0', id: 8, result: {} });

  await assert.rejects(
    request,
    (error) => error instanceof BridgeError
      && error.statusCode === 502
      && /response id mismatch/.test(error.message),
  );
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(children.length, 2);
});

test('times out an active request and replaces the desynchronized child', async (t) => {
  const { children, queue } = createHarness({ requestTimeoutMs: 20 });
  t.after(() => queue.stop());

  const request = queue.request({ jsonrpc: '2.0', id: 1, method: 'slow' });
  await assert.rejects(
    request,
    (error) => error instanceof BridgeError
      && error.statusCode === 504
      && /timed out/.test(error.message),
  );
  await new Promise((resolve) => setTimeout(resolve, 25));
  assert.equal(children[0].killed, true);
  assert.equal(children.length, 2);
});

test('rejects queued work when child restart invalidates MCP session state', async (t) => {
  const { children, queue } = createHarness({
    queueTimeoutMs: 250,
    requestTimeoutMs: 20,
  });
  t.after(() => queue.stop());

  const active = queue.request({ jsonrpc: '2.0', id: 1, method: 'slow' });
  const queued = queue.request({ jsonrpc: '2.0', id: 2, method: 'tools/list' });

  await assert.rejects(active, (error) => error.statusCode === 504);
  await assert.rejects(
    queued,
    (error) => error instanceof BridgeError
      && error.statusCode === 503
      && /must reinitialize/.test(error.message),
  );
  await new Promise((resolve) => setTimeout(resolve, 25));
  assert.equal(children.length, 2);
  assert.equal(children[1].stdin.writes.length, 0);
});

test('requires a fresh initialize handshake after child restart', async (t) => {
  const { children, queue } = createHarness({
    enforceInitialization: true,
    restartDelayMs: 20,
  });
  t.after(() => queue.stop());
  const firstChild = children[0];

  const initialize = queue.request({
    jsonrpc: '2.0',
    id: 'init-1',
    method: 'initialize',
  });
  respond(firstChild, { jsonrpc: '2.0', id: 'init-1', result: {} });
  await initialize;

  const mismatched = queue.request({
    jsonrpc: '2.0',
    id: 'broken',
    method: 'tools/list',
  });
  respond(firstChild, { jsonrpc: '2.0', id: 'wrong', result: {} });
  await assert.rejects(mismatched, (error) => error.statusCode === 502);
  await assert.rejects(
    queue.request({ jsonrpc: '2.0', id: 'during-restart', method: 'tools/list' }),
    (error) => error.statusCode === 503 && /reinitialize/.test(error.message),
  );

  await new Promise((resolve) => setTimeout(resolve, 30));
  const replacement = children[1];
  await assert.rejects(
    queue.request({ jsonrpc: '2.0', id: 'before-init', method: 'tools/list' }),
    (error) => error.statusCode === 503 && /must reinitialize/.test(error.message),
  );
  assert.equal(replacement.stdin.writes.length, 0);

  const reinitialize = queue.request({
    jsonrpc: '2.0',
    id: 'init-2',
    method: 'initialize',
  });
  respond(replacement, { jsonrpc: '2.0', id: 'init-2', result: {} });
  await reinitialize;
  const listTools = queue.request({
    jsonrpc: '2.0',
    id: 'after-init',
    method: 'tools/list',
  });
  respond(replacement, {
    jsonrpc: '2.0',
    id: 'after-init',
    result: { tools: [] },
  });
  await listTools;
});

test('times out a notification write that never completes', async (t) => {
  const { children, queue } = createHarness({ requestTimeoutMs: 20 });
  t.after(() => queue.stop());
  children[0].stdin.write = () => true;

  await assert.rejects(
    queue.notification({
      jsonrpc: '2.0',
      method: 'notifications/initialized',
    }),
    (error) => error instanceof BridgeError
      && error.statusCode === 504
      && /notification write timed out/.test(error.message),
  );
  await new Promise((resolve) => setTimeout(resolve, 25));
  assert.equal(children[0].killed, true);
  assert.equal(children.length, 2);
});

test('expires queued requests before the upstream MCP deadline', async (t) => {
  const { children, queue } = createHarness({
    queueTimeoutMs: 20,
    requestTimeoutMs: 250,
  });
  t.after(() => queue.stop());
  const child = children[0];

  const active = queue.request({ jsonrpc: '2.0', id: 1, method: 'slow' });
  const queued = queue.request({ jsonrpc: '2.0', id: 2, method: 'queued' });

  await assert.rejects(
    queued,
    (error) => error instanceof BridgeError
      && error.statusCode === 503
      && /queue wait timed out/.test(error.message),
  );
  respond(child, { jsonrpc: '2.0', id: 1, result: {} });
  await active;
});

test('rejects excess queue depth with backpressure', async (t) => {
  const { children, queue } = createHarness({ maxQueueDepth: 2 });
  t.after(() => queue.stop());
  const child = children[0];

  const active = queue.request({ jsonrpc: '2.0', id: 1, method: 'active' });
  const queued = queue.request({ jsonrpc: '2.0', id: 2, method: 'queued' });
  await assert.rejects(
    queue.request({ jsonrpc: '2.0', id: 3, method: 'rejected' }),
    (error) => error instanceof BridgeError
      && error.statusCode === 429
      && /queue is full/.test(error.message),
  );

  respond(child, { jsonrpc: '2.0', id: 1, result: {} });
  await active;
  await tick();
  respond(child, { jsonrpc: '2.0', id: 2, result: {} });
  await queued;
});

test('preserves multibyte UTF-8 split across child stdout chunks', async (t) => {
  const { children, queue } = createHarness();
  t.after(() => queue.stop());
  const child = children[0];

  const request = queue.request({ jsonrpc: '2.0', id: 1, method: 'unicode' });
  await tick();
  const encoded = Buffer.from(`${JSON.stringify({
    jsonrpc: '2.0',
    id: 1,
    result: { name: 'network-😀' },
  })}\n`);
  const emojiIndex = encoded.indexOf(Buffer.from('😀'));
  child.stdout.emit('data', encoded.subarray(0, emojiIndex + 2));
  child.stdout.emit('data', encoded.subarray(emojiIndex + 2));

  const response = JSON.parse(await request);
  assert.equal(response.result.name, 'network-😀');
});

test('handles child stdin EPIPE without crashing the bridge', async (t) => {
  const { children, queue } = createHarness();
  t.after(() => queue.stop());
  const child = children[0];

  const request = queue.request({ jsonrpc: '2.0', id: 1, method: 'tools/list' });
  await tick();
  const error = new Error('broken pipe');
  error.code = 'EPIPE';
  child.stdin.emit('error', error);

  await assert.rejects(
    request,
    (failure) => failure instanceof BridgeError
      && failure.statusCode === 502
      && /stdin failed/.test(failure.message),
  );
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(children.length, 2);
});

test('recovers when child stdin write throws synchronously', async (t) => {
  const { children, queue } = createHarness();
  t.after(() => queue.stop());
  children[0].stdin.write = () => {
    throw new Error('write exploded');
  };

  await assert.rejects(
    queue.request({ jsonrpc: '2.0', id: 1, method: 'tools/list' }),
    (error) => error instanceof BridgeError
      && error.statusCode === 502
      && /write exploded/.test(error.message),
  );
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(children.length, 2);
});

test('rejects valid JSON with an invalid JSON-RPC shape', async (t) => {
  const { children, queue } = createHarness();
  t.after(() => queue.stop());

  const request = queue.request({ jsonrpc: '2.0', id: 1, method: 'tools/list' });
  await tick();
  children[0].stdout.emit('data', Buffer.from('null\n'));

  await assert.rejects(
    request,
    (error) => error instanceof BridgeError
      && error.statusCode === 502
      && /invalid JSON-RPC message/.test(error.message),
  );
});

test('preserves multibyte UTF-8 split across HTTP request chunks', async (t) => {
  let receivedPayload;
  const queue = {
    async request(payload) {
      receivedPayload = payload;
      return JSON.stringify({ jsonrpc: '2.0', id: payload.id, result: {} });
    },
  };
  const server = await startHttpServer(t, queue);

  const encoded = Buffer.from(JSON.stringify({
    jsonrpc: '2.0',
    id: 1,
    method: 'tools/call',
    params: { name: 'documentation', query: 'network 😀 guidance' },
  }));
  const emojiIndex = encoded.indexOf(Buffer.from('😀'));
  const result = await postHttpChunks(server, [
    encoded.subarray(0, emojiIndex + 2),
    encoded.subarray(emojiIndex + 2),
  ]);

  assert.equal(result.statusCode, 200);
  assert.equal(receivedPayload.params.query, 'network 😀 guidance');
});

test('rejects missing identity and assertion-only calls before queueing', async (t) => {
  let calls = 0;
  const server = await startHttpServer(t, {
    async request() {
      calls += 1;
      return '{}';
    },
  }, {
    ...WORKLOAD_OPTIONS,
    jose: { decodeJwt: () => ({ ver: '2.0' }) },
    jwks: { '2.0': {} },
  });
  const body = Buffer.from(JSON.stringify({
    jsonrpc: '2.0',
    id: 1,
    method: 'tools/list',
  }));

  const missing = await postHttpChunks(server, [body], null);
  const assertionOnly = await postHttpChunks(server, [body], TEST_GATEWAY_ASSERTION);

  assert.equal(missing.statusCode, 401);
  assert.equal(assertionOnly.statusCode, 401);
  assert.equal(calls, 0);
});

test('rejects malformed JSON-RPC envelopes before queueing', async (t) => {
  let calls = 0;
  const queue = {
    async request() {
      calls += 1;
      return '{}';
    },
    async notification() {
      calls += 1;
    },
  };
  const server = await startHttpServer(t, queue);
  const invalidPayloads = [
    {},
    { jsonrpc: '1.0', id: 1, method: 'tools/list' },
    { jsonrpc: '2.0', id: 1 },
    { jsonrpc: '2.0', id: {}, method: 'tools/list' },
    { jsonrpc: '2.0', id: 1, method: 'tools/call', params: 'invalid' },
  ];

  for (const payload of invalidPayloads) {
    const result = await postHttpChunks(
      server,
      [Buffer.from(JSON.stringify(payload))],
    );
    assert.equal(result.statusCode, 400);
  }
  assert.equal(calls, 0);
});

const WORKLOAD_TENANT = '11111111-1111-4111-8111-111111111111';
const WORKLOAD_OBJECT = '22222222-2222-4222-8222-222222222222';
const WORKLOAD_CLIENT = '33333333-3333-4333-8333-333333333333';
const OTHER_ID = '44444444-4444-4444-8444-444444444444';
const WORKLOAD_AUDIENCE_ID = 'a5555555-5555-4555-8555-555555555555';
const WORKLOAD_AUDIENCE = `api://${WORKLOAD_AUDIENCE_ID}`;
const WORKLOAD_OPTIONS = {
  authMode: 'managed_identity',
  tenantId: WORKLOAD_TENANT,
  audience: WORKLOAD_AUDIENCE,
  callerObjectId: WORKLOAD_OBJECT,
  callerClientId: WORKLOAD_CLIENT,
};

test('rejects incomplete or invalid workload configuration without legacy downgrade', () => {
  for (const [field, value] of [
    ['tenantId', 'common'],
    ['audience', ''],
    ['audience', 'api://example'],
    ['audience', `api://${WORKLOAD_AUDIENCE_ID}/extra`],
    ['audience', '00000000-0000-0000-0000-000000000000'],
    ['audience', 'api://00000000-0000-0000-0000-000000000000'],
    ['callerObjectId', undefined],
    ['callerClientId', 'not-an-id'],
    ['authMode', 'managed-identity'],
    ['authMode', ''],
  ]) {
    assert.throws(() => createInboundAuthenticator({
      ...WORKLOAD_OPTIONS,
      [field]: value,
    }));
  }
  for (const authMode of ['legacy', 'transition']) {
    assert.throws(
      () => createInboundAuthenticator({ ...WORKLOAD_OPTIONS, authMode, gatewayAssertion: TEST_GATEWAY_ASSERTION }),
      { message: 'AIOPS_WORKLOAD_AUTH_MODE must be managed_identity' },
    );
  }
});

test('rejects zero workload identity GUIDs before serving', () => {
  const zero = '00000000-0000-0000-0000-000000000000';
  for (const [field, envName] of [
    ['tenantId', 'AIOPS_WORKLOAD_TENANT_ID'],
    ['callerObjectId', 'AIOPS_WORKLOAD_ALLOWED_OBJECT_ID'],
    ['callerClientId', 'AIOPS_WORKLOAD_ALLOWED_CLIENT_ID'],
  ]) {
    assert.throws(
      () => createHttpServer({}, { ...WORKLOAD_OPTIONS, [field]: zero }),
      { message: `${envName} must be a nonzero GUID` },
    );
  }
});

test('defaults to managed identity and requires workload configuration', () => {
  const options = {
    ...WORKLOAD_OPTIONS,
    authMode: undefined,
    jose: { createRemoteJWKSet: () => () => {} },
  };
  for (const [field, value] of [
    ['tenantId', 'invalid'],
    ['audience', undefined],
    ['callerObjectId', 'invalid'],
    ['callerClientId', undefined],
  ]) {
    assert.throws(
      () => createHttpServer({}, { ...options, [field]: value }),
      undefined,
      field,
    );
  }
  assert.doesNotThrow(() => createHttpServer({}, options));
});

test('binds each token version to its tenant-specific issuer and keys', async () => {
  const endpoints = [];
  let version = '2.0';
  const fakeJose = {
    createRemoteJWKSet(url) {
      endpoints.push(url.toString());
      return url.toString();
    },
    decodeJwt: () => ({ ver: version }),
  };
  const verify = async (_token, key, options) => {
    const issuer = version === '2.0'
      ? `https://login.microsoftonline.com/${WORKLOAD_TENANT}/v2.0`
      : `https://sts.windows.net/${WORKLOAD_TENANT}/`;
    assert.equal(key, endpoints[version === '2.0' ? 1 : 0]);
    assert.equal(options.issuer, issuer);
    assert.deepEqual(options.audience, [WORKLOAD_AUDIENCE_ID, WORKLOAD_AUDIENCE]);
    assert.ok(options.requiredClaims.includes('iat'));
    assert.deepEqual(options.algorithms, ['RS256']);
    return {
      payload: {
        iss: issuer, aud: WORKLOAD_AUDIENCE, exp: 9999999999, iat: 1,
        tid: WORKLOAD_TENANT, oid: WORKLOAD_OBJECT, ver: version,
        ...(version === '2.0' ? { azp: WORKLOAD_CLIENT } : { appid: WORKLOAD_CLIENT }),
      },
    };
  };
  const authenticate = createInboundAuthenticator({
    ...WORKLOAD_OPTIONS, jose: fakeJose, jwtVerify: verify,
  });
  assert.deepEqual(endpoints, [
    `https://login.microsoftonline.com/${WORKLOAD_TENANT}/discovery/keys`,
    `https://login.microsoftonline.com/${WORKLOAD_TENANT}/discovery/v2.0/keys`,
  ]);
  const request = {
    headers: { 'x-aiops-workload-authorization': 'Bearer a.b.c' },
    rawHeaders: ['X-AIOps-Workload-Authorization', 'Bearer a.b.c'],
  };
  assert.equal(await authenticate(request), true);
  version = '1.0';
  assert.equal(await authenticate(request), true);
});

test('workload verifier failures fail closed without legacy fallback', async (t) => {
  let verifierCalls = 0;
  const server = await startHttpServer(t, {
    async request() { throw new Error('must not queue'); },
  }, {
    ...WORKLOAD_OPTIONS,
    jose: { decodeJwt: () => ({ ver: '2.0' }) },
    jwks: { '2.0': {} },
    jwtVerify: async () => {
      verifierCalls += 1;
      throw new Error('sensitive verifier failure');
    },
  });
  const result = await postHttpChunks(server, [Buffer.from('{}')], TEST_GATEWAY_ASSERTION, {
    'X-AIOps-Workload-Authorization': 'Bearer a.b.c',
  });
  assert.equal(verifierCalls, 1);
  assert.equal(result.statusCode, 401);
  assert.equal(result.body, '{"error":"unauthorized gateway"}');
});

test('accepts both exact audience forms for either configured form and token version', {
  skip: !jose && 'jose must be installed to run signed-token tests',
}, async (t) => {
  const { publicKey, privateKey } = await jose.generateKeyPair('RS256', { extractable: true });
  const jwk = { ...await jose.exportJWK(publicKey), kid: 'trusted', alg: 'RS256' };
  const keys = jose.createLocalJWKSet({ keys: [jwk] });
  const now = Math.floor(Date.now() / 1000);
  const body = Buffer.from(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/list' }));
  const sign = (claims) => new jose.SignJWT(claims)
    .setProtectedHeader({ alg: 'RS256', kid: 'trusted' }).sign(privateKey);
  let queued = 0;
  for (const configured of [WORKLOAD_AUDIENCE_ID.toUpperCase(), `api://${WORKLOAD_AUDIENCE_ID.toUpperCase()}`]) {
    const server = await startHttpServer(t, {
      async request(payload) {
        queued += 1;
        return JSON.stringify({ jsonrpc: '2.0', id: payload.id, result: {} });
      },
    }, { ...WORKLOAD_OPTIONS, audience: configured, jose, jwks: keys });
    const send = async (claims) => postHttpChunks(server, [body], null, {
      'X-AIOps-Workload-Authorization': `Bearer ${await sign(claims)}`,
    });
    for (const version of ['1.0', '2.0']) {
      const base = {
        ver: version,
        iss: version === '1.0'
          ? `https://sts.windows.net/${WORKLOAD_TENANT}/`
          : `https://login.microsoftonline.com/${WORKLOAD_TENANT}/v2.0`,
        tid: WORKLOAD_TENANT,
        oid: WORKLOAD_OBJECT,
        ...(version === '1.0' ? { appid: WORKLOAD_CLIENT } : { azp: WORKLOAD_CLIENT }),
        iat: now,
        exp: now + 300,
      };
      for (const aud of [WORKLOAD_AUDIENCE_ID, WORKLOAD_AUDIENCE]) {
        assert.equal((await send({ ...base, aud })).statusCode, 200);
      }
      for (const aud of [OTHER_ID, `api://${OTHER_ID}`, `${WORKLOAD_AUDIENCE}/extra`, WORKLOAD_AUDIENCE.toUpperCase()]) {
        assert.equal((await send({ ...base, aud })).statusCode, 401);
      }
      assert.equal((await send({
        ...base,
        aud: WORKLOAD_AUDIENCE_ID,
        iss: version === '1.0'
          ? `https://login.microsoftonline.com/${WORKLOAD_TENANT}/v2.0`
          : `https://sts.windows.net/${WORKLOAD_TENANT}/`,
      })).statusCode, 401);
      assert.equal((await send({
        ...base,
        aud: WORKLOAD_AUDIENCE_ID,
        ...(version === '1.0' ? { azp: OTHER_ID } : { appid: OTHER_ID }),
      })).statusCode, 401);
      assert.equal((await send({
        ...base, aud: WORKLOAD_AUDIENCE_ID, iat: undefined,
      })).statusCode, 401);
    }
  }
  assert.equal(queued, 8);
});

test('verifies signed Entra workload tokens and rejects spoofed callers', {
  skip: !jose && 'jose must be installed to run signed-token tests',
}, async (t) => {
  const { publicKey, privateKey } = await jose.generateKeyPair('RS256', { extractable: true });
  const otherKey = await jose.generateKeyPair('RS256');
  const ecKey = await jose.generateKeyPair('ES256');
  const jwk = { ...await jose.exportJWK(publicKey), kid: 'trusted', alg: 'RS256', use: 'sig' };
  const keys = jose.createLocalJWKSet({ keys: [jwk] });
  const baseClaims = {
    iss: `https://login.microsoftonline.com/${WORKLOAD_TENANT}/v2.0`,
    aud: WORKLOAD_AUDIENCE,
    exp: Math.floor(Date.now() / 1000) + 300,
    iat: Math.floor(Date.now() / 1000),
    tid: WORKLOAD_TENANT,
    oid: WORKLOAD_OBJECT,
    azp: WORKLOAD_CLIENT,
    ver: '2.0',
    idtyp: 'app',
  };
  const sign = async (claims, key = privateKey, header = {}) => new jose.SignJWT(claims)
    .setProtectedHeader({ alg: 'RS256', kid: 'trusted', ...header })
    .sign(key);
  let requests = 0;
  let notifications = 0;
  const server = await startHttpServer(t, {
    async request(payload) {
      requests += 1;
      return JSON.stringify({ jsonrpc: '2.0', id: payload.id, result: {} });
    },
    async notification() {
      notifications += 1;
    },
  }, { ...WORKLOAD_OPTIONS, jose, jwks: keys });
  const body = Buffer.from(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/list' }));
  const call = (token, extraHeaders = {}) => postHttpChunks(server, [body], null, {
    ...(token === null ? {} : { 'X-AIOps-Workload-Authorization': `Bearer ${token}` }),
    ...extraHeaders,
  });
  const valid = await sign(baseClaims);
  assert.equal((await call(valid)).statusCode, 200);
  assert.equal((await call(valid, { 'X-AIOps-Gateway-Assertion': TEST_GATEWAY_ASSERTION })).statusCode, 200);
  const notification = Buffer.from(JSON.stringify({
    jsonrpc: '2.0',
    method: 'notifications/initialized',
  }));
  assert.equal((await postHttpChunks(server, [notification], null, {
    'X-AIOps-Workload-Authorization': `Bearer ${valid}`,
  })).statusCode, 202);
  const v1 = { ...baseClaims, ver: '1.0', iss: `https://sts.windows.net/${WORKLOAD_TENANT}/`, appid: WORKLOAD_CLIENT };
  delete v1.azp;
  delete v1.idtyp;
  assert.equal((await call(await sign(v1))).statusCode, 200);

  const cases = [
    ['wrong tenant', { tid: OTHER_ID }],
    ['wrong issuer', { iss: `https://login.microsoftonline.com/${OTHER_ID}/v2.0` }],
    ['wrong audience', { aud: `api://${OTHER_ID}` }],
    ['audience array', { aud: [WORKLOAD_AUDIENCE] }],
    ['wrong object', { oid: OTHER_ID }],
    ['wrong client', { azp: OTHER_ID }],
    ['conflicting v1 client claim', { appid: OTHER_ID }],
    ['delegated scope even with spoofed object', { scp: 'access_as_user' }],
    ['empty delegated scope', { scp: '' }],
    ['user token type', { idtyp: 'user' }],
    ['expired', { exp: Math.floor(Date.now() / 1000) - 1 }],
    ['future not-before', { nbf: Math.floor(Date.now() / 1000) + 300 }],
    ['missing expiration', { exp: undefined }],
    ['missing issued-at', { iat: undefined }],
    ['non-numeric issued-at', { iat: 'not-a-number' }],
    ['future issued-at', { iat: Math.floor(Date.now() / 1000) + 300 }],
    ['unsupported version', { ver: '3.0' }],
    ['v1 issuer with v2 version', { iss: `https://sts.windows.net/${WORKLOAD_TENANT}/` }],
    ['v1 without appid', { ...v1, appid: undefined }],
  ];
  for (const [name, claims] of cases) {
    const result = await call(await sign({ ...baseClaims, ...claims }));
    assert.equal(result.statusCode, 401, name);
    assert.equal(result.body, '{"error":"unauthorized gateway"}', name);
  }
  assert.equal((await call(await sign(baseClaims, otherKey.privateKey))).statusCode, 401);
  assert.equal((await call(await sign({ ...baseClaims, oid: OTHER_ID }), {
    'X-AIOps-Gateway-Assertion': TEST_GATEWAY_ASSERTION,
  })).statusCode, 401);
  assert.equal((await call(await sign(baseClaims, privateKey, { kid: 'unknown' }))).statusCode, 401);
  const wrongAlgorithm = await new jose.SignJWT(baseClaims)
    .setProtectedHeader({ alg: 'ES256', kid: 'trusted' }).sign(ecKey.privateKey);
  assert.equal((await call(wrongAlgorithm)).statusCode, 401);
  assert.equal((await call(null, { Authorization: `Bearer ${valid}` })).statusCode, 401);
  assert.equal((await call(null, { 'X-AIOps-Gateway-Assertion': TEST_GATEWAY_ASSERTION })).statusCode, 401);
  assert.equal((await call('not-a-token')).statusCode, 401);
  assert.equal((await call(null, {
    'X-AIOps-Workload-Authorization': [`Bearer ${valid}`, `Bearer ${valid}`],
  })).statusCode, 401);
  assert.equal(requests, 3);
  assert.equal(notifications, 1);
});

test('buffers request data safely while asynchronous workload verification runs', {
  skip: !jose && 'jose must be installed to run signed-token tests',
}, async (t) => {
  const { publicKey, privateKey } = await jose.generateKeyPair('RS256', { extractable: true });
  const jwk = { ...await jose.exportJWK(publicKey), kid: 'trusted', alg: 'RS256' };
  const localKeys = jose.createLocalJWKSet({ keys: [jwk] });
  const token = await new jose.SignJWT({
    iss: `https://login.microsoftonline.com/${WORKLOAD_TENANT}/v2.0`,
    aud: WORKLOAD_AUDIENCE,
    exp: Math.floor(Date.now() / 1000) + 60,
    iat: Math.floor(Date.now() / 1000),
    tid: WORKLOAD_TENANT,
    oid: WORKLOAD_OBJECT,
    azp: WORKLOAD_CLIENT,
    ver: '2.0',
  }).setProtectedHeader({ alg: 'RS256', kid: 'trusted' }).sign(privateKey);
  let received;
  const server = await startHttpServer(t, {
    async request(payload) {
      received = payload;
      return JSON.stringify({ jsonrpc: '2.0', id: payload.id, result: {} });
    },
  }, {
    ...WORKLOAD_OPTIONS,
    jose,
    jwks: async (...args) => {
      await new Promise((resolve) => setTimeout(resolve, 20));
      return localKeys(...args);
    },
  });
  const encoded = Buffer.from(JSON.stringify({
    jsonrpc: '2.0', id: 1, method: 'tools/call', params: { query: '😀' },
  }));
  const index = encoded.indexOf(Buffer.from('😀'));
  const result = await postHttpChunks(server, [
    encoded.subarray(0, index + 2), encoded.subarray(index + 2),
  ], null, { 'X-AIOps-Workload-Authorization': `Bearer ${token}` });
  assert.equal(result.statusCode, 200);
  assert.equal(received.params.query, '😀');
});

test('fails closed on verifier errors without leaking tokens or claims', {
  skip: !jose && 'jose must be installed to run signed-token tests',
}, async (t) => {
  const { privateKey } = await jose.generateKeyPair('RS256');
  const now = Math.floor(Date.now() / 1000);
  const token = await new jose.SignJWT({
    ver: '2.0',
    iss: `https://login.microsoftonline.com/${WORKLOAD_TENANT}/v2.0`,
    aud: WORKLOAD_AUDIENCE,
    tid: WORKLOAD_TENANT,
    oid: WORKLOAD_OBJECT,
    azp: WORKLOAD_CLIENT,
    iat: now,
    exp: now + 60,
  })
    .setProtectedHeader({ alg: 'RS256', kid: 'trusted' })
    .sign(privateKey);
  let keyRequests = 0;
  const server = await startHttpServer(t, {
    async request() { throw new Error('must not queue'); },
  }, {
    ...WORKLOAD_OPTIONS,
    jose,
    jwks: () => {
      keyRequests += 1;
      throw new Error('provider contains sensitive data');
    },
  });
  const result = await postHttpChunks(server, [Buffer.from('{}')], null, {
    'X-AIOps-Workload-Authorization': `Bearer ${token}`,
  });
  assert.equal(result.statusCode, 401);
  assert.equal(result.body, '{"error":"unauthorized gateway"}');
  assert.equal(keyRequests, 1);
});
