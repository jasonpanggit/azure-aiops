const MAX_CLAIMS_BYTES = 4096;
const MAX_HEADER_LENGTH = 6000;
const CAPABILITY_CLAIM = '"xms_cc":{"values":["cp1"]}';

type JsonValue = null | boolean | number | string | JsonValue[] | JsonObject;
type JsonObject = { [key: string]: JsonValue };

function isObject(value: JsonValue): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function hasLoneSurrogate(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const character = value.charCodeAt(index);
    if (character >= 0xd800 && character <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return true;
      index += 1;
    } else if (character >= 0xdc00 && character <= 0xdfff) {
      return true;
    }
  }
  return false;
}

function bounded(text: string): boolean {
  return text.length <= MAX_CLAIMS_BYTES && new TextEncoder().encode(text).length <= MAX_CLAIMS_BYTES;
}

function sameJson(left: JsonValue, right: JsonValue): boolean {
  if (Array.isArray(left) || Array.isArray(right)) {
    return Array.isArray(left) && Array.isArray(right)
      && left.length === right.length && left.every((item, index) => sameJson(item, right[index]));
  }
  if (isObject(left) || isObject(right)) {
    return isObject(left) && isObject(right)
      && Object.keys(left).length === Object.keys(right).length
      && Object.keys(left).every((key) => Object.prototype.hasOwnProperty.call(right, key) && sameJson(left[key], right[key]));
  }
  return left === right;
}

function compatibleCapability(accessToken: JsonObject): boolean {
  if (!Object.prototype.hasOwnProperty.call(accessToken, "xms_cc")) return true;
  const capability = accessToken.xms_cc;
  return Boolean(
    capability && isObject(capability)
    && !Object.keys(capability).some((key) => key !== "values" && key !== "essential")
    && (capability.essential === undefined || typeof capability.essential === "boolean")
    && Array.isArray(capability.values)
    && capability.values.length > 0
    && !capability.values.some((item) => typeof item !== "string" || !item)
    && new Set(capability.values).size === capability.values.length
    && capability.values.includes("cp1")
  );
}

function parseClaims(text: string, accessOnly = true): { claims: JsonObject; accessTokenEnd: number } {
  let position = 0;
  let accessTokenEnd = -1;
  const invalid = (): never => { throw new Error("Invalid claims"); };
  const whitespace = () => {
    while (" \t\r\n".includes(text[position] ?? "\0")) position += 1;
  };
  const string = (): string => {
    const start = position;
    if (text[position++] !== '"') return invalid();
    while (position < text.length) {
      const character = text[position++];
      if (character === '"') {
        const value: unknown = JSON.parse(text.slice(start, position));
        if (typeof value !== "string" || hasLoneSurrogate(value)) {
          return invalid();
        }
        return value;
      }
      if (character === "\\") position += 1;
    }
    return invalid();
  };
  const value = (depth: number, captureAccessToken = false): JsonValue => {
    if (depth > 32) return invalid();
    whitespace();
    if (text[position] === "{") {
      position += 1;
      const object: JsonObject = Object.create(null) as JsonObject;
      const keys = new Set<string>();
      whitespace();
      if (text[position] !== "}") {
        while (true) {
          whitespace();
          const key = string();
          if (keys.has(key) || key === "__proto__" || key === "constructor" || key === "prototype") return invalid();
          keys.add(key);
          whitespace();
          if (text[position++] !== ":") return invalid();
          object[key] = value(depth + 1, depth === 0 && key === "access_token");
          whitespace();
          if (text[position] !== ",") break;
          position += 1;
        }
      }
      if (captureAccessToken) accessTokenEnd = position;
      if (text[position++] !== "}") return invalid();
      return object;
    }
    if (text[position] === "[") {
      position += 1;
      const array: JsonValue[] = [];
      whitespace();
      if (text[position] !== "]") {
        while (true) {
          array.push(value(depth + 1));
          whitespace();
          if (text[position] !== ",") break;
          position += 1;
        }
      }
      if (text[position++] !== "]") return invalid();
      return array;
    }
    if (text[position] === '"') return string();
    for (const [literal, parsed] of [["true", true], ["false", false], ["null", null]] as const) {
      if (text.startsWith(literal, position)) {
        position += literal.length;
        return parsed;
      }
    }
    const match = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/.exec(text.slice(position));
    if (!match) return invalid();
    position += match[0].length;
    const parsed = Number(match[0]);
    // MSAL reserializes claims; reject numbers it could alter through JS rounding.
    if (!/^-?(?:0|[1-9]\d*)$/.test(match[0]) || !Number.isSafeInteger(parsed)) return invalid();
    return parsed;
  };

  const parsed = value(0);
  whitespace();
  if (position !== text.length || !isObject(parsed)) return invalid();
  const sections = Object.keys(parsed);
  if (accessOnly) {
    const accessToken = parsed.access_token;
    if (
      sections.length !== 1 || !accessToken || !isObject(accessToken)
      || Object.keys(accessToken).length === 0 || accessTokenEnd < 0
    ) return invalid();
  } else {
    if (sections.length === 0 || sections.some((key) => key !== "access_token" && key !== "id_token")) return invalid();
    if (sections.some((key) => !isObject(parsed[key]))) return invalid();
  }
  return { claims: parsed, accessTokenEnd };
}

/**
 * Combine nonconflicting claims from MSAL or the API without dropping either
 * provider's requirements; capability requests are limited to the dedicated audience.
 * An initial client-only cp1 request can be extended by the first provider.
 */
export function mergeDelegationTokenClaims(
  existing: string | null,
  incoming: string,
  dedicated: boolean,
  clientCapabilityOnly = false,
): string | null {
  try {
    if (!bounded(incoming) || (existing !== null && !bounded(existing))) return null;
    const additional = parseClaims(incoming, false).claims;
    const combined = existing === null
      ? Object.create(null) as JsonObject
      : parseClaims(existing, false).claims;
    for (const claims of [combined, additional]) {
      for (const section of Object.keys(claims)) {
        const sectionClaims = claims[section] as JsonObject;
        if (section === "access_token" && dedicated) {
          if (!compatibleCapability(sectionClaims)) return null;
        } else if (Object.prototype.hasOwnProperty.call(sectionClaims, "xms_cc")) {
          return null;
        }
      }
    }
    for (const section of Object.keys(additional)) {
      if (!Object.prototype.hasOwnProperty.call(combined, section)) {
        combined[section] = Object.create(null) as JsonObject;
      }
      const target = combined[section] as JsonObject;
      const source = additional[section] as JsonObject;
      for (const key of Object.keys(source)) {
        if (Object.prototype.hasOwnProperty.call(target, key) && !sameJson(target[key], source[key])) {
          const initialCapability = dedicated && clientCapabilityOnly && section === "access_token"
            && key === "xms_cc" && sameJson(target[key], { values: ["cp1"] });
          if (!initialCapability) return null;
        }
        target[key] = source[key];
      }
    }
    if (dedicated) {
      if (!Object.prototype.hasOwnProperty.call(combined, "access_token")) {
        combined.access_token = Object.create(null) as JsonObject;
      }
      const accessToken = combined.access_token as JsonObject;
      if (!Object.prototype.hasOwnProperty.call(accessToken, "xms_cc")) {
        accessToken.xms_cc = { values: ["cp1"] };
      }
    }
    const merged = JSON.stringify(combined);
    return bounded(merged) ? merged : null;
  } catch {
    return null;
  }
}

/**
 * Validate an API challenge and preserve its constraints while requesting cp1.
 * Returns null for ambiguous, untrusted, oversized, or conflicting challenges.
 */
export function delegationClaimsFromChallenge(header: string | null, tenant: string): string | null {
  if (!header || header.length > MAX_HEADER_LENGTH || !/^[\x20-\x7e]+$/.test(header)) return null;
  const scheme = /^Bearer +/i.exec(header);
  if (!scheme) return null;

  const fields = new Map<string, string>();
  const directive = /^([A-Za-z][A-Za-z0-9_-]*) *= *"([^"\\\x00-\x1f\x7f]*)" *(,|$)/;
  let position = scheme[0].length;
  while (position < header.length) {
    while (header[position] === " ") position += 1;
    const match = directive.exec(header.slice(position));
    if (!match) return null;
    const name = match[1].toLowerCase();
    if (fields.has(name)) return null;
    fields.set(name, match[2]);
    position += match[0].length;
    if (match[3] === "," && !header.slice(position).trim()) return null;
  }
  if (
    fields.size !== 4
    || fields.get("realm") !== tenant
    || fields.get("authorization_uri") !== `https://login.microsoftonline.com/${tenant}/oauth2/v2.0/authorize`
    || fields.get("error") !== "insufficient_claims"
  ) return null;

  const encoded = fields.get("claims");
  if (
    !encoded
    || encoded.length > 4 * Math.ceil(MAX_CLAIMS_BYTES / 3)
    || !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(encoded)
  ) return null;

  try {
    const binary = atob(encoded);
    if (binary.length > MAX_CLAIMS_BYTES || btoa(binary) !== encoded) return null;
    const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
    const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    const { claims, accessTokenEnd } = parseClaims(text);
    const accessToken = claims.access_token as JsonObject;
    if (Object.prototype.hasOwnProperty.call(accessToken, "xms_cc")) {
      return compatibleCapability(accessToken) ? text : null;
    }
    const merged = `${text.slice(0, accessTokenEnd)},${CAPABILITY_CLAIM}${text.slice(accessTokenEnd)}`;
    return bounded(merged) ? merged : null;
  } catch {
    return null;
  }
}
