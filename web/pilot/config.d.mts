/** Accept only an HTTPS origin, never credentials, path, query, or fragment. */
export function validDedicatedApiBase(value: unknown): value is string;
/** Require an independently verified production origin and a distinct pilot origin. */
export function distinctApiOrigins(pilot: unknown, production: unknown): boolean;
