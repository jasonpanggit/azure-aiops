# Isolated Data Agent pilot

This is a separate Next.js project, not a mode of the Operations web app.
Its only application routes are `/` (redirect and MSAL callback) and
`/data-agent-pilot`. It does not import the Operations shell or API client.
Its preparation/single-submit client lives in `pilot/data-agent-delegation.ts`;
the production delegation client remains unchanged. Only pure claims handling
is shared, so the pilot cannot inherit production query or challenge retries.
The registered root handles query or fragment MSAL callbacks in place before
redirecting ordinary visits to the pilot page.
Scope selection is fixed to an empty, unrestricted request; the server's
existing grant and Fabric permissions remain authoritative.

The pilot image uses `web/Dockerfile.pilot` and the `web` build context. It
requires the existing, authorized `NEXT_PUBLIC_ENTRA_CLIENT_ID`,
`NEXT_PUBLIC_ENTRA_TENANT_ID`, `NEXT_PUBLIC_ENTRA_API_SCOPE` and
`NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE`, plus
`NEXT_PUBLIC_DATA_AGENT_API_BASE_URL` as a dedicated HTTPS origin. It also
requires `DATA_AGENT_PRODUCTION_API_ORIGIN`, independently verified from
non-secret production metadata in WP0, **at build time only**. Build config
rejects missing, invalid, or equal pilot and production origins. The
production origin is not exposed as a `NEXT_PUBLIC_` value or used for
requests. Verification must bind both origin values to the real deployments;
string comparison cannot establish endpoint ownership or prevent DNS aliases.

The exact staged root URL must already be registered for SPA redirect and
logout. The server must allow the staged origin and `Authorization`,
`X-AIops-Data-Agent-Authorization`, and `Content-Type`, and expose
`WWW-Authenticate` for claims challenges. No image build, deployment,
registration change, or live validation is authorized by this source alone.
Sign-in and token challenges use popups and MSAL memory storage rather than
persistent browser token storage; a page reload requires a new sign-in.
Before release, WP3 must validate the exact built image, route/static-asset
allowlist, bundle and callback behavior, and WP0 must verify both origins.
