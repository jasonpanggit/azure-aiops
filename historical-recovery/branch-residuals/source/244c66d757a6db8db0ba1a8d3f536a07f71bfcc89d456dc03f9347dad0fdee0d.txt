"use client";

import { Suspense, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { EvidenceBar } from "@/components/ui/EvidenceBar";
import { PageHeader } from "@/components/ui/PageHeader";
import { StatePanel } from "@/components/ui/StatePanel";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { StructuredData } from "@/components/ui/StructuredData";
import { TablePagination } from "@/components/ui/TablePagination";
import { useScope } from "@/lib/scope-context";
import { contextApi, SUPPORTED_SEARCH_PHRASES } from "@/lib/services";
import { useTablePagination } from "@/lib/use-table-pagination";
import type { Envelope, SearchResult } from "@/lib/types";

type SearchRecord = Record<string, unknown>;

function recordsFrom(result: SearchResult): SearchRecord[] {
  if (Array.isArray(result.results)) return result.results;
  if (Array.isArray(result.items)) return result.items;
  return [];
}

function textValue(record: SearchRecord, keys: string[], fallback = "Not observed"): string {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value;
    if (typeof value === "number" || typeof value === "boolean") return String(value);
  }
  return fallback;
}

function navigationFor(record: SearchRecord): { href: string; label: string } {
  const entityType = textValue(record, ["entity_type", "entityType", "kind", "type"], "record");
  const id = textValue(record, ["id", "resource_id", "incident_id", "name"], "");
  const encoded = encodeURIComponent(id);
  const normalized = entityType.toLowerCase();
  if (normalized.includes("incident") || normalized.includes("situation")) {
    return { href: `/situations/${encoded}`, label: "Open situation" };
  }
  if (normalized.includes("vulnerability") || normalized.includes("cve")) {
    return { href: `/exposure/cves/${encoded}`, label: "Open exposure" };
  }
  if (normalized.includes("businessservice") || normalized.includes("business service")) {
    return { href: `/services/${encoded}`, label: "Open service" };
  }
  return { href: `/investigate?type=${encodeURIComponent(entityType)}&value=${encoded}`, label: "Open authorized context" };
}

function keyAttributes(record: SearchRecord): Array<[string, string]> {
  const excluded = new Set([
    "id", "name", "title", "display_name", "entity_type", "entityType", "kind", "type",
    "resource_id", "incident_id", "subscription_id", "subscription_connection", "environment",
    "source", "source_engine", "source_table", "freshness", "observed_at", "live_observed_at",
    "ingested_at", "timestamp", "provenance", "properties", "payload_json",
  ]);
  return Object.entries(record)
    .filter(([key, value]) => !excluded.has(key) && value !== null && value !== undefined && typeof value !== "object")
    .slice(0, 4)
    .map(([key, value]) => [key.replaceAll("_", " "), String(value)]);
}

function scopeLabel(scope: Record<string, string[]>): string {
  const values = Object.entries(scope).flatMap(([dimension, entries]) =>
    entries.map((entry) => `${dimension.replaceAll("_", " ")}: ${entry}`),
  );
  return values.join(", ") || "Current authorized scope";
}

/**
 * Intent-driven search that presents semantic entities instead of raw payloads.
 *
 * Copilot disposition (Plan 11-16): `excluded`. Search is a pure
 * navigation/query aggregation surface -- Phase 11 defines no stable retained
 * evidence snapshot contract for search results, so this page renders no shared
 * Copilot launcher and carries no page adapter. Results deep-link to eligible
 * detail pages (situations, exposure, services, guided investigation) where a
 * reviewed adapter carries the evidence instead. Adding a stable retained
 * search-result snapshot later would require promoting this route to
 * `integrated` in the disposition registry (D-03).
 */
export default function SearchPage() {
  return (
    <Suspense fallback={null}>
      <SearchPageContent />
    </Suspense>
  );
}

function SearchPageContent() {
  const params = useSearchParams();
  const { scope } = useScope();
  const [query, setQuery] = useState(params.get("q") || "");
  const [envelope, setEnvelope] = useState<Envelope<SearchResult> | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const records = useMemo(() => envelope ? recordsFrom(envelope.data) : [], [envelope]);
  const paging = useTablePagination(records);

  // Other pages (e.g. Identity) deep-link here with a principal or
  // credential identifier via ?q=; run that search once on arrival.
  useEffect(() => {
    const initial = params.get("q");
    if (initial?.trim()) {
      runSearch(initial);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function runSearch(value = query) {
    if (!value.trim() || loading) return;
    setQuery(value);
    setLoading(true);
    setError("");
    setEnvelope(null);
    paging.setPage(0);
    try {
      setEnvelope(await contextApi.search(value, scope));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Search failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="page-container operational-page search-workspace">
      <PageHeader
        eyebrow="Operational discovery"
        title="Find authorized records"
        description="Use a supported operational intent to find scoped entities, understand how they were interpreted, and open the context you are authorized to see."
      />
      <nav className="section-nav" aria-label="Search sections">
        <a href="#search-intent">Search intent</a>
        {!error && !loading && envelope && <a href="#search-records">Authorized records</a>}
      </nav>
      <section id="search-intent" className="search-hero card" aria-labelledby="search-intent-heading">
        <h2 id="search-intent-heading">Search intent</h2>
        <p className="search-intent-help">Choose a supported suggestion or enter an operational question.</p>
        <form className="search-hero-form" aria-label="Find authorized records" onSubmit={(event) => { event.preventDefault(); runSearch(); }}>
          <input
            className="form-control"
            aria-label="Operational search intent"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Find production applications, failed patches, or missing ownership"
          />
          <button type="submit" className="button button-primary" disabled={loading || !query.trim()}>
            {loading ? "Finding records…" : "Find authorized records"}
          </button>
        </form>
        <div className="search-suggestions">
          <span>Try</span>
          {SUPPORTED_SEARCH_PHRASES.slice(0, 5).map((phrase) => (
            <button className="button button-secondary" type="button" key={phrase} onClick={() => runSearch(phrase)} disabled={loading}>
              {phrase}
            </button>
          ))}
        </div>
      </section>
      {envelope && (
        <EvidenceBar
          evidence={envelope.evidence}
          knowledgeVersion={envelope.knowledge_version}
          warnings={envelope.warnings}
        />
      )}

      {error && (
        <StatePanel
          title={error.toLowerCase().includes("supported") ? "Unsupported search intent" : "Search is unavailable"}
          message={error.toLowerCase().includes("supported") ? "This request is not one of the supported operational intents. Choose a supported intent below." : error}
          tone="error"
        />
      )}
      {!error && loading && <StatePanel title="Searching operational context" message="Applying the intent to the current scope." tone="loading" />}
      {!error && !loading && envelope && (
        <section id="search-records" className="search-results" aria-labelledby="search-records-heading">
          <div className="section-heading">
            <div>
              <h2 id="search-records-heading">Authorized records</h2>
              <p>Interpreted as <StatusBadge label={envelope.data.intent} tone="info" compact /></p>
            </div>
            <span>{records.length} loaded records</span>
          </div>
          {envelope.data.truncated && <p className="search-coverage-warning" role="status">Source results are truncated. Refine the intent to narrow the returned records.</p>}
          {records.length === 0 ? (
            <StatePanel title="No authorized records found" message="The request was understood, but no entities matched the current operating scope." />
          ) : (
            <div className="search-result-grid">
              {paging.pageRows.map((result, index) => {
                const entityType = textValue(result, ["entity_type", "entityType", "kind", "type"], "Operational record");
                const title = textValue(result, ["title", "name", "display_name", "resource_name", "id"], "Untitled record");
                const id = textValue(result, ["id", "resource_id", "incident_id"], "ID unavailable");
                const navigation = navigationFor(result);
                const attributes = keyAttributes(result);
                const source = textValue(result, ["source", "source_engine", "source_table"], envelope.evidence[0]?.source_engine ?? envelope.evidence[0]?.source_table ?? "Source unavailable");
                const freshness = textValue(result, ["freshness", "observed_at", "live_observed_at", "timestamp"], envelope.evidence[0]?.freshness ?? envelope.evidence[0]?.timestamp ?? "Freshness unavailable");
                return (
                <article className="card search-result-card" key={`${id}-${index}`}>
                  <div className="card-body">
                    <div className="search-result-heading">
                      <StatusBadge label={entityType} tone="info" compact />
                      <span className="search-result-scope">{textValue(result, ["subscription_id", "subscription_connection", "environment"], scopeLabel(envelope.scope))}</span>
                    </div>
                    <h3>{title}</h3>
                    <code className="search-result-id" title={id}>{id}</code>
                    <dl className="search-result-facts">
                      <div><dt>Source</dt><dd>{source}</dd></div>
                      <div><dt>Freshness</dt><dd>{freshness}</dd></div>
                      {attributes.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}
                    </dl>
                    <Link className="button button-secondary search-result-link" href={navigation.href}>{navigation.label} <span aria-hidden="true">→</span></Link>
                    <details className="search-result-raw">
                      <summary>View raw structured data</summary>
                      <div className="search-raw-data" tabIndex={0} role="region" aria-label="Structured search record">
                        <StructuredData value={result} />
                      </div>
                    </details>
                  </div>
                </article>
                );
              })}
            </div>
          )}
          {records.length > 0 && (
            <TablePagination total={paging.total} pageRows={paging.pageRows.length} page={paging.page} onPageChange={paging.setPage}
              pageSize={paging.pageSize} onPageSizeChange={paging.setPageSize} label="records" />
          )}
        </section>
      )}
    </div>
  );
}
