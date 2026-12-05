import { describe, expect, it } from "vitest";
import { delegationClaimsFromChallenge, mergeDelegationTokenClaims } from "./data-agent-claims";

const tenant = "22222222-2222-2222-2222-222222222222";
const authorizationUri = `https://login.microsoftonline.com/${tenant}/oauth2/v2.0/authorize`;
const encode = (value: string) => Buffer.from(value, "utf8").toString("base64");
const headerFor = (claims: string) => `Bearer realm="${tenant}", authorization_uri="${authorizationUri}", error="insufficient_claims", claims="${encode(claims)}"`;

describe("delegation claims challenges", () => {
  it("combines independent provider constraints without replacing either", () => {
    const existing = '{"access_token":{"policy":{"essential":true,"values":["one"]},"xms_cc":{"values":["cp1"]}}}';
    const incoming = '{"access_token":{"policy":{"values":["one"],"essential":true},"acrs":{"value":"two"}}}';
    const merged = mergeDelegationTokenClaims(existing, incoming, true);
    expect(merged && JSON.parse(merged)).toEqual({
      access_token: {
        policy: { essential: true, values: ["one"] },
        acrs: { value: "two" },
        xms_cc: { values: ["cp1"] },
      },
    });
  });

  it("fails closed when provider requirements conflict or the combined request is too large", () => {
    const existing = '{"access_token":{"policy":{"value":"one"},"xms_cc":{"values":["cp1"]}}}';
    const conflicting = '{"access_token":{"policy":{"value":"two"}}}';
    const large = `{"access_token":{"second":{"value":"${"x".repeat(4050)}"}}}`;
    expect(mergeDelegationTokenClaims(existing, conflicting, true)).toBeNull();
    expect(mergeDelegationTokenClaims(existing, large, true)).toBeNull();
  });

  it("preserves primary-audience provider constraints without requesting cp1", () => {
    const incoming = '{"access_token":{"policy":{"value":"one"}}}';
    expect(JSON.parse(mergeDelegationTokenClaims(null, incoming, false)!)).toEqual(JSON.parse(incoming));
    expect(mergeDelegationTokenClaims(null, '{"access_token":{"xms_cc":{"values":["cp1"]}}}', false)).toBeNull();
  });

  it("preserves provider ID-token constraints while keeping cp1 on the dedicated access token", () => {
    const incoming = '{"id_token":{"auth_time":{"essential":true}}}';
    const dedicated = mergeDelegationTokenClaims('{"access_token":{"xms_cc":{"values":["cp1"]}}}', incoming, true);
    expect(dedicated && JSON.parse(dedicated)).toEqual({
      access_token: { xms_cc: { values: ["cp1"] } },
      id_token: { auth_time: { essential: true } },
    });
    expect(JSON.parse(mergeDelegationTokenClaims(null, incoming, false)!)).toEqual(JSON.parse(incoming));
    expect(mergeDelegationTokenClaims(null, '{"id_token":{"xms_cc":{"values":["cp1"]}}}', true)).toBeNull();
  });

  it("adds cp1 without changing the provider's other constraints", () => {
    const source = '{"access_token":{"polids":{"essential":true,"values":["policy-1"]},"acrs":{"value":"required"}}}';
    const result = delegationClaimsFromChallenge(headerFor(source), tenant);
    expect(result).not.toBeNull();
    expect(JSON.parse(result!)).toEqual({
      access_token: {
        polids: { essential: true, values: ["policy-1"] },
        acrs: { value: "required" },
        xms_cc: { values: ["cp1"] },
      },
    });
    expect(result).toContain('"polids":{"essential":true,"values":["policy-1"]}');
  });

  it("preserves an existing compatible capability requirement exactly", () => {
    const source = '{"access_token":{"xms_cc":{"essential":true,"values":["cp1","other"]},"test":{"value":"é"}}}';
    expect(delegationClaimsFromChallenge(headerFor(source), tenant)).toBe(source);
    const initial = '{"access_token":{"xms_cc":{"values":["cp1"]}}}';
    const merged = mergeDelegationTokenClaims(initial, source, true, true);
    expect(merged && JSON.parse(merged)).toEqual(JSON.parse(source));
    expect(mergeDelegationTokenClaims(initial, source, true)).toBeNull();
  });

  it.each([
    '{"access_token":{"xms_cc":null}}',
    '{"access_token":{"xms_cc":"cp1"}}',
    '{"access_token":{"xms_cc":{"values":["other"]}}}',
    '{"access_token":{"xms_cc":{"values":["cp1","cp1"]}}}',
    '{"access_token":{"xms_cc":{"values":["cp1",2]}}}',
    '{"access_token":{"xms_cc":{"values":["cp1"],"essential":"true"}}}',
    '{"access_token":{"xms_cc":{"value":"cp1"}}}',
    '{"access_token":{"xms_cc":{"values":["cp1"],"unknown":true}}}',
  ])("rejects conflicting or malformed xms_cc: %s", (source) => {
    expect(delegationClaimsFromChallenge(headerFor(source), tenant)).toBeNull();
  });

  it.each([
    '{"access_token":{}}',
    '{"access_token":[]}',
    '{"access_token":{"policy":{}},"id_token":{}}',
    '{"access_token":{"policy":{},"policy":{"value":"other"}}}',
    '{"access_token":{"policy":{"value":1,"value":2}}}',
    '{"access_token":{"xms_cc":{"values":["cp1"],"values":["other"]}}}',
    '{"access_token":{"__proto__":{"value":"other"}}}',
    '{"access_token":{"policy":NaN}}',
    '{"access_token":{"policy":Infinity}}',
    '{"access_token":{"policy":9007199254740993}}',
    '{"access_token":{"policy":0.5}}',
    '{"access_token":{"policy":1e-10000}}',
    '{"access_token":{"policy":1.000000000000000000001}}',
    '{"access_token":{"policy":"\\ud800"}}',
    '{"access_token":{"policy":{},}}',
    '{"access_token":{"policy":{}}',
  ])("rejects ambiguous or malformed JSON: %s", (source) => {
    expect(delegationClaimsFromChallenge(headerFor(source), tenant)).toBeNull();
  });

  it("enforces the 4096 decoded-byte bound, including multibyte UTF-8", () => {
    const prefix = '{"access_token":{"xms_cc":{"values":["cp1"]},"policy":{"value":"';
    const suffix = '"}}}';
    const source = prefix + "é" + "x".repeat(4096 - Buffer.byteLength(prefix + "é" + suffix)) + suffix;
    expect(Buffer.byteLength(source)).toBe(4096);
    expect(delegationClaimsFromChallenge(headerFor(source), tenant)).toBe(source);
    expect(delegationClaimsFromChallenge(headerFor(source.replace("é", "éx")), tenant)).toBeNull();
  });

  it("also bounds the merged request when adding cp1", () => {
    const prefix = '{"access_token":{"policy":{"value":"';
    const suffix = '"}}}';
    const source = prefix + "x".repeat(4096 - Buffer.byteLength(prefix + suffix)) + suffix;
    expect(Buffer.byteLength(source)).toBe(4096);
    expect(delegationClaimsFromChallenge(headerFor(source), tenant)).toBeNull();
  });

  it.each([
    (valid: string) => valid.replace(/^Bearer/, "Basic"),
    (valid: string) => valid.replace(tenant, "33333333-3333-3333-3333-333333333333"),
    (valid: string) => valid.replace("login.microsoftonline.com", "login.microsoftonline.com.evil.example"),
    (valid: string) => valid.replace("https://", "http://"),
    (valid: string) => valid.replace("/authorize", "/authorize?other=1"),
    (valid: string) => valid.replace("insufficient_claims", "invalid_token"),
    (valid: string) => `${valid}, claims="e30="`,
    (valid: string) => `${valid}, realm="${tenant}"`,
    (valid: string) => `${valid}, Bearer realm="${tenant}"`,
    (valid: string) => `${valid},`,
    (valid: string) => valid.replace(/claims="[^"]+"/, 'claims="not-base64!"'),
    (valid: string) => valid.replace(/claims="[^"]+"/, 'claims="/w=="'),
    (valid: string) => valid.replace(/claims="[^"]+"/, 'claims="e30"'),
    (valid: string) => valid.replace("Bearer", "Bearer\n"),
  ])("rejects untrusted or ambiguous authentication headers", (alter) => {
    const valid = headerFor('{"access_token":{"policy":{"value":"required"}}}');
    expect(delegationClaimsFromChallenge(alter(valid), tenant)).toBeNull();
  });
});
