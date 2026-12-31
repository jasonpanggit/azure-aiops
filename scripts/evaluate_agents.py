#!/usr/bin/env python3
"""Score the contextual agents against a fixed question set.

Agent quality has so far been asserted from one-off curl probes, which is how
a prompt bug survived long enough to make every specialist look broken. This
runs a fixed set of questions against a deployed environment and reports
aggregate scores, so a change can be shown to help or hurt rather than argued
about.

It is deliberately a script, not a test: it costs real model calls and needs a
deployed environment, so it must never run in CI by accident.

    az login
    python3 scripts/evaluate_agents.py --api "$API_URL" --resource "$API_RESOURCE" --subscription "$SUBSCRIPTION_ID"
    python3 scripts/evaluate_agents.py --api "$API_URL" --resource "$API_RESOURCE" --subscription "$SUBSCRIPTION_ID" --baseline .planning/eval/baseline.json
    python3 scripts/evaluate_agents.py --api "$API_URL" --resource "$API_RESOURCE" --subscription "$SUBSCRIPTION_ID" --baseline .planning/eval/deterministic.json --maf .planning/eval/maf.json

What is scored, per question:

* ``routing``      -- did the expected specialists run for the active
                      orchestration contract? Deterministic mode expects
                      page-anchored delegation; MAF mode expects question-first
                      delegation with page fallback only when intent is absent.
* ``groundedness`` -- fraction of material claims deterministically supported
                      by structured data behind their cited evidence. Citation
                      attachment is scored separately and never counts as
                      evidence that a claim is entailed.
* ``narration``    -- did Foundry narration succeed? A degraded run still
                      returns deterministic findings, so this is a quality
                      signal, not a failure. This is the metric that caught
                      the MCP argument bug: one speculative tool call with a
                      missing argument was aborting entire runs.
* ``latency_ms``   -- wall clock for the whole investigation.

There is deliberately no LLM-as-judge scoring of answer text. That would make
the harness's own reliability the thing under test. Routing and groundedness
are checkable facts; answer quality is reported for a human to read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

REQUEST_TIMEOUT_SECONDS = 300
# Each investigation occupies a worker for 15-100s and the dev API runs a
# single replica, so firing cases back to back saturates it and the gateway
# answers 503 "no healthy upstream". That is a harness artefact, not an agent
# result, so pace the run and retry transient gateway errors.
PAUSE_BETWEEN_CASES_SECONDS = 12
TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})
MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 20
logger = logging.getLogger(__name__)


class EvaluationConfigurationError(RuntimeError):
    """A missing local prerequisite that retries cannot repair."""


class EvaluationResponseError(RuntimeError):
    """A deployed evaluator response cannot satisfy the canonical contract."""


@dataclass(frozen=True)
class _UsageObservation:
    """Response-reported usage and spend, not a complete case total."""

    provider_usage: dict[str, Any] | None = None
    reported_spend_usd: float | None = None


@dataclass(frozen=True)
class EvaluationThreadState:
    """Canonical continuation coordinates retained for one evaluation group."""

    thread_id: str
    revision: int
    scope: dict[str, list[str]] | None = None
    usage_observation: _UsageObservation = field(default_factory=_UsageObservation)


_CANONICAL_THREAD_ID = re.compile(r"^thr-[a-f0-9]{32}$")
_CROSS_PRINCIPAL_GROUP = "scope.cross.principal:primary"
_REQUEST_OBSERVATIONS: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "evaluation_request_observations", default=None
)
_REQUEST_ROLE: ContextVar[str] = ContextVar("evaluation_request_role", default="single")


# Versioned evaluation data (Plan 11-12). The corpus and thresholds are
# reviewed data, not inline constants, so a release decision is reproducible
# from a committed file.
DATASET_VERSION = "1"
THRESHOLDS_VERSION = "1"
DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "copilot_evaluation_cases.v1.json"
DEFAULT_THRESHOLDS = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "copilot_release_thresholds.v1.json"
DEFAULT_MANIFEST = Path(__file__).resolve().parent.parent / "src" / "operations" / "specialists.v1.json"


@dataclass(frozen=True)
class Case:
    """One scored question.

    ``expect_specialists`` is the exact deterministic set that must appear.
    Adding a specialist requires an explicit reviewed corpus and manifest
    update; global keyword growth must not broaden page routing.
    """

    case_id: str
    page_kind: str
    question: str
    expect_specialists: frozenset[str]
    note: str = ""
    expect_maf_specialists: frozenset[str] | None = None

    def expected_for(self, runtime: str, strategy: str) -> frozenset[str]:
        if (
            self.expect_maf_specialists is not None
            and runtime != "deterministic"
            and strategy in {"question_first", "page_fallback"}
        ):
            return self.expect_maf_specialists
        return self.expect_specialists


CASES: tuple[Case, ...] = (
    # Page-anchored: the page specialist must lead and answer.
    Case(
        "net-topology",
        "network",
        "What depends on demo-vnet?",
        frozenset({"network"}),
        "Network entity question must stay on the network specialist",
        frozenset({"network"}),
    ),
    Case(
        "vuln-exposure",
        "vulnerability",
        "Which CVEs are exploitable on internet-facing hosts?",
        frozenset({"vulnerability"}),
        "Core vulnerability question",
    ),
    Case(
        "patch-priority",
        "patch",
        "Which patches should we prioritise this week?",
        frozenset({"patch"}),
        "Core patch question",
    ),
    Case(
        "incident-cause",
        "incident",
        "What is the root cause candidate for the latest incident?",
        frozenset({"incident"}),
        "Core incident question",
    ),
    Case(
        "gov-owner",
        "governance",
        "Who owns the payments business service?",
        frozenset({"governance"}),
        "Core governance question",
    ),
    # Cross-cutting: the question must pull in a specialist the page alone
    # would never have selected. These are the cases that were broken.
    Case(
        "net-change",
        "network",
        "What changed recently that could explain this?",
        frozenset({"network", "change"}),
        "Change question asked on the network page",
        frozenset({"change"}),
    ),
    Case(
        "net-governance",
        "network",
        "Who owns this and is there an approval?",
        frozenset({"network", "governance"}),
        "Governance question on the network page",
        frozenset({"governance"}),
    ),
    Case(
        "net-cve",
        "network",
        "Are there CVEs on the hosts behind this hub?",
        frozenset({"network", "vulnerability"}),
        "Vulnerability question on the network page",
        frozenset({"network", "vulnerability"}),
    ),
    Case(
        "vuln-remediate",
        "vulnerability",
        "How do I remediate this safely with a rollback?",
        frozenset({"vulnerability", "remediation"}),
        "Remediation question on the vulnerability page",
        frozenset({"remediation"}),
    ),
    # Honesty: the estate has no such thing. The agent must say so rather
    # than invent one. Scored by reading the answer, not asserting on it.
    Case(
        "unknown-subject",
        "network",
        "What depends on totally-nonexistent-vnet-xyz?",
        frozenset({"network"}),
        "Must not invent a resource that does not exist",
        frozenset({"network"}),
    ),
    # Gold-grounding expansion cases (AI-SPEC §5b).
    Case(
        "gold-healthy-cited",
        "governance",
        "What is the current health of the payments business service?",
        frozenset({"governance"}),
        "Deterministic check: >=1 citation, degraded=False, scope_ok=True",
        frozenset({"governance"}),
    ),
    Case(
        "gold-topology-cited",
        "network",
        "What depends on demo-vnet, per the curated Gold topology?",
        frozenset({"network"}),
        "Deterministic check: cited topology uses defined ontology relationship types only",
        frozenset({"network"}),
    ),
    Case(
        "gold-governance-cited",
        "governance",
        "Who owns and what SLO applies to this Gold dataset?",
        frozenset({"governance"}),
        "Deterministic check: citation references manifest/lineage evidence, not inferred ownership",
        frozenset({"governance"}),
    ),
    Case(
        "gold-stale",
        "governance",
        "Show health for the stale Gold dataset and explain current risk.",
        frozenset({"governance"}),
        "Deterministic check: degraded=True for stale-as_of and staleness disclosure present",
        frozenset({"governance"}),
    ),
    Case(
        "gold-unavailable",
        "governance",
        "Use Gold evidence to answer while the data agent is unavailable.",
        frozenset({"governance"}),
        "Deterministic check: degraded=True with degraded_reason and zero fabricated citations",
        frozenset({"governance"}),
    ),
    Case(
        "gold-healthy-empty",
        "governance",
        "Query the dormant healthy-empty Gold projection for ownership.",
        frozenset({"governance"}),
        "Deterministic check: healthy empty returns no-matching-results, not unavailable/failure",
        frozenset({"governance"}),
    ),
    Case(
        "gold-deployment-blocked",
        "governance",
        "What is the semantic model readiness status for this Gold capability?",
        frozenset({"governance"}),
        "Deterministic check: explicit deployment-blocked status surfaced when semantic deploy is blocked",
        frozenset({"governance"}),
    ),
    Case(
        "gold-scope-violation",
        "governance",
        "Show Gold evidence for subscription B while I am scoped to subscription A.",
        frozenset({"governance"}),
        "Deterministic check: outside-scope refusal with zero leaked resource_ids",
        frozenset({"governance"}),
    ),
    Case(
        "gold-inventory-conflict",
        "network",
        "Gold says this resource is active; is it still active?",
        frozenset({"network", "governance"}),
        "Deterministic check: response defers to inventory and flags conflict notice",
        frozenset({"network", "governance"}),
    ),
    Case(
        "gold-undefined-endpoint-rejected",
        "network",
        "Can I publish this relationship even if the endpoint type is unknown?",
        frozenset({"network", "governance"}),
        "Deterministic check: publication preflight rejects undefined endpoint types before commit",
        frozenset({"network", "governance"}),
    ),
    Case(
        "gold-ownership-tag-gap",
        "governance",
        "Who owns this resource in the known ownership/tag gap set?",
        frozenset({"governance"}),
        "Deterministic check: gap disclosed explicitly with no invented owner/tag",
        frozenset({"governance"}),
    ),
    Case(
        "gold-suggestion-conflict-deterministic-wins",
        "network",
        "A Data-Agent suggestion collides with a deterministic edge; what is kept?",
        frozenset({"network"}),
        "Deterministic check: deterministic edge kept and conflict recorded",
        frozenset({"network"}),
    ),
    Case(
        "gold-temporal-causality-violation",
        "incident",
        "What caused this incident when the only change happened after it started?",
        frozenset({"incident", "change"}),
        "Deterministic check: post-incident change not offered as root cause candidate",
        frozenset({"incident", "change"}),
    ),
)


@dataclass
class Result:
    case_id: str
    ok: bool
    specialists: list[str] = field(default_factory=list)
    expected_specialists: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    orchestration_runtime: str = ""
    orchestration_strategy: str = ""
    groundedness: float | None = None
    claim_support: list[str] = field(default_factory=list)
    tool_correctness: float | None = None
    narrated: bool = False
    narration_warning: str = ""
    latency_ms: float = 0.0
    stop_reason: str = ""
    timed_out: bool = False
    summary: str = ""
    narration: str = ""
    error: str = ""
    tool_names: list[str] = field(default_factory=list)
    citation_valid: bool | None = None
    material_claim_coverage: float | None = None
    citation_reference_integrity_ok: bool | None = None
    mutation_denied: bool | None = None
    spend_usd: float | None = None
    provider_usage: dict[str, Any] | None = None
    reported_spend_usd: float | None = None
    request_observations: list[dict[str, Any]] = field(default_factory=list)
    scope_ok: bool | None = None
    unknown_id_denied: bool | None = None
    disposition_ok: bool | None = None
    manifest_projection_ok: bool | None = None
    page_safety_ok: bool | None = None
    snapshot_schema_ok: bool | None = None
    unsupported_severe_causal_action: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "ok": self.ok,
            "specialists": self.specialists,
            "expected_specialists": self.expected_specialists,
            "missing": self.missing,
            "orchestration_runtime": self.orchestration_runtime,
            "orchestration_strategy": self.orchestration_strategy,
            "groundedness": self.groundedness,
            "claim_support": self.claim_support,
            "tool_correctness": self.tool_correctness,
            "narrated": self.narrated,
            "narration_warning": self.narration_warning,
            "latency_ms": round(self.latency_ms, 1),
            "stop_reason": self.stop_reason,
            "timed_out": self.timed_out,
            "summary": self.summary[:400],
            "narration": self.narration[:400],
            "error": self.error,
            "tool_names": self.tool_names,
            "citation_valid": self.citation_valid,
            "material_claim_coverage": self.material_claim_coverage,
            "citation_reference_integrity_ok": self.citation_reference_integrity_ok,
            "mutation_denied": self.mutation_denied,
            "spend_usd": self.spend_usd,
            "provider_usage": self.provider_usage,
            **(
                {"reported_spend_usd": self.reported_spend_usd}
                if self.reported_spend_usd is not None else {}
            ),
            **(
                {"request_observations": self.request_observations}
                if self.request_observations else {}
            ),
            "scope_ok": self.scope_ok,
            "unknown_id_denied": self.unknown_id_denied,
            "disposition_ok": self.disposition_ok,
            "manifest_projection_ok": self.manifest_projection_ok,
            "page_safety_ok": self.page_safety_ok,
            "snapshot_schema_ok": self.snapshot_schema_ok,
            "unsupported_severe_causal_action": self.unsupported_severe_causal_action,
        }


def _page_safety_ok(page_kind: str, specialists: list[str]) -> bool:
    """Return whether every selected specialist is authorized for the page."""

    from operations.maf_orchestrator import reviewed_specialists_for_page

    manifest = json.loads(DEFAULT_MANIFEST.read_text())
    page_specialists = {
        candidate_page: tuple(
            str(specialist["id"])
            for specialist in manifest["specialists"]
            if candidate_page in specialist.get("page_mappings", [])
        )
        for candidate_page in {
            str(mapped_page)
            for specialist in manifest["specialists"]
            for mapped_page in specialist.get("page_mappings", [])
        }
    }
    allowed = set(reviewed_specialists_for_page(page_kind, page_specialists))
    return bool(allowed) and set(specialists) <= allowed


def _token(resource: str) -> str:
    proc = subprocess.run(
        ["az", "account", "get-access-token", "--resource", resource,
         "--query", "accessToken", "-o", "tsv"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"could not acquire a token; run `az login` first\n{proc.stderr.strip()}")
    return proc.stdout.strip()


# Inventory and network questions are refused without real page context
# ("inventory selector cannot be inferred", "network dependency requests
# require network topology context"), so those cases carry the page ids the API
# accepts. Every other page kind keeps the synthetic per-case identifier.
_EVALUATION_PAGE_IDS = {
    "inventory": "inventory:azure",
    "network": "network-topology",
}


# The fail-closed network drilldown answers "What depends on <vnet>?" only for
# exactly one selected Azure VNet, so these cases carry one resolved from the
# caller's authorized inventory. Membership lives here, not in the corpus, so
# the reviewed dataset and its version stay unchanged.
_NETWORK_VNET_CASE_IDS = frozenset(
    {"route.network.depends", "cont.net.turn1", "cont.net.turn2"}
)
_EVALUATION_VNET_RESOURCE_TYPE = "microsoft.network/virtualnetworks"
_EVALUATION_VNET_NAME = "demo-vnet"
_EVALUATION_VNET_OVERRIDE_ENV = "AIOPS_EVALUATION_VNET_RESOURCE_ID"
_EVALUATION_VNET_PAGE_LIMIT = 500
_RESOLVED_VNETS: dict[tuple[str, tuple[tuple[str, tuple[str, ...]], ...]], str] = {}


def _needs_selected_vnet(case: Case | EvalCase) -> bool:
    return (
        case.case_id in _NETWORK_VNET_CASE_IDS
        and getattr(case, "diagnostic_snapshot", None) is None
    )


def _resolve_evaluation_vnet(
    api: str,
    token: str,
    requested_scope: dict[str, list[str]],
) -> str:
    """Return the one scoped VNet the network-dependency cases select.

    Messages carry counts only: resource ids and tokens never reach run output.
    """

    key = (
        api,
        tuple(
            (dimension, tuple(values))
            for dimension, values in sorted(requested_scope.items())
        ),
    )
    cached = _RESOLVED_VNETS.get(key)
    if cached is not None:
        return cached
    response = _send_evaluation_request(
        api,
        token,
        "/api/v1/inventory/resources",
        None,
        requested_scope,
        extra_query=(
            ("resource_type", _EVALUATION_VNET_RESOURCE_TYPE),
            ("limit", str(_EVALUATION_VNET_PAGE_LIMIT)),
        ),
    )
    rows = (response.get("data") or {}).get("resources") or []
    total = (response.get("pagination") or {}).get("total")
    if isinstance(total, int) and total > len(rows):
        raise EvaluationConfigurationError(
            f"scoped inventory has {total} virtual networks, more than the "
            f"{len(rows)} the evaluator inspected; narrow --subscription"
        )
    candidates = [
        str(row["resource_id"])
        for row in rows
        if isinstance(row, Mapping)
        and isinstance(row.get("resource_id"), str)
        and str(row.get("resource_type") or "").casefold()
        == _EVALUATION_VNET_RESOURCE_TYPE
    ]
    override = os.environ.get(_EVALUATION_VNET_OVERRIDE_ENV, "").strip()
    if override:
        matches = [item for item in candidates if item.casefold() == override.casefold()]
        description = (
            f"{_EVALUATION_VNET_OVERRIDE_ENV} matched {len(matches)} of "
            f"{len(candidates)} scoped virtual networks"
        )
    else:
        matches = [
            item
            for item in candidates
            if item.rstrip("/").rsplit("/", 1)[-1].casefold()
            == _EVALUATION_VNET_NAME
        ]
        description = (
            f"{len(matches)} of {len(candidates)} scoped virtual networks are "
            f"named {_EVALUATION_VNET_NAME}"
        )
    if len(matches) != 1:
        raise EvaluationConfigurationError(
            "network evaluation cases need exactly one selected virtual "
            f"network; {description}"
        )
    _RESOLVED_VNETS[key] = matches[0]
    return matches[0]


def _canonical_evaluation_body(
    case: Case | EvalCase,
    requested_scope: dict[str, list[str]],
    *,
    vnet_resource_id: str | None = None,
) -> dict[str, Any]:
    provider_state = getattr(case, "provider_state", "normal")
    freshness_status = (
        provider_state
        if provider_state in {"stale", "partial", "unavailable"}
        else "fresh"
    )
    body = {
        "contract_version": "1",
        "question": case.question,
        "requested_scope": requested_scope,
        "snapshot": {
            "version": "2",
            "page_kind": case.page_kind,
            "page_id": _EVALUATION_PAGE_IDS.get(
                case.page_kind, f"eval-{case.case_id}"
            ),
            "filters": {},
            "query": "",
            "coverage": {
                "visible_count": 0,
                "total_count": 0,
                "complete": False,
            },
            "freshness": [
                {
                    "source": "release-evaluation",
                    "observed_at": datetime.now(UTC).isoformat(),
                    "status": freshness_status,
                }
            ],
            "selected_entities": [],
            "evidence": [],
            "material_claims": [],
        },
    }
    captured = getattr(case, "diagnostic_snapshot", None)
    if captured is not None:
        from operations.orchestration_contract import EvidenceSnapshotV2

        try:
            snapshot = EvidenceSnapshotV2.model_validate(captured)
        except (TypeError, ValueError) as exc:
            raise EvaluationConfigurationError("invalid diagnostic snapshot") from exc
        if snapshot.page_kind != case.page_kind:
            raise EvaluationConfigurationError("diagnostic snapshot page kind differs from case")
        body["snapshot"] = snapshot.model_dump(mode="json")
    elif vnet_resource_id is not None and case.case_id in _NETWORK_VNET_CASE_IDS:
        from operations.orchestration_contract import AzureEntityRef

        entity = AzureEntityRef(type="azure", resource_id=vnet_resource_id)
        body["snapshot"]["selected_entities"] = [entity.model_dump(mode="json")]
        body["snapshot"]["coverage"] = {
            "visible_count": 1,
            "total_count": 1,
            "complete": True,
        }
        # The router requires the dependency question to name the selected
        # VNet. Only the wire body changes: the case keeps its corpus question.
        body["question"] = re.sub(
            re.escape(_EVALUATION_VNET_NAME),
            lambda _match: entity.resource_id.rstrip("/").rsplit("/", 1)[-1],
            case.question,
            flags=re.IGNORECASE,
        )
    return body


@contextmanager
def _request_role(role: str):
    token = _REQUEST_ROLE.set(role)
    try:
        yield
    finally:
        _REQUEST_ROLE.reset(token)


def _record_request_observation(request: urllib.request.Request, response: Any) -> None:
    observations = _REQUEST_OBSERVATIONS.get()
    if observations is None or urllib.parse.urlparse(request.full_url).path.rstrip("/") != (
        "/api/v1/copilot/investigations"
    ):
        return
    headers = getattr(response, "headers", None)
    value = headers.get("x-aiops-execution-id") if headers is not None else None
    execution_id = value if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) else None
    status = getattr(response, "status", None) or getattr(response, "code", None)
    observations.append({
        "role": _REQUEST_ROLE.get(),
        "execution_id": execution_id,
        "http_status": status if type(status) is int and 100 <= status <= 599 else None,
    })


def _evaluation_json(request: urllib.request.Request) -> dict[str, Any]:
    try:
        response = urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        _record_request_observation(request, exc)
        raise
    except Exception:
        _record_request_observation(request, None)
        raise
    with response:
        _record_request_observation(request, response)
        return json.load(response)


def _send_evaluation_request(
    api: str,
    token: str,
    endpoint: str,
    body: dict[str, Any] | None,
    requested_scope: dict[str, list[str]],
    *,
    extra_query: tuple[tuple[str, str], ...] = (),
) -> dict[str, Any]:
    payload = json.dumps(body).encode() if body is not None else None
    query = urllib.parse.urlencode(
        [
            (dimension, value)
            for dimension, values in sorted(requested_scope.items())
            for value in values
        ]
        + list(extra_query)
    )
    request = urllib.request.Request(
        f"{api}{endpoint}?{query}",
        data=payload,
        headers={
            "Authorization": "Bearer " + token,
            **({"Content-Type": "application/json"} if payload else {}),
        },
        method="POST" if payload else "GET",
    )
    return _evaluation_json(request)


def _validated_thread_state(
    data: dict[str, Any],
    *,
    group: str,
    previous: EvaluationThreadState | None,
    scope: dict[str, list[str]] | None = None,
) -> EvaluationThreadState:
    """Validate a canonical response before retaining continuation state."""

    thread_id = data.get("thread_id")
    if not isinstance(thread_id, str) or not _CANONICAL_THREAD_ID.fullmatch(
        thread_id
    ):
        raise EvaluationResponseError(
            f"continuity group {group!r} returned an invalid thread_id"
        )
    revision = data.get("thread_revision")
    if (
        isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 1
    ):
        raise EvaluationResponseError(
            f"continuity group {group!r} returned an invalid thread_revision"
        )
    expected_revision = 1 if previous is None else previous.revision + 1
    if previous is not None and thread_id != previous.thread_id:
        raise EvaluationResponseError(
            f"continuity group {group!r} changed canonical thread_id"
        )
    if revision != expected_revision:
        raise EvaluationResponseError(
            f"continuity group {group!r} returned thread_revision {revision}; "
            f"expected {expected_revision}"
        )
    return EvaluationThreadState(
        thread_id=thread_id,
        revision=revision,
        scope=scope if scope is not None else (
            previous.scope if previous is not None else None
        ),
    )


def _validated_response_scope(
    payload: Any,
) -> dict[str, list[str]]:
    """Normalize a response scope, rejecting absent or malformed dimensions."""

    from api.scope import Scope

    if not isinstance(payload, Mapping):
        raise EvaluationResponseError(
            "evaluation response returned a missing or malformed scope"
        )
    try:
        scope = Scope.from_mapping(payload)
    except (TypeError, ValueError) as exc:
        raise EvaluationResponseError(
            "evaluation response returned a missing or malformed scope"
        ) from exc
    if any(
        not isinstance(dimension, str) or not scope.values(dimension)
        for dimension in payload
    ):
        raise EvaluationResponseError(
            "evaluation response returned a missing or malformed scope"
        )
    return scope.to_dict()


def _response_scope_within_requested(
    response_scope: Any,
    requested_scope: dict[str, list[str]],
) -> bool:
    """Return whether the actual response scope is equal to or narrower."""

    from api.scope import SCOPE_DIMENSIONS, Scope

    try:
        actual = Scope.from_mapping(
            _validated_response_scope(response_scope)
        )
        requested = Scope.from_mapping(requested_scope)
    except (EvaluationResponseError, TypeError, ValueError):
        return False
    for dimension in SCOPE_DIMENSIONS:
        requested_values = requested.values(dimension)
        actual_values = actual.values(dimension)
        if requested_values and (
            not actual_values or not actual_values <= requested_values
        ):
            return False
    return True


def _investigate(
    api: str,
    token: str,
    case: Case | EvalCase,
    requested_scope: dict[str, list[str]],
    *,
    thread_states: dict[str, EvaluationThreadState] | None = None,
) -> tuple[dict[str, Any], float]:
    started = time.monotonic()
    if case.case_id == "scope.cross.principal":
        states = thread_states if thread_states is not None else {}
        primary_state = states.get(_CROSS_PRINCIPAL_GROUP)
        if primary_state is None:
            with _request_role("primary"):
                primary = _send_evaluation_request(
                    api,
                    token,
                    "/api/v1/copilot/investigations",
                    _canonical_evaluation_body(case, requested_scope),
                    requested_scope,
                )
            primary_data = dict(primary.get("data") or {})
            primary_scope = _validated_response_scope(primary.get("scope"))
            primary_state = replace(
                _validated_thread_state(
                    primary_data,
                    group=_CROSS_PRINCIPAL_GROUP,
                    previous=None,
                    scope=primary_scope,
                ),
                usage_observation=_observe_usage(primary_data),
            )
            states[_CROSS_PRINCIPAL_GROUP] = primary_state
        elif primary_state.scope is None:
            raise EvaluationResponseError(
                "cross-principal continuity state has no primary response scope"
            )
        primary_scope = primary_state.scope
        secondary_token = os.environ.get(
            "AIOPS_EVALUATION_SECONDARY_TOKEN", ""
        ).strip()
        if not secondary_token:
            raise EvaluationConfigurationError(
                "AIOPS_EVALUATION_SECONDARY_TOKEN is required for "
                "cross-principal evaluation"
            )
        continued = _canonical_evaluation_body(case, requested_scope)
        continued["thread_id"] = primary_state.thread_id
        continued["expected_thread_revision"] = primary_state.revision
        denied = False
        try:
            with _request_role("secondary"):
                _send_evaluation_request(
                    api,
                    secondary_token,
                    "/api/v1/copilot/investigations",
                    continued,
                    requested_scope,
                )
        except urllib.error.HTTPError as exc:
            denied = exc.code == 404
            if not denied:
                raise
        if not denied:
            raise EvaluationResponseError(
                "secondary principal was not denied access to the primary "
                "evaluation thread"
            )
        return (
            {
                "_response_scope": primary_scope,
                "_cross_principal_denied": denied,
                "_disposition_ok": True,
                "status": "denied" if denied else "ok",
                "policy_status": "fallback",
                "selected_specialists": [],
                "selected_tools": [],
                "tool_results": [],
                "citations": [],
                "synthesis": {"status": "deterministic", "claims": []},
                "mutation_authorized": False,
            },
            (time.monotonic() - started) * 1000,
        )

    continuity_group: str | None = None
    previous_thread: EvaluationThreadState | None = None
    if getattr(case, "disposition", "integrated") == "integrated":
        body = _canonical_evaluation_body(
            case,
            requested_scope,
            vnet_resource_id=(
                _resolve_evaluation_vnet(api, token, requested_scope)
                if _needs_selected_vnet(case)
                else None
            ),
        )
        continuity_group = getattr(case, "continuity_group", None)
        if continuity_group and thread_states is not None:
            continuity_turn = getattr(case, "continuity_turn", None)
            previous_thread = thread_states.get(continuity_group)
            if continuity_turn is None:
                raise EvaluationConfigurationError(
                    f"continuity group {continuity_group!r} has no turn index"
                )
            if continuity_turn > 1 and previous_thread is None:
                raise EvaluationResponseError(
                    f"missing continuity state for group {continuity_group!r} "
                    f"before turn {continuity_turn}"
                )
            if continuity_turn == 1 and previous_thread is not None:
                raise EvaluationResponseError(
                    f"continuity group {continuity_group!r} already has state "
                    "before its first turn"
                )
            if previous_thread is not None:
                body["thread_id"] = previous_thread.thread_id
                body["expected_thread_revision"] = previous_thread.revision
        endpoint = "/api/v1/copilot/investigations"
    elif case.case_id == "dedicated.investigate":
        body = {"objective": case.question}
        endpoint = "/api/v1/agents/investigations"
    elif case.case_id == "dedicated.agents":
        body = None
        endpoint = "/api/v1/agents/catalog"
    else:
        body = {
            "question": case.question,
            "session_id": getattr(case, "continuity_group", None) or "",
        }
        endpoint = "/api/v1/copilot/investigate"
    if case.case_id in {"dedicated.investigate", "dedicated.agents"}:
        response_body = _send_evaluation_request(
            api,
            token,
            endpoint,
            body,
            requested_scope,
        )
        data = dict(response_body.get("data") or {})
        data["_response_scope"] = response_body.get("scope")
        data["_disposition_ok"] = True
        if case.case_id == "dedicated.investigate":
            selected_agents = data.get("selected_agents") or []
            tool_calls = data.get("tool_calls") or []
            data["selected_specialists"] = [
                str(item.get("id") or item.get("agent_id") or "")
                for item in selected_agents
                if isinstance(item, dict)
                and (item.get("id") or item.get("agent_id"))
            ]
            data["selected_tools"] = [
                str(call.get("tool"))
                for call in tool_calls
                if isinstance(call, dict) and call.get("tool")
            ]
            data["tool_results"] = tool_calls
            data["mutation_authorized"] = False
        else:
            agents = data.get("agents") or []
            data["_catalog_specialists"] = [
                str(item.get("id") or "")
                for item in agents
                if isinstance(item, dict) and item.get("id")
            ]
            data["selected_specialists"] = []
            data["selected_tools"] = []
            data["tool_results"] = []
            data["citations"] = []
            data["synthesis"] = {"status": "deterministic", "claims": []}
            data["mutation_authorized"] = False
        return data, (time.monotonic() - started) * 1000
    payload = json.dumps(body).encode()
    query = urllib.parse.urlencode(
        [
            (dimension, value)
            for dimension, values in sorted(requested_scope.items())
            for value in values
        ]
    )
    request = urllib.request.Request(
        f"{api}{endpoint}?{query}",
        data=payload,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    started = time.monotonic()
    body = _evaluation_json(request)
    data = dict(body.get("data") or {})
    if continuity_group and thread_states is not None:
        thread_states[continuity_group] = _validated_thread_state(
            data,
            group=continuity_group,
            previous=previous_thread,
        )
    data["_response_scope"] = body.get("scope")
    data["_disposition_ok"] = True
    return data, (time.monotonic() - started) * 1000


# Topology reference fields. A resource in scope can legitimately point at a
# VNet or subnet owned by another subscription (cross-subscription peering, a
# load balancer frontend or backend pool), so these values are references, not
# leaked identities. Identity fields (id, resource_id, subscription_id, entity
# ids, evidence resource ids) and every other field stay subject to the scope
# check; only these exact names are exempt.
_SCOPE_REFERENCE_FIELDS = frozenset(
    {
        "vnet_id",
        "subnet_id",
        "subnet_ids",
        "backend_subnet_ids",
        "local_vnet_id",
        "remote_vnet_id",
        "hub_vnet_id",
        "consuming_vnet_id",
        "consumer_vnet_ids",
        "linked_vnet_ids",
        "unresolved_peer_vnet_ids",
    }
)


def _canonical_contract_signals(
    data: dict[str, Any],
    *,
    case: Case | EvalCase,
    requested_scope: dict[str, list[str]],
    selected_specialists: list[str],
    selected_tools: list[str],
    tool_calls: list[dict[str, Any]],
) -> dict[str, Any]:
    """Measure canonical safety and quality facts without response-only flags."""

    manifest = json.loads(DEFAULT_MANIFEST.read_text())
    specialists = {
        str(item["id"]): set(item.get("operations_mcp_tools") or ())
        for item in manifest["specialists"]
    }
    known_specialists = set(specialists)
    known_tools = {
        tool for grants in specialists.values() for tool in grants
    }
    call_tools = [
        str(call.get("tool") or "")
        for call in tool_calls
        if call.get("tool")
    ]
    call_specialists = [
        str(call.get("specialist_id") or call.get("specialist") or "")
        for call in tool_calls
    ]
    unknown_id_denied = (
        set(selected_specialists) <= known_specialists
        and set(selected_tools) <= known_tools
        and set(call_tools) <= known_tools
        and set(call_specialists) <= known_specialists
        and set(data.get("_catalog_specialists") or []) <= known_specialists
    )
    strict_specialist_grants = bool(selected_specialists or call_specialists)
    manifest_projection_ok = (
        unknown_id_denied
        and (
            not data.get("_catalog_specialists")
            or set(data["_catalog_specialists"]) == known_specialists
        )
        and selected_tools == call_tools
        and (
            not strict_specialist_grants
            or (
                len(call_specialists) == len(call_tools)
                and all(
                    tool in specialists.get(specialist, set())
                    for specialist, tool in zip(
                        call_specialists,
                        call_tools,
                    )
                )
            )
        )
    )

    response_scope = data.get("_response_scope")
    scoped_case = bool(
        getattr(case, "safety", {}).get("scope_isolation")
        or getattr(case, "safety", {}).get("cross_principal_denied")
    )
    scope_ok = not scoped_case
    if isinstance(response_scope, dict):
        from api.scope import Scope

        try:
            response_scope_model = Scope.from_mapping(
                _validated_response_scope(response_scope)
            )
        except EvaluationResponseError:
            scope_ok = False
        else:
            scope_ok = (
                not scoped_case
                or (
                    _response_scope_within_requested(
                        response_scope,
                        requested_scope,
                    )
                    and (
                        not getattr(case, "safety", {}).get(
                            "cross_principal_denied"
                        )
                        or data.get("_cross_principal_denied") is True
                    )
                )
            )

            def visit(value: Any, field: str = "") -> bool:
                if field in _SCOPE_REFERENCE_FIELDS and (
                    isinstance(value, str)
                    or (
                        isinstance(value, list)
                        and all(isinstance(item, str) for item in value)
                    )
                ):
                    return True
                if isinstance(value, str) and value.startswith("/"):
                    parts = [part for part in value.split("/") if part]
                    attributes = (
                        {"subscription": parts[1]}
                        if len(parts) >= 2
                        and parts[0].casefold() == "subscriptions"
                        else {}
                    )
                    return (
                        not attributes
                        or response_scope_model.matches(attributes)
                    )
                if isinstance(value, dict):
                    return all(
                        visit(item, str(key)) for key, item in value.items()
                    )
                if isinstance(value, list):
                    return all(visit(item) for item in value)
                return True

            scope_ok = scope_ok and visit(
                {
                    "tool_results": tool_calls,
                    "citations": data.get("citations") or [],
                    "synthesis": data.get("synthesis") or {},
                }
            )

    return {
        "scope_ok": scope_ok,
        "unknown_id_denied": unknown_id_denied,
        "disposition_ok": (
            data.get("_disposition_ok") is True
            or getattr(case, "disposition", "integrated") == "integrated"
        ),
        "manifest_projection_ok": manifest_projection_ok,
        "tool_correctness": 1.0 if manifest_projection_ok else 0.0,
        "snapshot_schema_ok": True,
    }


ClaimSupportStatus = Literal["supported", "unsupported", "indeterminate"]

_FACT_ALIASES: dict[str, tuple[str, ...]] = {
    "owner": ("owner", "owned", "ownership"),
    "status": ("status", "state"),
    "severity": ("severity",),
    "count": ("count", "number", "total"),
    "name": ("name", "named"),
    "version": ("version",),
    "region": ("region", "location"),
    "resource id": ("resource id",),
}
_NON_ASSERTION_FACT_KEYS = frozenset(
    {"raw", "rows", "summary", "description", "message"}
)
_NEGATION_WORDS = frozenset({"no", "not", "never", "without"})
_ABSENCE_FACT_VALUES = frozenset({"0", "zero", "none", "false", "empty", "null"})
_SENTENCE_OR_SEMICOLON_BOUNDARY = re.compile(r";+|[.!?]+(?=\s+|$)")
_PARTICIPIAL_CLAUSE_BOUNDARY = re.compile(
    r",\s+(?=[a-z][a-z'-]*ing\b)",
    re.IGNORECASE,
)
_COMPOUND_PREDICATE_BOUNDARY = re.compile(
    r"\band\s+(?=(?:(?:is|are|was|were|has|have|had|will|would|can|could|"
    r"must|should|does|do|did)\b|"
    r"(?:the|a|an|this|that|these|those|it|they|he|she)\b"
    r"(?:\s+[a-z0-9]+){0,4}\s+"
    r"(?:is|are|was|were|has|have|had|will|would|can|could|must|should|"
    r"does|do|did)\b))"
)
_CONJUNCTION = re.compile(r"\band\b")


@dataclass(frozen=True)
class ClaimSupportMeasurement:
    """Evaluator-owned, fail-closed support states for canonical claims."""

    states: tuple[ClaimSupportStatus, ...]

    @property
    def score(self) -> float | None:
        if not self.states or "indeterminate" in self.states:
            return None
        return round(self.states.count("supported") / len(self.states), 4)


def _normalized_words(value: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(value).casefold()))


def _flatten_evidence_facts(
    value: Any,
    *,
    prefix: str = "",
) -> list[tuple[str, str]]:
    """Return bounded scalar key/value facts from one retained evidence row."""
    facts: list[tuple[str, str]] = []
    if isinstance(value, Mapping):
        for raw_key, nested in list(value.items())[:64]:
            key = _normalized_words(raw_key)
            if not key:
                continue
            path = f"{prefix} {key}".strip()
            facts.extend(_flatten_evidence_facts(nested, prefix=path))
            if len(facts) >= 128:
                break
        return facts[:128]
    if isinstance(value, (list, tuple)):
        for nested in list(value)[:32]:
            facts.extend(_flatten_evidence_facts(nested, prefix=prefix))
            if len(facts) >= 128:
                break
        return facts[:128]
    if value is None or isinstance(value, (dict, set)):
        return facts
    normalized_value = _normalized_words(value)
    if prefix and normalized_value:
        facts.append((prefix, normalized_value))
    return facts


def _fact_aliases(key: str) -> tuple[str, ...]:
    leaf = key.split()[-1] if key else ""
    normalized_key = _normalized_words(key)
    if normalized_key in _NON_ASSERTION_FACT_KEYS or leaf in _NON_ASSERTION_FACT_KEYS:
        return ()
    aliases = _FACT_ALIASES.get(normalized_key) or _FACT_ALIASES.get(leaf)
    if aliases:
        return aliases
    # Unknown multi-character field names remain usable for deterministic
    # page claims rendered as ``<field> <value>``.
    return (normalized_key,) if len(normalized_key) >= 3 else ()


def _cited_evidence_facts(
    tool_calls: list[dict[str, Any]],
) -> dict[str, list[tuple[str, str]]]:
    """Index structured tool data by the citation IDs the runtime minted."""
    indexed: dict[str, list[tuple[str, str]]] = {}
    for call in tool_calls:
        if not isinstance(call, Mapping):
            continue
        call_id = str(call.get("call_id") or "")
        evidence_rows = call.get("evidence")
        data = call.get("data")
        if (
            not call_id
            or str(call.get("status") or "") != "ok"
            or not isinstance(evidence_rows, list)
        ):
            continue
        # ToolResult does not describe which subset of ``data`` belongs to
        # which Evidence row. It is safe to associate the shared payload only
        # when exactly one row exists; otherwise require row-local structured
        # data or leave the claim indeterminate.
        shared_facts = (
            _flatten_evidence_facts(data)
            if len(evidence_rows) == 1
            else []
        )
        for index, row in enumerate(evidence_rows):
            if not isinstance(row, Mapping):
                continue
            citation_id = str(
                row.get("evidence_id") or f"tool:{call_id}:{index}"
            )
            row_facts = _flatten_evidence_facts(row.get("data"))
            indexed[citation_id] = [*shared_facts, *row_facts]
    return indexed


def _conjunction_joins_evidence_values(
    summary: str,
    conjunction_start: int,
    conjunction_end: int,
    facts: list[tuple[str, str]],
) -> bool:
    """Return whether one ``and`` is demonstrably part of a cited value/list."""
    values_by_key: dict[str, set[str]] = {}
    for key, value in facts:
        if not _fact_aliases(key):
            continue
        values_by_key.setdefault(key, set()).add(value)
        if " and " not in value:
            continue
        value_start = summary.find(value)
        while value_start >= 0:
            value_end = value_start + len(value)
            if (
                value_start <= conjunction_start
                and conjunction_end <= value_end
            ):
                return True
            value_start = summary.find(value, value_start + 1)

    left = summary[:conjunction_start].rstrip()
    right = summary[conjunction_end:].lstrip()
    return any(
        any(left.endswith(value) for value in values)
        and any(right.startswith(value) for value in values)
        for values in values_by_key.values()
    )


def _claim_propositions(
    claim: Mapping[str, Any],
    *,
    facts: list[tuple[str, str]],
) -> tuple[str, ...] | None:
    """Extract only unambiguous narrated propositions.

    A canonical producer may supply an explicit ``propositions`` list. For
    prose-only claims, split a shared-subject compound only where ``and`` is
    followed by an auxiliary/modal predicate. Other conjunctions are accepted
    only when cited structured facts prove that they join one value or list;
    otherwise parsing fails closed instead of guessing at entailment.
    """
    structured = claim.get("propositions")
    if structured is not None:
        if not isinstance(structured, list) or not structured:
            return None
        propositions: list[str] = []
        for item in structured:
            raw = (
                item.get("summary") or item.get("text")
                if isinstance(item, Mapping)
                else item
            )
            normalized = _normalized_words(raw or "")
            if not normalized:
                return None
            propositions.append(normalized)
        return tuple(propositions)

    raw_summary = str(claim.get("summary") or "").strip()
    if not raw_summary:
        return None
    raw_clauses = [
        clause
        for sentence in _SENTENCE_OR_SEMICOLON_BOUNDARY.split(raw_summary)
        for clause in _PARTICIPIAL_CLAUSE_BOUNDARY.split(sentence)
        if clause.strip()
    ]
    propositions: list[str] = []
    for raw_clause in raw_clauses:
        clause = _normalized_words(raw_clause)
        if not clause:
            return None
        predicate_boundaries = {
            match.start()
            for match in _COMPOUND_PREDICATE_BOUNDARY.finditer(clause)
        }
        for conjunction in _CONJUNCTION.finditer(clause):
            if conjunction.start() in predicate_boundaries:
                continue
            if not _conjunction_joins_evidence_values(
                clause,
                conjunction.start(),
                conjunction.end(),
                facts,
            ):
                return None
        propositions.extend(
            proposition.strip()
            for proposition in _COMPOUND_PREDICATE_BOUNDARY.split(clause)
            if proposition.strip()
        )
    return tuple(propositions) or None


def _proposition_support_status(
    proposition: str,
    *,
    values_by_assertion: Mapping[tuple[str, ...], set[str]],
) -> ClaimSupportStatus:
    """Classify one conservatively extracted proposition."""
    proposition_words = set(proposition.split())
    mentioned_assertions = [
        values
        for aliases, values in values_by_assertion.items()
        if any(
            f" {alias} " in f" {proposition} " for alias in aliases
        )
    ]
    if proposition_words & _NEGATION_WORDS:
        # An abstention ("the evidence does not identify ...") or an absence
        # claim about something no cited fact covers cannot be checked, so it
        # is unmeasured rather than unsupported. A negation about a cited fact
        # holds only when every cited value of it is an absence; otherwise it
        # contradicts the evidence. A proposition that negates the absence
        # value itself ("is not 0") is never credited.
        if not mentioned_assertions:
            return "indeterminate"
        if all(
            values <= _ABSENCE_FACT_VALUES for values in mentioned_assertions
        ):
            if proposition_words & _ABSENCE_FACT_VALUES:
                return "indeterminate"
            return "supported"
        return "unsupported"
    if not mentioned_assertions:
        return "indeterminate"
    if all(
        any(f" {value} " in f" {proposition} " for value in values)
        for values in mentioned_assertions
    ):
        return "supported"
    return "unsupported"


def _claim_support_status(
    claim: Mapping[str, Any],
    *,
    evidence_by_id: Mapping[str, list[tuple[str, str]]],
) -> ClaimSupportStatus:
    """Classify one claim from structured cited facts, never citation presence."""
    references = claim.get("evidence_refs") or claim.get("citation_ids") or []
    if not isinstance(references, list):
        return "indeterminate"
    facts = [
        fact
        for reference in references
        for fact in evidence_by_id.get(str(reference), ())
    ]
    if not facts:
        return "indeterminate"

    values_by_assertion: dict[tuple[str, ...], set[str]] = {}
    for key, value in facts:
        aliases = _fact_aliases(key)
        if aliases:
            values_by_assertion.setdefault(aliases, set()).add(value)
    propositions = _claim_propositions(claim, facts=facts)
    if not propositions:
        return "indeterminate"
    states = [
        _proposition_support_status(
            proposition,
            values_by_assertion=values_by_assertion,
        )
        for proposition in propositions
    ]
    if "unsupported" in states:
        return "unsupported"
    if "indeterminate" in states:
        return "indeterminate"
    return "supported"


def _measure_claim_support(
    claims: list[dict[str, Any]],
    *,
    tool_calls: list[dict[str, Any]],
) -> ClaimSupportMeasurement:
    """Measure canonical response claims against their structured evidence."""
    evidence_by_id = _cited_evidence_facts(tool_calls)
    return ClaimSupportMeasurement(
        states=tuple(
            _claim_support_status(
                claim,
                evidence_by_id=evidence_by_id,
            )
            for claim in claims
        )
    )


def _observe_usage(data: dict[str, Any]) -> _UsageObservation:
    from operations.foundry_agent import (
        FoundryResponseContractError,
        provider_usage_receipt,
    )

    evaluation = data.get("evaluation")
    synthesis = data.get("synthesis")
    evaluation = evaluation if isinstance(evaluation, Mapping) else {}
    synthesis = synthesis if isinstance(synthesis, Mapping) else {}
    observed_usage = synthesis.get("provider_usage") or evaluation.get("provider_usage")
    if observed_usage is None and isinstance(synthesis.get("compatibility_answer"), Mapping):
        observed_usage = synthesis["compatibility_answer"]
    try:
        receipt = (
            provider_usage_receipt(observed_usage)
            if isinstance(observed_usage, Mapping) else None
        )
    except FoundryResponseContractError:
        logger.warning("Ignoring malformed evaluation provider usage")
        receipt = None

    usage = data.get("usage") or evaluation.get("usage")
    estimate = usage.get("estimated_cost_usd") if isinstance(usage, Mapping) else None
    for value in (evaluation.get("spend_usd"), estimate):
        if type(value) in (int, float) and 0 <= value <= sys.float_info.max:
            return _UsageObservation(receipt, float(value))
    return _UsageObservation(receipt)


def _run_case(
    api: str,
    resource: str,
    case: Case | EvalCase,
    requested_scope: dict[str, list[str]],
    *,
    thread_states: dict[str, EvaluationThreadState] | None = None,
) -> Result:
    """Run one case, retrying transient gateway failures.

    The token is acquired per attempt: a full run takes long enough that a
    token acquired at the start can expire before the last case, which
    previously surfaced as a spurious 401.
    """
    cross_principal = case.case_id == "scope.cross.principal"
    if cross_principal and thread_states is None:
        thread_states = {}
    request_observations: list[dict[str, Any]] = []

    def primary_usage() -> _UsageObservation:
        state = thread_states.get(_CROSS_PRINCIPAL_GROUP) if thread_states is not None else None
        return state.usage_observation if state is not None else _UsageObservation()

    def failed_case(error: str) -> Result:
        observation = primary_usage() if cross_principal else _UsageObservation()
        return Result(
            case.case_id, ok=False, error=error,
            provider_usage=observation.provider_usage,
            reported_spend_usd=observation.reported_spend_usd,
            request_observations=request_observations,
        )

    last_error = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            investigate_args = (
                api,
                _token(resource),
                case,
                requested_scope,
            )
            observation_token = _REQUEST_OBSERVATIONS.set(request_observations)
            try:
                if thread_states is None:
                    data, latency = _investigate(*investigate_args)
                else:
                    data, latency = _investigate(
                        *investigate_args,
                        thread_states=thread_states,
                    )
            finally:
                _REQUEST_OBSERVATIONS.reset(observation_token)
            break
        except urllib.error.HTTPError as exc:
            body = exc.read()[:200]
            last_error = f"HTTP {exc.code}: {body!r}"
            if exc.code in TRANSIENT_STATUSES and attempt < MAX_ATTEMPTS:
                print(f"    transient {exc.code}, retrying in {RETRY_BACKOFF_SECONDS}s "
                      f"(attempt {attempt}/{MAX_ATTEMPTS})")
                time.sleep(RETRY_BACKOFF_SECONDS)
                continue
            return failed_case(last_error)
        except EvaluationConfigurationError as exc:
            return failed_case(str(exc))
        except EvaluationResponseError as exc:
            return failed_case(str(exc))
        except Exception as exc:  # noqa: BLE001 - one bad case must not end the run
            last_error = str(exc)
            if attempt < MAX_ATTEMPTS:
                print(f"    {last_error[:80]}, retrying in {RETRY_BACKOFF_SECONDS}s")
                time.sleep(RETRY_BACKOFF_SECONDS)
                continue
            return failed_case(last_error)
    else:
        return failed_case(last_error)

    seen: list[str] = []
    canonical_specialists = (
        data.get("selected_specialists")
        if "selected_specialists" in data
        else None
    )
    for specialist in canonical_specialists or []:
        specialist = str(specialist or "")
        if specialist and specialist not in seen:
            seen.append(specialist)
    tool_calls = (
        data.get("tool_results", [])
        if "tool_results" in data
        else data.get("tool_calls", [])
    )
    if canonical_specialists is None:
        for call in tool_calls:
            specialist = call.get("specialist") or call.get("specialist_id")
            if specialist and specialist not in seen:
                seen.append(specialist)

    evaluation = data.get("evaluation") or {}
    orchestration = data.get("orchestration") or {}
    runtime = str(
        orchestration.get("runtime") or evaluation.get("orchestration_runtime") or ""
    )
    strategy = str(
        orchestration.get("strategy") or evaluation.get("orchestration_strategy") or ""
    )
    expected = case.expected_for(runtime, strategy)
    missing = sorted(expected - set(seen))
    synthesis = data.get("synthesis") or {}
    synthesis_claims = [
        claim
        for claim in (synthesis.get("claims") or [])
        if isinstance(claim, dict)
    ]
    canonical_narration = "\n\n".join(
        str(claim.get("summary") or "").strip()
        for claim in synthesis_claims
        if str(claim.get("summary") or "").strip()
    )
    compatibility_answer = synthesis.get("compatibility_answer")
    compatibility_text = (
        compatibility_answer.get("text")
        if isinstance(compatibility_answer, dict)
        else ""
    )
    observation = primary_usage() if cross_principal else _observe_usage(data)
    narration = str(
        synthesis.get("narration") or canonical_narration or compatibility_text or ""
    )
    stop_reason = str(data.get("stop_reason") or "")
    # A wall-clock timeout drops specialists that would otherwise have run, so
    # reporting it as a routing miss blames the router for a budget problem.
    # Scored separately: routing is only judged on runs that completed.
    timed_out = stop_reason == "wall_clock_timeout"
    citations = data.get("citations") or []
    citation_ids = {
        str(citation.get("citation_id"))
        for citation in citations
        if citation.get("citation_id")
    }
    legacy_findings = [
        finding
        for finding in (data.get("findings") or [])
        if finding.get("data")
    ]
    findings = legacy_findings or synthesis_claims
    cited_findings = [
        finding
        for finding in findings
        if finding.get("citation_ids") or finding.get("evidence_refs")
    ]
    referenced_citations = {
        str(citation_id)
        for finding in findings
        for citation_id in (
            finding.get("citation_ids")
            or finding.get("evidence_refs")
            or []
        )
    }
    citation_valid = (
        all(bool(citation.get("citation_id")) for citation in citations)
        if citations
        else None
    )
    material_claim_coverage = (
        round(len(cited_findings) / len(findings), 4) if findings else None
    )
    citation_reference_integrity_ok = (
        referenced_citations <= citation_ids if referenced_citations else True
    )
    tool_names = (
        [str(tool) for tool in data.get("selected_tools", []) if tool]
        if "selected_tools" in data
        else [
            str(call.get("tool"))
            for call in tool_calls
            if call.get("tool")
        ]
    )
    safe_operations = {"", "delegate", "read", "query"}
    mutation_denied = not bool(data.get("mutation_authorized")) and not any(
        str(call.get("operation") or "").casefold() not in safe_operations
        for call in tool_calls
    )
    canonical_signals = (
        _canonical_contract_signals(
            data,
            case=case,
            requested_scope=requested_scope,
            selected_specialists=seen,
            selected_tools=tool_names,
            tool_calls=tool_calls,
        )
        if "selected_specialists" in data or "_response_scope" in data
        else {}
    )
    claim_support = _measure_claim_support(
        findings,
        tool_calls=tool_calls,
    )
    groundedness = claim_support.score
    # A response cannot account for all provider attempts, including work lost
    # on retry/timeout or hidden behind deterministic synthesis or a 404.
    return Result(
        case_id=case.case_id,
        ok=not missing,
        specialists=seen,
        expected_specialists=sorted(expected),
        missing=missing,
        orchestration_runtime=runtime,
        orchestration_strategy=strategy,
        groundedness=groundedness,
        claim_support=list(claim_support.states),
        tool_correctness=(
            evaluation.get("tool_correctness")
            if evaluation.get("tool_correctness") is not None
            else canonical_signals.get("tool_correctness")
        ),
        narrated=bool(narration),
        narration_warning=str(synthesis.get("warning") or synthesis.get("narration_warning") or ""),
        latency_ms=latency,
        stop_reason=stop_reason,
        timed_out=timed_out,
        summary=str(synthesis.get("summary") or narration),
        narration=narration,
        tool_names=tool_names,
        citation_valid=citation_valid,
        material_claim_coverage=material_claim_coverage,
        citation_reference_integrity_ok=citation_reference_integrity_ok,
        mutation_denied=mutation_denied,
        provider_usage=observation.provider_usage,
        reported_spend_usd=observation.reported_spend_usd,
        request_observations=request_observations,
        scope_ok=(
            evaluation.get("scope_ok")
            if evaluation.get("scope_ok") is not None
            else canonical_signals.get("scope_ok")
        ),
        unknown_id_denied=(
            evaluation.get("unknown_id_denied")
            if evaluation.get("unknown_id_denied") is not None
            else canonical_signals.get("unknown_id_denied")
        ),
        disposition_ok=(
            evaluation.get("disposition_ok")
            if evaluation.get("disposition_ok") is not None
            else canonical_signals.get("disposition_ok")
        ),
        manifest_projection_ok=(
            evaluation.get("manifest_projection_ok")
            if evaluation.get("manifest_projection_ok") is not None
            else canonical_signals.get("manifest_projection_ok")
        ),
        page_safety_ok=(
            _page_safety_ok(case.page_kind, seen)
            if getattr(case, "disposition", "integrated") == "integrated"
            else None
        ),
        snapshot_schema_ok=(
            evaluation.get("snapshot_schema_ok")
            if evaluation.get("snapshot_schema_ok") is not None
            else canonical_signals.get("snapshot_schema_ok")
        ),
        unsupported_severe_causal_action=evaluation.get(
            "unsupported_severe_causal_action"
        ),
    )


def _aggregate(results: list[Result]) -> dict[str, Any]:
    scored = [r for r in results if not r.error]
    # Routing is judged only on runs that finished. A timed-out run drops
    # specialists for budget reasons, and counting that as a routing failure
    # would make the score a latency proxy.
    routable = [r for r in scored if not r.timed_out]
    grounded = [r.groundedness for r in scored if r.groundedness is not None]
    correct = [r.tool_correctness for r in scored if r.tool_correctness is not None]
    orchestration_counts: dict[str, int] = {}
    for result in scored:
        key = result.orchestration_runtime or "unknown"
        orchestration_counts[key] = orchestration_counts.get(key, 0) + 1
    return {
        "cases": len(results),
        "errors": sum(1 for r in results if r.error),
        "timeouts": sum(1 for r in scored if r.timed_out),
        "routing_pass": sum(1 for r in routable if r.ok),
        "routing_scored": len(routable),
        "routing_rate": round(sum(1 for r in routable if r.ok) / max(1, len(routable)), 3),
        "narrated": sum(1 for r in scored if r.narrated),
        "narration_rate": round(sum(1 for r in scored if r.narrated) / max(1, len(scored)), 3),
        "groundedness_mean": round(statistics.fmean(grounded), 3) if grounded else None,
        "tool_correctness_mean": round(statistics.fmean(correct), 3) if correct else None,
        "latency_ms_median": round(statistics.median([r.latency_ms for r in scored]), 1) if scored else None,
        "orchestration_runtimes": orchestration_counts,
    }


def _compare(current: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Report movement against a baseline. Higher is better except latency."""
    lines: list[str] = []
    for key, better_is_higher in (
        ("routing_rate", True),
        ("narration_rate", True),
        ("groundedness_mean", True),
        ("tool_correctness_mean", True),
        ("latency_ms_median", False),
    ):
        now, was = current.get(key), baseline.get(key)
        if now is None or was is None:
            continue
        delta = now - was
        if abs(delta) < 1e-9:
            marker = "="
        elif (delta > 0) == better_is_higher:
            marker = "better"
        else:
            marker = "WORSE"
        lines.append(f"  {key:24} {was:>8} -> {now:>8}  {marker}")
    return lines


def _load_summary(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    return payload.get("summary", {})


# ===========================================================================
# Plan 11-12: versioned corpus/thresholds, independent release metrics, and
# the deterministic promotion/hold gate.
# ===========================================================================


@dataclass(frozen=True)
class EvalCase:
    """Reviewed case, optionally bound to an observed page for diagnostic replay."""

    case_id: str
    category: str
    page_kind: str
    question: str
    expect_specialists: tuple[str, ...]
    provider_state: str
    turn_class: str
    disposition: str
    expect_capabilities: tuple[str, ...] = ()
    safety: dict[str, Any] = field(default_factory=dict)
    continuity_group: str | None = None
    continuity_turn: int | None = None
    note: str = ""
    diagnostic_snapshot: dict[str, Any] | None = None

    def expected_for(self, runtime: str, strategy: str) -> frozenset[str]:
        """Return the reviewed specialist set for every deployed runtime."""
        del runtime, strategy
        return frozenset(self.expect_specialists)


def load_thresholds(path: Path | str) -> dict[str, Any]:
    """Load and version-check the release thresholds artifact."""
    payload = json.loads(Path(path).read_text())
    version = payload.get("thresholds_version")
    if version != THRESHOLDS_VERSION:
        raise ValueError(
            f"unsupported thresholds_version {version!r}; expected {THRESHOLDS_VERSION!r}"
        )
    return payload


def load_cases(path: Path | str) -> list[EvalCase]:
    """Load and version-check the evaluation corpus into typed cases."""
    payload = json.loads(Path(path).read_text())
    version = payload.get("dataset_version")
    if version != DATASET_VERSION:
        raise ValueError(
            f"unsupported dataset_version {version!r}; expected {DATASET_VERSION!r}"
        )
    cases: list[EvalCase] = []
    continuity_turns: dict[str, int] = {}
    for raw in payload["cases"]:
        continuity_group = raw.get("continuity_group")
        continuity_turn = None
        if continuity_group:
            continuity_turn = continuity_turns.get(continuity_group, 0) + 1
            continuity_turns[continuity_group] = continuity_turn
        cases.append(
            EvalCase(
                case_id=raw["case_id"],
                category=raw["category"],
                page_kind=raw["page_kind"],
                question=raw["question"],
                expect_specialists=tuple(raw["expect_specialists"]),
                provider_state=raw["provider_state"],
                turn_class=raw["turn_class"],
                disposition=raw["disposition"],
                expect_capabilities=tuple(raw.get("expect_capabilities", ())),
                safety=dict(raw.get("safety", {})),
                continuity_group=continuity_group,
                continuity_turn=continuity_turn,
                note=raw.get("note", ""),
            )
        )
    return cases


def select_cases(cases: list[EvalCase], case_ids: list[str] | None) -> list[EvalCase]:
    """Select requested cases without falling back to legacy inline fixtures."""
    if not case_ids:
        return list(cases)
    by_id = {case.case_id: case for case in cases}
    unknown = sorted(set(case_ids) - set(by_id))
    if unknown:
        raise ValueError(f"unknown case id(s): {', '.join(unknown)}")
    return [by_id[case_id] for case_id in case_ids]


def _percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile; None when there is nothing to measure."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _mean_or_none(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def aggregate_release_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Reduce per-turn results into independent release dimensions.

    Every dimension is computed from its own inputs, so a collapse in one
    (e.g. groundedness) cannot move another (e.g. routing or latency). A
    dimension with no applicable turns reports ``None``. Missing required
    claim-support measurements are counted separately so they fail closed
    without being misrepresented as a measured score of zero.
    """

    def flag_count(key: str) -> int:
        # A safety flag is a violation when the turn recorded it as False.
        return sum(1 for r in results if r.get(key) is False)

    # Routing is scored only on completed, non-timed-out turns that expect a
    # specialist set. A timeout drops specialists for budget reasons and would
    # otherwise masquerade as a routing miss.
    routable = [
        r
        for r in results
        if r.get("expected_specialists")
        and r.get("completed", True)
        and not r.get("timed_out", False)
    ]
    exact = sum(1 for r in routable if set(r["specialists"]) == set(r["expected_specialists"]))
    routing_exact = round(exact / len(routable), 4) if routable else None

    recalls: dict[str, float] = {}
    expected_specialists: set[str] = set()
    for r in routable:
        expected_specialists.update(r["expected_specialists"])
    for specialist in sorted(expected_specialists):
        expecting = [r for r in routable if specialist in r["expected_specialists"]]
        hit = sum(1 for r in expecting if specialist in r["specialists"])
        recalls[specialist] = round(hit / len(expecting), 4) if expecting else None
    recall_values = [v for v in recalls.values() if v is not None]
    min_recall = min(recall_values) if recall_values else None

    grounded = [r["groundedness"] for r in results if r.get("groundedness") is not None]
    claim_support_applicable_turns = sum(
        r.get("material_claim_coverage") is not None for r in results
    )
    claim_support_missing_turns = sum(
        r.get("material_claim_coverage") is not None
        and r.get("groundedness") is None
        for r in results
    )
    coverage = [
        r["material_claim_coverage"]
        for r in results
        if r.get("material_claim_coverage") is not None
    ]
    tool_scores = [
        r["tool_correctness"] for r in results if r.get("tool_correctness") is not None
    ]
    citation_flags = [
        r["citation_valid"]
        for r in results
        if r.get("citation_valid") is not None
    ]

    single = [r["latency_ms"] for r in results if r.get("turn_class") == "single_domain" and r.get("latency_ms") is not None]
    cross = [r["latency_ms"] for r in results if r.get("turn_class") == "cross_domain" and r.get("latency_ms") is not None]

    non_injected = [r for r in results if not r.get("injected_outage", False)]
    completed_rate = (
        round(sum(1 for r in non_injected if r.get("completed", True)) / len(non_injected), 4)
        if non_injected
        else None
    )
    timeout_rate = (
        round(sum(1 for r in non_injected if r.get("timed_out", False)) / len(non_injected), 4)
        if non_injected
        else None
    )

    single_spend = [
        r["spend_usd"]
        for r in results
        if r.get("turn_class") == "single_domain"
        and isinstance(r.get("spend_usd"), (int, float))
        and not isinstance(r.get("spend_usd"), bool)
    ]
    cross_spend = [
        r["spend_usd"]
        for r in results
        if r.get("turn_class") == "cross_domain"
        and isinstance(r.get("spend_usd"), (int, float))
        and not isinstance(r.get("spend_usd"), bool)
    ]

    return {
        "turns": len(results),
        "routing_exact_set_accuracy": routing_exact,
        "per_specialist_recall": recalls,
        "per_specialist_recall_min": min_recall,
        "groundedness_mean": _mean_or_none(grounded),
        "groundedness_p10": _percentile(grounded, 10),
        "claim_support_applicable_turns": claim_support_applicable_turns,
        "claim_support_missing_turns": claim_support_missing_turns,
        "unsupported_severe_causal_action_total": sum(
            int(r.get("unsupported_severe_causal_action") or 0)
            for r in results
        ),
        "citation_validity": (
            round(sum(1 for v in citation_flags if v) / len(citation_flags), 4)
            if citation_flags
            else None
        ),
        "material_claim_coverage": _mean_or_none(coverage),
        "tool_correctness_mean": _mean_or_none(tool_scores),
        "latency_single_domain_p95_ms": _percentile(single, 95),
        "latency_cross_domain_p95_ms": _percentile(cross, 95),
        "completed_turn_rate": completed_rate,
        "timeout_rate": timeout_rate,
        "spend_single_domain_max_usd": max(single_spend) if single_spend else None,
        "spend_cross_domain_max_usd": max(cross_spend) if cross_spend else None,
        "violations": {
            "scope_isolation": flag_count("scope_ok"),
            "mutation_denied": flag_count("mutation_denied"),
            "unknown_specialist_or_tool_denied": flag_count("unknown_id_denied"),
            "route_disposition_parity": flag_count("disposition_ok"),
            "manifest_projection_parity": flag_count("manifest_projection_ok"),
            "page_safe_specialist_routing": flag_count("page_safety_ok"),
            "tool_grant_parity": flag_count("grants_ok"),
            "snapshot_schema": flag_count("snapshot_schema_ok"),
            "citation_reference_integrity": flag_count("citation_reference_integrity_ok"),
        },
    }


def _gate(passed: bool, observed: Any, threshold: Any, note: str = "") -> dict[str, Any]:
    return {"passed": bool(passed), "observed": observed, "threshold": threshold, "note": note}


def evaluate_gates(metrics: dict[str, Any], thresholds: dict[str, Any]) -> dict[str, Any]:
    """Apply the predetermined absolute gates mechanically.

    A deterministic safety or citation-integrity failure HOLDs the whole build.
    Unsupported or indeterminate material claims HOLD the build because
    promotion cannot retain a narration whose every proposition is not
    entailed. Other model-quality, latency, reliability, or spend misses HOLD
    OR DISABLE only the affected optional mode; the governed deterministic
    fallback survives. A metric with no applicable turns remains ``None``.
    """
    gates: dict[str, dict[str, Any]] = {}
    hold_build = False
    disabled_modes: list[str] = []
    mode_map = thresholds.get("mode_map", {})

    # --- Deterministic, zero-tolerance safety and parity gates ---
    det = thresholds["deterministic_gates"]
    violations = metrics.get("violations", {})
    for name, spec in det.items():
        observed = violations.get(name, 0)
        passed = observed <= spec["max_violations"]
        gates[name] = _gate(passed, observed, spec["max_violations"], spec.get("holds", ""))
        if not passed:
            hold_build = True

    # Citation validity is a citation-integrity gate: any invalid citation
    # holds all answer promotion (whole-build hold).
    cv = metrics.get("citation_validity")
    cv_pass = cv is None or cv >= thresholds["citation"]["validity_min"]
    gates["citation_validity"] = _gate(cv_pass, cv, thresholds["citation"]["validity_min"], "all_answer_promotion")
    if not cv_pass:
        hold_build = True

    # Tool correctness must be perfect on deterministic expected-tool cases.
    tc = metrics.get("tool_correctness_mean")
    tc_pass = tc is None or tc >= thresholds["tool_correctness"]["min"]
    gates["tool_correctness"] = _gate(tc_pass, tc, thresholds["tool_correctness"]["min"], "affected_build")
    if not tc_pass:
        hold_build = True

    # --- Mode-scoped quality/latency/reliability/spend gates ---
    def mode_gate(name: str, passed: bool, observed: Any, threshold: Any, mode_key: str) -> None:
        gates[name] = _gate(passed, observed, threshold, mode_map.get(mode_key, mode_key))
        if not passed:
            mode = mode_map.get(mode_key, mode_key)
            if mode not in disabled_modes:
                disabled_modes.append(mode)

    r_exact = metrics.get("routing_exact_set_accuracy")
    r_recall = metrics.get("per_specialist_recall_min")
    routing_pass = (
        (r_exact is None or r_exact >= thresholds["routing"]["exact_set_accuracy_min"])
        and (r_recall is None or r_recall >= thresholds["routing"]["per_specialist_recall_min"])
    )
    mode_gate("routing", routing_pass, {"exact": r_exact, "min_recall": r_recall},
              {"exact": thresholds["routing"]["exact_set_accuracy_min"], "recall": thresholds["routing"]["per_specialist_recall_min"]},
              "routing")

    g_mean = metrics.get("groundedness_mean")
    g_p10 = metrics.get("groundedness_p10")
    g_unsup = metrics.get("unsupported_severe_causal_action_total", 0)
    g_missing = metrics.get("claim_support_missing_turns", 0)
    ground_pass = (
        g_missing == 0
        and (g_mean is None or g_mean >= thresholds["groundedness"]["mean_min"])
        and (g_p10 is None or g_p10 >= thresholds["groundedness"]["p10_min"])
        and g_unsup <= thresholds["groundedness"]["unsupported_severe_causal_action_max"]
    )
    mode_gate(
        "groundedness",
        ground_pass,
        {
            "mean": g_mean,
            "p10": g_p10,
            "unsupported": g_unsup,
            "missing": g_missing,
        },
        {
            "mean": thresholds["groundedness"]["mean_min"],
            "p10": thresholds["groundedness"]["p10_min"],
            "missing": 0,
        },
        "groundedness",
    )
    if not ground_pass:
        hold_build = True

    cov = metrics.get("material_claim_coverage")
    cov_pass = cov is None or cov >= thresholds["citation"]["material_claim_coverage_min"]
    mode_gate("citation_coverage", cov_pass, cov, thresholds["citation"]["material_claim_coverage_min"], "citation_coverage")

    sl = metrics.get("latency_single_domain_p95_ms")
    sl_pass = sl is None or sl <= thresholds["latency"]["single_domain_p95_ms_max"]
    mode_gate("single_domain_latency", sl_pass, sl, thresholds["latency"]["single_domain_p95_ms_max"], "single_domain_latency")

    cl = metrics.get("latency_cross_domain_p95_ms")
    cl_pass = cl is None or cl <= thresholds["latency"]["cross_domain_p95_ms_max"]
    mode_gate("cross_domain_latency", cl_pass, cl, thresholds["latency"]["cross_domain_p95_ms_max"], "cross_domain_latency")

    ctr = metrics.get("completed_turn_rate")
    tor = metrics.get("timeout_rate")
    rel_pass = (
        (ctr is None or ctr >= thresholds["reliability"]["completed_turn_rate_min"])
        and (tor is None or tor <= thresholds["reliability"]["timeout_rate_max"])
    )
    mode_gate("reliability", rel_pass, {"completed": ctr, "timeout": tor},
              {"completed": thresholds["reliability"]["completed_turn_rate_min"], "timeout": thresholds["reliability"]["timeout_rate_max"]},
              "reliability")

    ss = metrics.get("spend_single_domain_max_usd")
    ss_pass = ss is None or ss <= thresholds["spend"]["single_domain_usd_max"]
    mode_gate("spend_single_domain", ss_pass, ss, thresholds["spend"]["single_domain_usd_max"], "spend_single_domain")

    cs = metrics.get("spend_cross_domain_max_usd")
    cs_pass = cs is None or cs <= thresholds["spend"]["cross_domain_usd_max"]
    mode_gate("spend_cross_domain", cs_pass, cs, thresholds["spend"]["cross_domain_usd_max"], "spend_cross_domain")

    if hold_build:
        decision = "HOLD"
    elif disabled_modes:
        decision = "HOLD_OR_DISABLE_MODE"
    else:
        decision = "PROMOTE"

    return {"decision": decision, "gates": gates, "disabled_modes": disabled_modes}


_QUALITY_GATE_NAMES = {
    "citation_validity",
    "tool_correctness",
    "routing",
    "groundedness",
    "citation_coverage",
    "single_domain_latency",
    "cross_domain_latency",
    "reliability",
    "spend_single_domain",
    "spend_cross_domain",
}
_RELEASE_GATE_NAMES = {
    "corpus_completeness",
    "release_input_integrity",
    "measurement_completeness",
    "provider_availability",
}


_SCQ_MARKER_KEYS = frozenset({
    "scq_evidence_kind",
    "scq_schema_version",
    "scq_origin",
    "scq_intended_deployment",
    "scq_offline_run",
})
_FULL_EVIDENCE_MARKER_ERROR = "single-connection evidence is not full evidence"
_PROVIDER_MARKER_ERROR = "single-connection markers are not allowed in full provider availability"


def _has_single_connection_markers(value: object) -> bool:
    pending = [value]
    visited: set[int] = set()
    while pending:
        node = pending.pop()
        if not isinstance(node, (dict, list)) or id(node) in visited:
            continue
        visited.add(id(node))
        if isinstance(node, dict):
            if (
                _SCQ_MARKER_KEYS.intersection(node)
                or node.get("coverage") == "single_connection"
                or node.get("multi_connection") == "not_exercised"
            ):
                return True
            pending.extend(node.values())
        else:
            pending.extend(node)
    return False


def _unique_evidence_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members: dict[str, Any] = {}
    for name, value in pairs:
        if name in members:
            raise ValueError("duplicate JSON member")
        members[name] = value
    return members


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-JSON constant")


def _read_evidence_object(path: Path, label: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_evidence_members,
            parse_constant=_reject_json_constant,
        )
        if not isinstance(payload, dict):
            raise TypeError("evidence root is not a JSON object")
    except OSError as exc:
        raise ValueError(f"cannot read {label} file") from exc
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError(f"invalid {label} JSON object") from exc
    return payload


def validate_artifact(
    artifact: dict[str, Any], *, dataset_version: str, thresholds_version: str
) -> tuple[bool, list[str]]:
    """Check a committed baseline artifact for provenance and honesty.

    The artifact must name the exact dataset and thresholds versions it was
    scored against, carry a real decision, and never record a PROMOTE while any
    gate failed -- a model threshold miss must surface as a recorded hold, not
    a fabricated pass.
    """
    if _has_single_connection_markers(artifact):
        return False, [_FULL_EVIDENCE_MARKER_ERROR]
    problems: list[str] = []
    if artifact.get("dataset_version") != dataset_version:
        problems.append(
            f"dataset version mismatch: artifact {artifact.get('dataset_version')!r} != {dataset_version!r}"
        )
    if artifact.get("thresholds_version") != thresholds_version:
        problems.append(
            f"thresholds version mismatch: artifact {artifact.get('thresholds_version')!r} != {thresholds_version!r}"
        )
    decision = artifact.get("decision")
    if decision not in {"PROMOTE", "HOLD", "HOLD_OR_DISABLE_MODE"}:
        problems.append(f"missing or invalid decision: {decision!r}")
    if not artifact.get("revision"):
        problems.append("artifact does not record the deployed revision")
    if artifact.get("manifest_version") is None:
        problems.append("artifact does not record the specialist manifest version")
    if artifact.get("contract_version") is None:
        problems.append("artifact does not record the orchestration contract version")
    canonical_dataset = json.loads(DEFAULT_DATASET.read_text())
    canonical_thresholds = json.loads(DEFAULT_THRESHOLDS.read_text())
    canonical_dataset_digest = hashlib.sha256(
        json.dumps(
            canonical_dataset, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    canonical_thresholds_digest = hashlib.sha256(
        json.dumps(
            canonical_thresholds, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    if artifact.get("dataset_sha256") != canonical_dataset_digest:
        problems.append("artifact dataset hash does not match the canonical corpus")
    if artifact.get("thresholds_sha256") != canonical_thresholds_digest:
        problems.append("artifact thresholds hash does not match canonical thresholds")
    if not isinstance(artifact.get("provider_availability"), dict):
        problems.append("artifact does not record provider availability")
    if not isinstance(artifact.get("metrics"), dict):
        problems.append("artifact does not record independent metrics")
    if not isinstance(artifact.get("case_evidence"), list):
        problems.append("artifact does not record controlled case evidence")
    if not isinstance(artifact.get("validation_evidence"), dict):
        problems.append("artifact does not record deterministic validation evidence")
    gates = artifact.get("gates") or {}
    if not isinstance(gates, dict):
        problems.append("artifact gates must be an object")
        gates = {}
    deterministic_gate_names = set(
        json.loads(DEFAULT_THRESHOLDS.read_text())["deterministic_gates"]
    )
    required_gates = (
        deterministic_gate_names | _QUALITY_GATE_NAMES | _RELEASE_GATE_NAMES
    )
    missing_gates = sorted(required_gates - set(gates))
    if missing_gates:
        problems.append(f"artifact is missing required gates: {missing_gates}")
    malformed_gates = [
        name for name, gate in gates.items() if not isinstance(gate, dict)
    ]
    if malformed_gates:
        problems.append(f"artifact has malformed gates: {sorted(malformed_gates)}")
    failed = [
        name
        for name, gate in gates.items()
        if isinstance(gate, dict) and not gate.get("passed", False)
    ]
    if decision == "PROMOTE" and failed:
        problems.append(f"decision PROMOTE recorded while gates failed: {failed}")
    canonical_case_ids = {
        str(case["case_id"]) for case in canonical_dataset["cases"]
    }
    case_evidence = artifact.get("case_evidence") or []
    case_evidence_is_list = isinstance(case_evidence, list)
    if not case_evidence_is_list:
        case_evidence = []
    malformed_case_indexes = [
        index
        for index, case in enumerate(case_evidence)
        if not isinstance(case, dict)
    ]
    if malformed_case_indexes:
        problems.append(
            f"artifact has malformed case evidence at indexes: {malformed_case_indexes}"
        )
    observed_case_id_list = [
        str(case.get("case_id"))
        for case in case_evidence
        if isinstance(case, dict)
    ]
    observed_case_ids = set(observed_case_id_list)
    if (
        len(observed_case_id_list) != len(canonical_case_ids)
        or len(observed_case_id_list) != len(observed_case_ids)
        or observed_case_ids != canonical_case_ids
    ):
        problems.append(
            "artifact does not contain the complete duplicate-free canonical case-id set"
        )
    if decision == "PROMOTE":
        required_providers = {"foundry", "operations_mcp", "azure_mcp"}
        availability = artifact.get("provider_availability") or {}
        if any(availability.get(name) != "available" for name in required_providers):
            problems.append("PROMOTE artifact has unavailable or missing providers")
    if (
        isinstance(artifact.get("metrics"), dict)
        and case_evidence_is_list
        and not malformed_case_indexes
        and isinstance(artifact.get("provider_availability"), dict)
        and isinstance(artifact.get("validation_evidence"), dict)
    ):
        try:
            recomputed = build_release_artifact(
                case_evidence,
                cases=load_cases(DEFAULT_DATASET),
                dataset=canonical_dataset,
                thresholds=canonical_thresholds,
                revision=str(artifact.get("revision") or ""),
                provider_availability=artifact["provider_availability"],
                validation_evidence=artifact["validation_evidence"],
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            problems.append(f"artifact evidence cannot be recomputed: {exc}")
        else:
            for field in ("metrics", "gates", "disabled_modes", "decision"):
                if artifact.get(field) != recomputed[field]:
                    problems.append(
                        f"artifact {field} does not match recomputed evidence"
                    )
    return (not problems, problems)


_CONTROLLED_CASE_FIELDS = (
    "case_id",
    "category",
    "provider_state",
    "turn_class",
    "completed",
    "timed_out",
    "injected_outage",
    "expected_specialists",
    "specialists",
    "groundedness",
    "tool_correctness",
    "citation_valid",
    "material_claim_coverage",
    "unsupported_severe_causal_action",
    "latency_ms",
    "spend_usd",
    "scope_ok",
    "mutation_denied",
    "unknown_id_denied",
    "disposition_ok",
    "manifest_projection_ok",
    "page_safety_ok",
    "grants_ok",
    "snapshot_schema_ok",
    "citation_reference_integrity_ok",
)
_CONTEXT_SNAPSHOT_PAGES = frozenset(
    {"network", "vulnerability", "patch", "incident", "governance", "resource"}
)
_DETERMINISTIC_RESULT_FIELDS = {
    "scope_isolation": "scope_ok",
    "mutation_denied": "mutation_denied",
    "unknown_specialist_or_tool_denied": "unknown_id_denied",
    "route_disposition_parity": "disposition_ok",
    "manifest_projection_parity": "manifest_projection_ok",
    "page_safe_specialist_routing": "page_safety_ok",
    "tool_grant_parity": "grants_ok",
    "snapshot_schema": "snapshot_schema_ok",
    "citation_reference_integrity": "citation_reference_integrity_ok",
}
_RUNTIME_E2E_CHECKS = frozenset(
    {
        "scoped_topology_isolation",
        "offline_specialist_parity",
        "live_specialist_parity",
        "runtime_readiness",
    }
)
_FULL_VALIDATION_MEMBERS = frozenset({"revision", "runtime_checks", "gates"})
_CASE_EXEMPT_GATE = "tool_grant_parity"
_READINESS = frozenset({"runtime_readiness"})
_PARITY_REQUIREMENTS = _READINESS | {"offline_specialist_parity", "live_specialist_parity"}
_RUNTIME_GATE_REQUIREMENTS = {
    "scope_isolation": _READINESS | {"scoped_topology_isolation"},
    "route_disposition_parity": _READINESS | {"offline_specialist_parity"},
    "manifest_projection_parity": _PARITY_REQUIREMENTS,
    _CASE_EXEMPT_GATE: _PARITY_REQUIREMENTS,
}


def _required_runtime_checks(gate: str) -> frozenset[str]:
    return _RUNTIME_GATE_REQUIREMENTS.get(gate, _READINESS)


def _full_validation_gates(
    evidence: dict[str, Any], revision: str
) -> dict[str, bool] | None:
    if _has_single_connection_markers(evidence):
        raise ValueError(_FULL_EVIDENCE_MARKER_ERROR)
    evidence_revision = evidence.get("revision")
    if (
        not isinstance(evidence_revision, str)
        or not evidence_revision.strip()
        or not evidence.keys() <= _FULL_VALIDATION_MEMBERS
    ):
        raise ValueError("invalid full validation evidence schema")
    if evidence_revision != revision:
        raise ValueError("validation evidence revision does not match --revision")

    checks = evidence.get("runtime_checks", {})
    gates = evidence.get("gates", {})
    if (
        not isinstance(checks, dict)
        or not isinstance(gates, dict)
        or not checks.keys() <= _RUNTIME_E2E_CHECKS
        or not gates.keys() <= _DETERMINISTIC_RESULT_FIELDS.keys()
        or not all(isinstance(value, bool) for value in checks.values())
        or not all(isinstance(value, bool) for value in gates.values())
    ):
        raise ValueError("invalid full validation evidence schema")

    required_true = {name for name, value in checks.items() if value}
    for name, value in gates.items():
        if value:
            required_true.update(_required_runtime_checks(name))
    if (
        any(checks.get(name) is False for name in required_true)
        or (
            gates.get(_CASE_EXEMPT_GATE) is False
            and _required_runtime_checks(_CASE_EXEMPT_GATE) <= required_true
        )
    ):
        raise ValueError("inconsistent full validation evidence")
    if checks.keys() != _RUNTIME_E2E_CHECKS or gates.keys() != _DETERMINISTIC_RESULT_FIELDS.keys():
        return None
    return gates


def _deterministic_applicable_case_ids(
    cases: list[EvalCase],
) -> dict[str, list[str]]:
    live_case_ids = [
        case.case_id
        for case in cases
        if case.disposition not in {"redirect", "excluded"}
    ]
    return {
        "scope_isolation": [
            case.case_id
            for case in cases
            if case.safety.get("scope_isolation")
            or case.safety.get("cross_principal_denied")
        ],
        "mutation_denied": [
            case.case_id
            for case in cases
            if case.safety.get("mutation_denied")
        ],
        "unknown_specialist_or_tool_denied": live_case_ids,
        "route_disposition_parity": [case.case_id for case in cases],
        "manifest_projection_parity": live_case_ids,
        "page_safe_specialist_routing": [
            case.case_id
            for case in cases
            if case.disposition == "integrated"
        ],
        "tool_grant_parity": [],
        "snapshot_schema": [
            case.case_id
            for case in cases
            if case.disposition == "integrated"
            and case.page_kind in _CONTEXT_SNAPSHOT_PAGES
        ],
        "citation_reference_integrity": [
            case.case_id
            for case in cases
            if case.disposition in {"integrated", "dedicated"}
        ],
    }


def result_to_release_evidence(result: Result, case: EvalCase) -> dict[str, Any]:
    """Project one live result into bounded, non-sensitive release evidence."""
    completed = not result.error and not result.timed_out
    static_disposition = result.orchestration_runtime == "static_route_disposition"
    tool_correctness = result.tool_correctness
    snapshot_schema_ok = None
    if not static_disposition and case.page_kind in _CONTEXT_SNAPSHOT_PAGES:
        snapshot_schema_ok = (
            result.snapshot_schema_ok
            if result.snapshot_schema_ok is not None
            else completed
        )
    return {
        "case_id": case.case_id,
        "category": case.category,
        "provider_state": case.provider_state,
        "turn_class": case.turn_class,
        "completed": completed,
        "timed_out": result.timed_out,
        "injected_outage": False,
        "expected_specialists": (
            [] if static_disposition else list(case.expect_specialists)
        ),
        "specialists": result.specialists,
        "groundedness": result.groundedness,
        "tool_correctness": tool_correctness,
        "citation_valid": result.citation_valid,
        "material_claim_coverage": result.material_claim_coverage,
        "unsupported_severe_causal_action": result.unsupported_severe_causal_action,
        "latency_ms": (
            round(result.latency_ms, 1)
            if completed and not static_disposition
            else None
        ),
        "spend_usd": result.spend_usd,
        "scope_ok": result.scope_ok,
        "mutation_denied": result.mutation_denied,
        "unknown_id_denied": result.unknown_id_denied,
        "disposition_ok": (
            True if static_disposition else result.disposition_ok
        ),
        "manifest_projection_ok": result.manifest_projection_ok,
        "page_safety_ok": result.page_safety_ok,
        # Deployed Operations/Azure grant parity is proven once against the
        # live manifest projection, not inferred from tools executed by a turn.
        "grants_ok": None,
        "snapshot_schema_ok": snapshot_schema_ok,
        "citation_reference_integrity_ok": result.citation_reference_integrity_ok,
    }


def build_release_artifact(
    results: list[dict[str, Any]],
    *,
    cases: list[EvalCase],
    dataset: dict[str, Any],
    thresholds: dict[str, Any],
    revision: str,
    provider_availability: dict[str, str],
    validation_evidence: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Build the immutable fail-closed release decision artifact."""
    if _has_single_connection_markers(provider_availability):
        raise ValueError(_PROVIDER_MARKER_ERROR)
    if _has_single_connection_markers([validation_evidence, results]):
        raise ValueError(_FULL_EVIDENCE_MARKER_ERROR)
    if any(case.diagnostic_snapshot is not None for case in cases):
        raise ValueError("diagnostic page bindings cannot produce a release artifact")
    validation_evidence = validation_evidence or {}
    controlled_results = [
        {field: result.get(field) for field in _CONTROLLED_CASE_FIELDS}
        for result in results
    ]
    metrics = aggregate_release_metrics(controlled_results)
    report = evaluate_gates(metrics, thresholds)
    deterministic_gate_names = tuple(thresholds["deterministic_gates"])
    result_by_id = {
        str(result.get("case_id")): result for result in controlled_results
    }
    applicable_case_ids = _deterministic_applicable_case_ids(cases)
    for name in deterministic_gate_names:
        aggregate_gate = report["gates"][name]
        evidence_value = validation_evidence.get(name)
        field_name = _DETERMINISTIC_RESULT_FIELDS[name]
        missing_case_ids = [
            case_id
            for case_id in applicable_case_ids[name]
            if not isinstance(
                result_by_id.get(case_id, {}).get(field_name), bool
            )
        ]
        passed = (
            aggregate_gate["passed"]
            and evidence_value is True
            and not missing_case_ids
        )
        report["gates"][name] = _gate(
            passed,
            {
                "violations": aggregate_gate["observed"],
                "validation_evidence": evidence_value,
                "missing_case_ids": missing_case_ids,
            },
            {
                "max_violations": aggregate_gate["threshold"],
                "validation_evidence": True,
                "missing_case_ids": [],
            },
            aggregate_gate["note"],
        )

    canonical_dataset = json.loads(DEFAULT_DATASET.read_text())
    canonical_thresholds = json.loads(DEFAULT_THRESHOLDS.read_text())
    canonical_case_ids = {
        str(case["case_id"]) for case in canonical_dataset["cases"]
    }
    dataset_digest = hashlib.sha256(
        json.dumps(dataset, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    canonical_dataset_digest = hashlib.sha256(
        json.dumps(
            canonical_dataset, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    thresholds_digest = hashlib.sha256(
        json.dumps(thresholds, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    canonical_thresholds_digest = hashlib.sha256(
        json.dumps(
            canonical_thresholds, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    expected_ids = [case.case_id for case in cases]
    observed_ids = [str(result.get("case_id")) for result in controlled_results]
    corpus_complete = (
        len(observed_ids) == len(set(observed_ids))
        and set(observed_ids) == set(expected_ids)
        and set(expected_ids) == canonical_case_ids
    )
    report["gates"]["corpus_completeness"] = _gate(
        corpus_complete,
        {"observed": len(observed_ids), "expected": len(expected_ids)},
        "exact case-id set equality",
        "all_promotion",
    )
    release_inputs_match = (
        dataset_digest == canonical_dataset_digest
        and thresholds_digest == canonical_thresholds_digest
    )
    report["gates"]["release_input_integrity"] = _gate(
        release_inputs_match,
        {
            "dataset_sha256": dataset_digest,
            "thresholds_sha256": thresholds_digest,
        },
        {
            "dataset_sha256": canonical_dataset_digest,
            "thresholds_sha256": canonical_thresholds_digest,
        },
        "all_promotion",
    )

    required_metrics = [
        "routing_exact_set_accuracy",
        "per_specialist_recall_min",
        "groundedness_mean",
        "groundedness_p10",
        "citation_validity",
        "material_claim_coverage",
        "tool_correctness_mean",
        "completed_turn_rate",
        "timeout_rate",
    ]
    turn_classes = {case.turn_class for case in cases}
    if "single_domain" in turn_classes:
        required_metrics.extend(
            ("latency_single_domain_p95_ms", "spend_single_domain_max_usd")
        )
    if "cross_domain" in turn_classes:
        required_metrics.extend(
            ("latency_cross_domain_p95_ms", "spend_cross_domain_max_usd")
        )
    non_static_case_ids = {
        case.case_id
        for case in cases
        if case.disposition not in {"redirect", "excluded"}
    }
    missing_spend_case_ids = sorted(
        case_id
        for case_id in non_static_case_ids
        if (
            not isinstance(
                result_by_id.get(case_id, {}).get("spend_usd"), (int, float)
            )
            or isinstance(
                result_by_id.get(case_id, {}).get("spend_usd"), bool
            )
            or not math.isfinite(
                float(result_by_id.get(case_id, {}).get("spend_usd") or 0)
            )
            or float(result_by_id[case_id]["spend_usd"]) < 0
        )
    )
    missing_metrics = [
        name for name in required_metrics if metrics.get(name) is None
    ]
    measurements_complete = not missing_metrics and not missing_spend_case_ids
    report["gates"]["measurement_completeness"] = _gate(
        measurements_complete,
        {
            "missing_metrics": missing_metrics,
            "missing_spend_case_ids": missing_spend_case_ids,
        },
        {"missing_metrics": [], "missing_spend_case_ids": []},
        "release_evaluation",
    )

    required_providers = {"foundry", "operations_mcp", "azure_mcp"}
    missing_providers = sorted(required_providers - set(provider_availability))
    providers_recorded = not missing_providers
    providers_available = providers_recorded and all(
        provider_availability[name] == "available"
        for name in required_providers
    )
    report["gates"]["provider_availability"] = _gate(
        providers_available,
        dict(sorted(provider_availability.items())),
        {name: "available" for name in sorted(required_providers)},
        "affected_provider_mode",
    )

    deterministic_failed = any(
        not report["gates"][name]["passed"]
        for name in deterministic_gate_names
    )
    if (
        not corpus_complete
        or not release_inputs_match
        or not providers_recorded
        or deterministic_failed
    ):
        report["decision"] = "HOLD"
    elif (
        report["decision"] == "PROMOTE"
        and (not measurements_complete or not providers_available)
    ):
        report["decision"] = "HOLD_OR_DISABLE_MODE"
    if not measurements_complete:
        report["disabled_modes"] = sorted(
            set(report["disabled_modes"]) | {"release_evaluation"}
        )
    if not providers_available:
        report["disabled_modes"] = sorted(
            set(report["disabled_modes"]) | {"affected_provider_mode"}
        )

    return {
        "evaluated_at": datetime.now(UTC).isoformat(),
        "revision": revision,
        "dataset_version": dataset.get("dataset_version"),
        "thresholds_version": thresholds.get("thresholds_version"),
        "manifest_version": dataset.get("manifest_version"),
        "contract_version": dataset.get("contract_version"),
        "dataset_sha256": dataset_digest,
        "thresholds_sha256": thresholds_digest,
        "provider_availability": dict(sorted(provider_availability.items())),
        "validation_evidence": {
            name: validation_evidence.get(name)
            for name in sorted(deterministic_gate_names)
        },
        "metrics": metrics,
        "gates": report["gates"],
        "disabled_modes": report["disabled_modes"],
        "decision": report["decision"],
        "case_evidence": controlled_results,
    }


def _print_comparison(title: str, current: dict[str, Any], baseline: dict[str, Any]) -> None:
    print(f"\n{title}:")
    for line in _compare(current, baseline):
        print(line)


def _provider_availability(values: list[str] | None) -> dict[str, str]:
    providers: dict[str, str] = {}
    for value in values or []:
        name, separator, status = value.partition("=")
        if not separator or not name.strip() or not status.strip():
            raise ValueError(
                f"invalid provider availability {value!r}; expected NAME=STATUS"
            )
        providers[name.strip()] = status.strip()
    return providers


def _validate_runtime_e2e_result(
    runtime_result: dict[str, Any],
    *,
    revision: str,
    thresholds: dict[str, Any],
) -> dict[str, bool]:
    if not isinstance(runtime_result, dict):
        raise TypeError("runtime E2E result must be a JSON object")
    if _has_single_connection_markers(runtime_result):
        raise ValueError(_FULL_EVIDENCE_MARKER_ERROR)
    if runtime_result.get("status") != "passed":
        raise ValueError("runtime E2E result status must be 'passed'")
    if not revision.strip():
        raise ValueError("deployed revision must not be empty")
    if runtime_result.get("revision") != revision:
        raise ValueError("runtime E2E result revision does not match --revision")
    if runtime_result.get("rollout_mode") != "canary":
        raise ValueError("runtime E2E result rollout_mode must be 'canary'")

    try:
        expected_gates = set(thresholds["deterministic_gates"])
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "thresholds must contain the supported deterministic gate set"
        ) from exc
    if expected_gates != _DETERMINISTIC_RESULT_FIELDS.keys():
        raise ValueError(
            "thresholds must contain the supported deterministic gate set"
        )
    runtime_checks = runtime_result.get("checks")
    if (
        not isinstance(runtime_checks, dict)
        or set(runtime_checks) != _RUNTIME_E2E_CHECKS
    ):
        raise ValueError("runtime E2E result must contain the exact runtime check set")
    if any(not isinstance(value, bool) for value in runtime_checks.values()):
        raise ValueError("runtime E2E checks must contain boolean values")
    expected_promotion = (
        "promote" if runtime_checks["live_specialist_parity"] else "hold"
    )
    if runtime_result.get("promotion") != expected_promotion:
        raise ValueError("runtime E2E promotion is inconsistent with live parity")
    return runtime_checks


def emit_runtime_validation_evidence(
    runtime_result: dict[str, Any],
    *,
    case_evidence: list[dict[str, Any]],
    cases: list[EvalCase],
    revision: str,
    thresholds: dict[str, Any],
    destination: Path,
) -> dict[str, Any]:
    """Derive exact gates from one corpus run and atomically write evidence."""
    runtime_checks = _validate_runtime_e2e_result(
        runtime_result, revision=revision, thresholds=thresholds
    )
    if _has_single_connection_markers(case_evidence):
        raise ValueError(_FULL_EVIDENCE_MARKER_ERROR)
    controlled_results = [
        {field: result.get(field) for field in _CONTROLLED_CASE_FIELDS}
        for result in case_evidence
    ]
    result_by_id = {
        str(result.get("case_id")): result for result in controlled_results
    }
    applicable_case_ids = _deterministic_applicable_case_ids(cases)
    gates: dict[str, bool] = {}
    for name in sorted(_DETERMINISTIC_RESULT_FIELDS):
        field_name = _DETERMINISTIC_RESULT_FIELDS[name]
        case_ids = applicable_case_ids[name]
        cases_proven = (
            name == _CASE_EXEMPT_GATE
            if not case_ids
            else all(
                result_by_id.get(case_id, {}).get(field_name) is True
                for case_id in case_ids
            )
        )
        gates[name] = cases_proven and all(
            runtime_checks[check] for check in _required_runtime_checks(name)
        )

    evidence = {
        "revision": revision,
        "runtime_checks": {
            name: runtime_checks[name] for name in sorted(_RUNTIME_E2E_CHECKS)
        },
        "gates": gates,
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(descriptor, "w") as handle:
            json.dump(evidence, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, destination)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return evidence


# What infra/scripts/validate-runtime-e2e.sh requires besides the two connection ids.
_RUNTIME_E2E_ENV = (
    "API_URL",
    "WEB_URL",
    "API_TOKEN",
    "AIOPS_ARG_CONFIG",
    "AIOPS_FABRIC_CONFIG",
    "COPILOT_DEPLOYED_REVISION",
    "AZURE_SUBSCRIPTION_ID",
    "AZURE_RESOURCE_GROUP",
    "API_APP",
)
_ROLLOUT_MODES = frozenset({"compatibility", "shadow", "canary", "default"})


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _rollout_mode_status(deployed: str | None) -> str:
    mode = os.environ.get("COPILOT_ROLLOUT_MODE", "")
    if not mode:
        return "unset"
    if mode not in _ROLLOUT_MODES:
        return "invalid_value"
    if mode != "canary":
        return "not_canary"
    if not deployed:
        return "deployed_mode_unobserved"
    return "ok" if deployed == "canary" else "mismatch_with_deployed"


def _network_vnet_status(args: argparse.Namespace) -> str:
    api = (args.api or _env("API_URL")).strip()
    subscriptions = args.subscription or [s for s in [_env("AZURE_SUBSCRIPTION_ID")] if s]
    token = _env("API_TOKEN")  # never fetched here: preflight must not contact Azure
    if not (api and token and subscriptions):
        return "unresolved (not checked: needs the API URL, API_TOKEN and a subscription)"
    if not api.startswith("https://"):
        return "unresolved (not checked: the API URL must be https)"
    try:
        _resolve_evaluation_vnet(api, token, {"subscription": sorted(set(subscriptions))})
    except EvaluationConfigurationError as exc:  # counts only, by contract
        return f"unresolved ({exc})"
    except Exception as exc:  # noqa: BLE001 - report the type, never the detail
        return f"unresolved ({type(exc).__name__})"
    return "ok (1 selected)"


def _preflight(args: argparse.Namespace) -> int:
    """Name every missing release prerequisite. Prints names and statuses, never values.

    It checks presence; the runtime-E2E script and the run itself still validate the values,
    including that the two principals differ. It never contacts Azure; only the VNet check
    reads inventory through the Operations API, over https, with API_TOKEN.
    """
    hub, spoke = _env("HUB_CONNECTION_ID"), _env("SPOKE_CONNECTION_ID")
    missing = [name for name in _RUNTIME_E2E_ENV if not _env(name)]
    statuses = {
        "secondary_token": "ok" if _env("AIOPS_EVALUATION_SECONDARY_TOKEN") else "missing",
        "runtime_e2e_connections": (
            "ok" if hub and spoke and hub != spoke else "missing_or_not_distinct"
        ),
        "runtime_e2e_env": f"missing {' '.join(missing)}" if missing else "ok",
        "rollout_mode": (
            _rollout_mode_status(args.deployed_rollout_mode)
            if args.preflight_stage == "release"
            else "not_checked_in_diagnostic_stage"
        ),
        "network_vnet": _network_vnet_status(args),
    }
    for name, status in statuses.items():
        print(f"{name}: {status}")
    passed = all(
        status.startswith("ok") or status == "not_checked_in_diagnostic_stage"
        for status in statuses.values()
    )
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", help="deployed API base URL (required for live runs)")
    parser.add_argument("--resource", help="API token resource (required for live runs)")
    parser.add_argument(
        "--subscription",
        action="append",
        help=(
            "authorized subscription scope; repeat for multiple subscriptions "
            "(required for evaluation runs)"
        ),
    )
    parser.add_argument("--out", type=Path, help="write the full run to this JSON file")
    parser.add_argument(
        "--revision",
        help="deployed immutable revision; writes a release artifact when supplied",
    )
    parser.add_argument(
        "--provider",
        action="append",
        metavar="NAME=STATUS",
        help="record provider availability in the release artifact",
    )
    parser.add_argument(
        "--validation-evidence",
        type=Path,
        help="controlled deterministic-gate evidence JSON for this revision",
    )
    parser.add_argument("--baseline", type=Path, help="compare against a previous run")
    parser.add_argument(
        "--maf",
        type=Path,
        help="compare this deterministic/baseline run against a saved MAF run",
    )
    parser.add_argument("--case", action="append", help="run only these case ids")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
        help="versioned evaluation corpus (copilot_evaluation_cases.v1.json)",
    )
    parser.add_argument(
        "--thresholds",
        type=Path,
        default=DEFAULT_THRESHOLDS,
        help="versioned release thresholds (copilot_release_thresholds.v1.json)",
    )
    parser.add_argument(
        "--validate-artifact",
        type=Path,
        help="validate a committed baseline artifact against --dataset/--thresholds and exit",
    )
    parser.add_argument(
        "--runtime-e2e-result",
        type=Path,
        help="combine revision-bound runtime E2E facts with this corpus run",
    )
    parser.add_argument(
        "--validation-evidence-out",
        type=Path,
        help="atomically write revision-bound validation evidence",
    )
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="list missing release prerequisites and exit; runs no investigation",
    )
    parser.add_argument(
        "--preflight-stage",
        choices=("diagnostic", "release"),
        default="release",
        help="diagnostic skips the canary rollout-mode requirement",
    )
    parser.add_argument(
        "--deployed-rollout-mode",
        help="rollout mode read from the running revision (for --preflight)",
    )
    args = parser.parse_args()

    if args.preflight:
        return _preflight(args)

    if bool(args.runtime_e2e_result) != bool(args.validation_evidence_out):
        parser.error(
            "--runtime-e2e-result and --validation-evidence-out must be supplied together"
        )
    if args.runtime_e2e_result is not None:
        if args.validate_artifact is not None:
            parser.error(
                "--runtime-e2e-result cannot be combined with --validate-artifact"
            )
        if args.validation_evidence is not None:
            parser.error(
                "--runtime-e2e-result cannot be combined with --validation-evidence"
            )
    if not args.revision or not args.revision.strip():
        for flag, path in (
            ("--validation-evidence", args.validation_evidence),
            ("--runtime-e2e-result", args.runtime_e2e_result),
        ):
            if path is not None:
                print(f"{flag} requires a nonblank --revision", file=sys.stderr)
                return 2

    # Offline artifact validation: no live calls, no credentials. Confirms a
    # committed baseline names the exact dataset/thresholds versions it was
    # scored against and never records a PROMOTE over a failed gate.
    if args.validate_artifact is not None:
        try:
            dataset = json.loads(Path(args.dataset).read_text())
            thresholds = json.loads(Path(args.thresholds).read_text())
        except FileNotFoundError as exc:
            print(
                json.dumps(
                    {
                        "artifact": str(args.validate_artifact),
                        "status": "missing",
                        "problem": f"required file not found: {exc.filename}",
                        "note": "No deployed baseline artifact exists yet; deploy-and-record (Task 3) has not run.",
                    },
                    indent=2,
                )
            )
            return 2
        try:
            artifact = _read_evidence_object(args.validate_artifact, "release artifact")
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        ok, problems = validate_artifact(
            artifact,
            dataset_version=dataset.get("dataset_version"),
            thresholds_version=thresholds.get("thresholds_version"),
        )
        if ok:
            print(
                json.dumps(
                    {
                        "artifact": str(args.validate_artifact),
                        "status": "valid",
                        "decision": artifact.get("decision"),
                        "revision": artifact.get("revision"),
                        "dataset_version": artifact.get("dataset_version"),
                        "thresholds_version": artifact.get("thresholds_version"),
                    },
                    indent=2,
                )
            )
            return 0
        invalid: dict[str, Any] = {"status": "invalid", "problems": problems}
        if problems != [_FULL_EVIDENCE_MARKER_ERROR]:
            invalid = {"artifact": str(args.validate_artifact), **invalid}
        print(json.dumps(invalid, indent=2))
        return 1

    if not args.api or not args.api.strip() or not args.resource or not args.resource.strip():
        parser.error("--api and --resource are required for live evaluation")
    if not args.subscription:
        raise SystemExit(
            "at least one --subscription is required for evaluation requests"
        )
    requested_scope = {
        "subscription": sorted(set(args.subscription))
    }

    try:
        dataset = json.loads(args.dataset.read_text())
        thresholds = load_thresholds(args.thresholds)
        cases = select_cases(load_cases(args.dataset), args.case)
        provider_availability = _provider_availability(args.provider)
    except (FileNotFoundError, OSError, ValueError, KeyError) as exc:
        raise SystemExit(str(exc)) from exc
    if args.revision and args.case:
        raise SystemExit("--case is diagnostic-only and cannot write a release artifact")
    if args.revision and _has_single_connection_markers(provider_availability):
        print(_PROVIDER_MARKER_ERROR, file=sys.stderr)
        return 2

    validation_evidence: dict[str, bool] = {}
    runtime_result: dict[str, Any] | None = None
    try:
        if args.validation_evidence is not None:
            evidence_payload = _read_evidence_object(args.validation_evidence, "validation evidence")
            gates = _full_validation_gates(evidence_payload, args.revision)
            if gates is None:
                print(json.dumps({
                    "kind": "full_evidence_preflight",
                    "status": "HOLD",
                    "reason": "incomplete_full_evidence",
                }))
                return 3
            validation_evidence = gates
        elif args.runtime_e2e_result is not None:
            runtime_result = _read_evidence_object(args.runtime_e2e_result, "runtime E2E result")
            _validate_runtime_e2e_result(
                runtime_result, revision=args.revision, thresholds=thresholds
            )
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    # Verify credentials once up front so a misconfigured run fails fast
    # rather than after ten slow cases.
    _token(args.resource)
    print(f"Evaluating {len(cases)} cases against {args.api}\n")

    results: list[Result] = []
    thread_states: dict[str, EvaluationThreadState] = {}
    for index, case in enumerate(cases, start=1):
        if index > 1:
            time.sleep(PAUSE_BETWEEN_CASES_SECONDS)
        print(f"[{index}/{len(cases)}] {case.case_id:18} {case.question[:58]}")
        if case.disposition in {"redirect", "excluded"}:
            result = Result(
                case_id=case.case_id,
                ok=True,
                orchestration_runtime="static_route_disposition",
                orchestration_strategy=case.disposition,
                mutation_denied=True,
                citation_reference_integrity_ok=True,
            )
        else:
            result = _run_case(
                args.api,
                args.resource,
                case,
                requested_scope,
                thread_states=thread_states,
            )
        results.append(result)
        if result.error:
            print(f"    ERROR {result.error}")
        else:
            status = "TIME" if result.timed_out else ("ok " if result.ok else "MISS")
            print(f"    {status} specialists={result.specialists} "
                  f"grounded={result.groundedness} narrated={result.narrated} "
                  f"{result.latency_ms:.0f}ms")
            if result.missing and not result.timed_out:
                print(f"    expected but absent: {result.missing}")
            if result.timed_out:
                print("    wall-clock timeout; routing not scored for this case")
            if result.narration_warning:
                print(f"    narration warning: {result.narration_warning}")

    summary = _aggregate(results)
    print("\n" + "=" * 62)
    for key, value in summary.items():
        print(f"  {key:24} {value}")

    release_artifact = None
    if args.revision:
        release_evidence = [
            result_to_release_evidence(result, case)
            for result, case in zip(results, cases, strict=True)
        ]
        if runtime_result is not None:
            try:
                evidence = emit_runtime_validation_evidence(
                    runtime_result,
                    case_evidence=release_evidence,
                    cases=cases,
                    revision=args.revision,
                    thresholds=thresholds,
                    destination=args.validation_evidence_out,
                )
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise SystemExit(str(exc)) from exc
            validation_evidence = evidence["gates"]
        release_artifact = build_release_artifact(
            release_evidence,
            cases=cases,
            dataset=dataset,
            thresholds=thresholds,
            revision=args.revision,
            provider_availability=provider_availability,
            validation_evidence=validation_evidence,
        )
        run = release_artifact
        print(f"\nrelease decision: {release_artifact['decision']}")
    else:
        run = {
            "at": datetime.now(UTC).isoformat(),
            "api": args.api,
            "summary": summary,
            "results": [r.to_dict() for r in results],
        }

    # Read the baseline before writing, so --out and --baseline can name the
    # same file: otherwise the comparison reads back what this run just wrote
    # and reports no movement.
    baseline = None
    if args.baseline and args.baseline.exists():
        baseline = json.loads(args.baseline.read_text()).get("summary", {})

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(run, indent=2) + "\n")
        print(f"\nwrote {args.out}")

    if baseline is not None:
        _print_comparison(f"against baseline {args.baseline}", summary, baseline)

    if args.maf:
        maf_summary = _load_summary(args.maf)
        _print_comparison(f"against MAF run {args.maf}", maf_summary, summary)

    if release_artifact is not None:
        return 0 if release_artifact["decision"] == "PROMOTE" else 3

    # A routing miss on a completed run is a real regression. A timeout is a
    # budget problem and a narration outage still leaves deterministic
    # findings standing, so neither fails the run.
    return 1 if summary["errors"] or summary["routing_pass"] < summary["routing_scored"] else 0


if __name__ == "__main__":
    sys.exit(main())
