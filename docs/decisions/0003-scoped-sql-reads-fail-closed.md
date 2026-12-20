# 0003. Inventory reads are scoped in SQL and fail closed

Status: Accepted.

## Context

Inventory pages and exports must respect the caller's scope (subscription and the other grantable dimensions). Filtering in memory after reading everything was slow and made it easy for an unsupported dimension to be silently ignored, which would widen what a caller could see.

## Decision

- Reads are served from the published SQL product, with the caller's scope applied through the shared `scope_predicate` module and a cache key derived from the full effective scope.
- A query that cannot be answered faithfully fails closed instead of returning a widened or partial result. Examples on `main`: a table scope above the row bound fails before any row is read; identities that SQL grouping cannot mirror (non-ASCII) fail closed.
- Dimensions that cannot be attributed to a row are represented explicitly rather than ignored (the SQL router documents that every dimension is representable, including unattributable ones and unsatisfiable scopes).

## Consequences

- A scope dimension must never be dropped because it is unsupported; doing so would widen authorization. Add support, or let the request fail closed.
- Caches and memos must be keyed by the full effective scope.
- Absent and out-of-scope lookups should look the same to the caller.

## Evidence

- Pull requests: #490 (characterize scope behaviour before moving scopes to SQL), #492 (warn when a scope dimension cannot be attributed), #494 (serve unattributable and environment scope dimensions from SQL), #499 (serve SQL-routed responses without the in-memory service).
- `src/intelligence/inventory/scope_predicate.py`, `src/intelligence/inventory/sql_routing.py`, `src/intelligence/inventory/query_adapter.py`, `src/intelligence/inventory/product_reader.py`.
- Phase 03.7 UAT test 3 (filters and pagination applied in SQL).
