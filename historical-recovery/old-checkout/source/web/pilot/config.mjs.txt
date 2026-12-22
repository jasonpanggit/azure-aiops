/** Accept only an HTTPS origin, never credentials, path, query, or fragment. */
export function validDedicatedApiBase(value) {
  if (typeof value !== "string" || !/^https:\/\/[^/?#\\@\s]+\/?$/.test(value)) return false;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && Boolean(url.hostname)
      && !url.username && !url.password && url.pathname === "/"
      && !url.search && !url.hash;
  } catch {
    return false;
  }
}

/** Require an independently verified production origin and a distinct pilot origin. */
export function distinctApiOrigins(pilot, production) {
  return validDedicatedApiBase(pilot) && validDedicatedApiBase(production)
    && new URL(pilot).origin !== new URL(production).origin;
}
