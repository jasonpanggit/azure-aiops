"""Azure AI Foundry prompt agent client for the Operations Copilot.

The Copilot answers in two stages, and the split is deliberate:

1. **Retrieval** is done by the Semantic Knowledge Layer, exactly as every
   other read route does it. Facts come from the governed ontology snapshot.
2. **Narration** is done by a Foundry *prompt agent*, which is given only the
   retrieved context and is instructed to answer strictly from it.

The model therefore never invents inventory. If retrieval returns nothing the
Copilot says so rather than letting the model fill the gap, which is what the
UI's "will not do: invent unsupported answers" trust boundary promises.

Foundry prompt agents have no ARM/Terraform resource type — they are created
through the data plane (see ``infra/scripts/create-foundry-agent.sh``). This
module only *invokes* an already-provisioned agent, so a missing or
misconfigured agent degrades to retrieval-only answers instead of failing the
request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from operations.specialist_manifest import load_specialist_manifest

_LOGGER = logging.getLogger(__name__)

ENV_PROJECT_ENDPOINT = "FOUNDRY_PROJECT_ENDPOINT"
ENV_AGENT_NAME = "FOUNDRY_AGENT_NAME"
ENV_API_VERSION = "FOUNDRY_API_VERSION"
ENV_TIMEOUT = "FOUNDRY_TIMEOUT_SECONDS"
ENV_MAX_RETRIES = "FOUNDRY_MAX_RETRIES"
ENV_CIRCUIT_THRESHOLD = "FOUNDRY_CIRCUIT_BREAKER_THRESHOLD"
ENV_CIRCUIT_RESET_SECONDS = "FOUNDRY_CIRCUIT_BREAKER_RESET_SECONDS"

# The Foundry "projects (new)" data plane is versioned with the literal string
# `v1`, not a date. See the Microsoft quickstart sample for prompt agents.
DEFAULT_API_VERSION = "v1"
_SPECIALIST_MANIFEST = load_specialist_manifest()
SPECIALIST_IDS = _SPECIALIST_MANIFEST.specialist_ids
DEFAULT_TIMEOUT_SECONDS = 60.0
SPECIALIST_CONTRACT_VERSION = "network-finding.v1"
EXECUTIVE_SPECIALIST_ID = "executive_summary"
MAX_SYNTHESIS_FINDINGS = 25
MAX_RETAINED_SYNTHESIS_EVIDENCE = 50
MAX_CONTEXT_CHARS = 24_000
_MAX_CONTEXT_CHARS = MAX_CONTEXT_CHARS
_MUTATION_WORDS = ("delete", "create", "update", "modify", "execute", "apply", "remediate")
_TRUE_ENV_VALUES = frozenset({"1", "true", "yes", "on"})


def narration_only_required() -> bool:
    """Keep mediated Azure retrieval and hosted tool execution mutually exclusive."""

    return any(
        os.environ.get(name, "").strip()
        for name in (
            "AIOPS_AZURE_MCP_URL",
            "AIOPS_AZURE_MCP_AUDIENCE",
            "AIOPS_AZURE_MCP_API_CLIENT_ID",
        )
    )


def _version_pinning_required() -> bool:
    return (
        os.environ.get("AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED", "").strip().casefold()
        in _TRUE_ENV_VALUES
    )

# Entra scope for the Foundry data plane. Distinct from the ARM scope: an ARM
# token is rejected by the agents endpoint.
FOUNDRY_SCOPE = "https://ai.azure.com/.default"

# Tokens are cached until shortly before expiry. The renewal margin absorbs
# clock skew and in-flight request latency.
_TOKEN_RENEWAL_MARGIN_SECONDS = 300.0

# Reliability defaults (SLO-driven; see docs/pilot/RELIABILITY.md). Retries
# are bounded and only cover transient network/5xx failures -- a malformed
# response or an empty answer is a content problem, not a transport one, and
# retrying it would not help. The circuit breaker exists so a Foundry outage
# degrades every request to retrieval-only immediately (bounded latency)
# instead of every concurrent request separately paying the full retry/
# timeout budget against a dependency that is already down.
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5
DEFAULT_CIRCUIT_BREAKER_THRESHOLD = 5
DEFAULT_CIRCUIT_BREAKER_RESET_SECONDS = 60.0

# HTTP status codes worth retrying: request-rate/backpressure and transient
# upstream failures. 4xx client errors (bad prompt, auth) are not retried.
_RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}
_FOUNDRY_CALL_EXECUTOR = ThreadPoolExecutor(
    max_workers=8,
    thread_name_prefix="foundry-call",
)


def _set_response_socket_timeout(response: Any, timeout: float) -> None:
    """Narrow the active HTTP socket timeout as the wall-clock budget shrinks."""

    socket = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
    if socket is not None:
        socket.settimeout(max(0.001, timeout))


def _read_response_until(response: Any, *, deadline: float) -> bytes:
    """Read one available chunk at a time without letting drip traffic reset expiry."""

    chunks: list[bytes] = []
    read_chunk = getattr(response, "read1", None) or response.read
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Foundry response exceeded its time budget")
        _set_response_socket_timeout(response, remaining)
        chunk = read_chunk(64 * 1024)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


class FoundryAgentError(RuntimeError):
    """The Foundry agent could not produce an answer."""


class FoundryAgentNotConfigured(FoundryAgentError):
    """No Foundry agent is configured for this deployment."""


class FoundryCircuitOpenError(FoundryAgentError):
    """The circuit breaker is open; the Foundry call was short-circuited."""


class _RetryableFoundryError(FoundryAgentError):
    """A transient failure worth retrying (network error or 5xx/429)."""


class _CircuitBreaker:
    """Minimal open/closed circuit breaker guarding the Foundry endpoint.

    Half-open probing is intentionally omitted: the reset window itself acts
    as the probe interval, and the next call after it elapses is allowed
    through and re-opens the circuit immediately on failure. This keeps the
    breaker's behavior easy to reason about and test without a third state.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_CIRCUIT_BREAKER_THRESHOLD,
        reset_seconds: float = DEFAULT_CIRCUIT_BREAKER_RESET_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failure_threshold = max(1, failure_threshold)
        self._reset_seconds = max(0.0, reset_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at = 0.0

    def before_call(self) -> None:
        with self._lock:
            if self._failures < self._failure_threshold:
                return
            elapsed = self._clock() - self._opened_at
            if elapsed < self._reset_seconds:
                raise FoundryCircuitOpenError(
                    "Foundry agent circuit breaker is open after repeated "
                    "failures; degrading to retrieval-only"
                )
            # Reset window elapsed: allow one probing call through by
            # resetting the failure count. A renewed failure re-opens it.
            self._failures = 0

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self._failure_threshold:
                self._opened_at = self._clock()

    @property
    def is_open(self) -> bool:
        with self._lock:
            if self._failures < self._failure_threshold:
                return False
            return (self._clock() - self._opened_at) < self._reset_seconds


@dataclass(frozen=True)
class AgentAnswer:
    """A narrated answer plus the provenance needed to render it honestly."""

    text: str
    agent_name: str
    model: str = ""
    grounded: bool = True
    agent_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "agent_name": self.agent_name,
            "model": self.model,
            "grounded": self.grounded,
            "agent_version": self.agent_version,
        }


def _agent_contract(agent_id: str) -> dict[str, Any]:
    """Return the manifest-derived validation contract for one specialist."""

    try:
        return _SPECIALIST_MANIFEST.output_contracts()[agent_id.casefold()]
    except KeyError as exc:
        raise FoundryAgentError(f"unknown specialist {agent_id!r}") from exc


def parse_specialist_findings(
    text: str,
    *,
    evidence_refs: set[str],
    resource_ids: set[str] | None = None,
    agent_id: str = "network",
) -> list[dict[str, Any]]:
    """Validate the small, cited contract emitted by a specialist.

    Foundry is an untrusted narrator. This parser deliberately accepts no
    prose wrapper and requires every claim to point at evidence supplied by the
    local orchestrator. Each agent has domain-specific required fields.
    """
    contract = _agent_contract(agent_id)
    required = contract["required"]
    
    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise FoundryAgentError(f"{agent_id} specialist output is not valid JSON") from exc
    if not isinstance(payload, dict) or set(payload) != {"findings"}:
        raise FoundryAgentError(f"{agent_id} specialist output must contain only findings")
    findings = payload["findings"]
    if not isinstance(findings, list) or len(findings) > 25:
        raise FoundryAgentError(f"{agent_id} specialist findings are not bounded")
    
    validated: list[dict[str, Any]] = []
    for finding in findings:
        if not isinstance(finding, dict) or set(finding) != required:
            raise FoundryAgentError(
                f"{agent_id} specialist finding schema is invalid; expected {required}, got {set(finding)}"
            )
        if not isinstance(finding["finding_id"], str) or not finding["finding_id"].strip():
            raise FoundryAgentError(f"{agent_id} finding id is required")
        
        # Validate resource_ids if present (not required for incident, executive_summary)
        if "resource_ids" in required:
            if not isinstance(finding["resource_ids"], list) or any(
                not isinstance(value, str) or not value.startswith("/subscriptions/")
                for value in finding["resource_ids"]
            ):
                raise FoundryAgentError(f"{agent_id} finding resource IDs are invalid")
            if resource_ids is not None and not set(finding["resource_ids"]) <= resource_ids:
                raise FoundryAgentError(f"{agent_id} finding introduced an uncited resource")
        
        # Validate agent-specific domain fields
        refs = finding["evidence_refs"]
        if not isinstance(refs, list) or not refs or not set(refs) <= evidence_refs:
            raise FoundryAgentError(f"{agent_id} finding citation is missing or invalid")
        
        # Validate common fields
        if finding["confidence"] not in {"high", "medium", "low", "unknown"}:
            raise FoundryAgentError(f"{agent_id} finding confidence is invalid")
        if finding["freshness"] not in {"fresh", "stale", "partial", "unavailable", "unknown"}:
            raise FoundryAgentError(f"{agent_id} finding freshness is invalid")
        if not isinstance(finding["uncertainty"], list) or any(
            not isinstance(value, str) for value in finding["uncertainty"]
        ):
            raise FoundryAgentError(f"{agent_id} finding uncertainty is invalid")
        if not isinstance(finding["actionable"], bool) or not isinstance(finding["next_check"], str):
            raise FoundryAgentError(f"{agent_id} finding action contract is invalid")
        if len(finding["next_check"]) > 240 or not finding["next_check"].strip():
            raise FoundryAgentError(f"{agent_id} finding next check is not bounded")
        if not isinstance(finding["summary"], str) or not finding["summary"].strip():
            raise FoundryAgentError(f"{agent_id} finding summary is required")
        
        # Reject mutation instructions
        text_values = json.dumps(finding, ensure_ascii=False).casefold()
        if any(word in text_values for word in _MUTATION_WORDS):
            raise FoundryAgentError(f"{agent_id} specialist output contains mutation instructions")
        
        validated.append(finding)
    return validated


def normalize_cited_findings(
    tool_results: Iterable[Mapping[str, Any]],
    *,
    selected_resource_ids: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Project specialist tool results into normalized, cited findings.

    Executive synthesis is the one place a second model sees the output of the
    first, so it is given the smallest honest projection: who reported it, what
    status it carried, and which evidence identifiers back it. Tool arguments,
    raw provider payloads, and anything the specialist said about its own
    reasoning are dropped here rather than filtered later, because a field that
    is never assembled cannot leak. A result with no evidence is not a
    material finding and is omitted entirely.
    """

    selected_ids = {
        str(resource_id).casefold()
        for resource_id in selected_resource_ids
        if str(resource_id).strip()
    }
    findings: list[dict[str, Any]] = []
    for result in tool_results:
        if not isinstance(result, Mapping):
            continue
        specialist_id = str(result.get("specialist_id") or "")
        tool = str(result.get("tool") or "")
        call_id = str(result.get("call_id") or f"{specialist_id}:{tool}")
        refs = [
            # The orchestrator mints one citation per evidence row as
            # `tool:<call_id>:<index>`, so derive the same identifier here:
            # synthesis must cite what the result actually published, not a
            # parallel naming scheme that could never be closed against it.
            str(item.get("evidence_id") or f"tool:{call_id}:{index}")
            for index, item in enumerate(result.get("evidence") or [])
            if isinstance(item, Mapping)
        ]
        if not refs:
            continue
        status = str(result.get("status") or "")
        summary = f"{specialist_id} reported {status} from {tool}."
        data = result.get("data")
        if tool == "network_topology" and isinstance(data, Mapping):
            topology_summary = data.get("summary")
            topology = data.get("topology")
            selected_summaries: list[str] = []
            if isinstance(topology, Mapping) and selected_ids:
                candidates: list[Mapping[str, Any]] = []
                for key in ("resources", "hubs", "spokes", "isolated"):
                    value = topology.get(key)
                    if isinstance(value, list):
                        candidates.extend(
                            item for item in value if isinstance(item, Mapping)
                        )
                for item in candidates:
                    resource_id = str(
                        item.get("id")
                        or item.get("resource_id")
                        or item.get("vnet_id")
                        or ""
                    )
                    if resource_id.casefold() not in selected_ids:
                        continue
                    name = str(item.get("name") or resource_id.rsplit("/", 1)[-1])
                    role = str(item.get("role") or item.get("entity_type") or "resource")
                    peer_count = item.get("peer_count")
                    peer_detail = (
                        f", peer_count={peer_count}"
                        if isinstance(peer_count, int)
                        else ""
                    )
                    selected_summaries.append(
                        f"selected {role} {name}{peer_detail}"
                    )
                    if len(selected_summaries) >= 4:
                        break
            if isinstance(topology_summary, Mapping):
                safe_counts = [
                    f"{key}={value}"
                    for key, value in topology_summary.items()
                    if (
                        key.endswith("_count")
                        and isinstance(value, (int, float))
                        and not isinstance(value, bool)
                    )
                ][:8]
                if safe_counts:
                    summary = (
                        f"Scoped network topology reported {status}: "
                        + ", ".join(safe_counts)
                        + "."
                    )
            if selected_summaries:
                summary = (
                    summary.rstrip(".")
                    + "; "
                    + "; ".join(selected_summaries)
                    + "."
                )
        elif tool == "hub_dependents" and isinstance(data, Mapping):
            hub_name = str(data.get("hub_name") or "").strip()
            dependent_count = data.get("dependent_count")
            if hub_name and isinstance(dependent_count, int):
                summary = (
                    f"Hub {hub_name} has {dependent_count} scoped dependent "
                    f"network{'s' if dependent_count != 1 else ''}."
                )
        findings.append(
            {
                "finding_id": call_id,
                "specialist_id": specialist_id,
                "status": status,
                "summary": summary,
                "evidence_refs": refs,
                "observation_status": str(
                    result.get("observation_status") or "current"
                ),
            }
        )
        if len(findings) >= MAX_SYNTHESIS_FINDINGS:
            break
    return findings


def executive_synthesis_input(
    findings: Iterable[Mapping[str, Any]],
    *,
    retained_evidence: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build the bounded, citation-only context handed to executive synthesis.

    Retained evidence is carried so synthesis can reconcile this turn against
    what the thread already holds, but it is reduced to its identity, source,
    status, and observation status: continuity must not become a channel for
    replaying raw provider payloads into a second model.
    """

    payload: dict[str, list[dict[str, Any]]] = {
        "findings": [],
        "retained_evidence": [],
    }

    def fits(candidate: dict[str, list[dict[str, Any]]]) -> bool:
        return len(json.dumps(candidate, default=str, ensure_ascii=False)) <= (
            MAX_CONTEXT_CHARS
        )

    for item in list(findings)[:MAX_SYNTHESIS_FINDINGS]:
        if not isinstance(item, Mapping):
            continue
        finding = {
            "finding_id": str(item.get("finding_id") or ""),
            "specialist_id": str(item.get("specialist_id") or ""),
            "status": str(item.get("status") or ""),
            "summary": str(item.get("summary") or ""),
            "evidence_refs": [],
            "observation_status": str(item.get("observation_status") or "current"),
        }
        for ref in item.get("evidence_refs") or []:
            candidate = deepcopy(payload)
            candidate_finding = deepcopy(finding)
            candidate_finding["evidence_refs"].append(str(ref))
            candidate["findings"].append(candidate_finding)
            if not fits(candidate):
                break
            finding = candidate_finding
        if not finding["evidence_refs"]:
            continue
        candidate = deepcopy(payload)
        candidate["findings"].append(finding)
        if not fits(candidate):
            break
        payload = candidate

    for item in list(retained_evidence)[:MAX_RETAINED_SYNTHESIS_EVIDENCE]:
        if not isinstance(item, Mapping):
            continue
        retained = {
            "evidence_id": str(item.get("evidence_id") or ""),
            "source": str(item.get("source") or ""),
            "status": str(item.get("status") or ""),
            "observation_status": str(
                item.get("observation_status") or "historical"
            ),
        }
        candidate = deepcopy(payload)
        candidate["retained_evidence"].append(retained)
        if not fits(candidate):
            break
        payload = candidate
    return payload


def validate_executive_synthesis(
    text: str,
    *,
    evidence_refs: set[str],
) -> list[dict[str, Any]]:
    """Citation-close executive claims against the specialists' own references.

    The executive agent aggregates; it does not observe. Any claim pointing at
    an identifier no specialist reported is a fabrication regardless of how
    plausible it reads, so the whole synthesis is rejected rather than
    partially accepted.
    """

    return parse_specialist_findings(
        text,
        evidence_refs=set(evidence_refs),
        agent_id=EXECUTIVE_SPECIALIST_ID,
    )


class _TokenProvider:
    """Caches an Entra access token for the Foundry data plane.

    ``DefaultAzureCredential`` resolves the Container App's managed identity in
    Azure and falls back to the developer's CLI login locally, so the same code
    path works in both places without a secret.
    """

    def __init__(self, scope: str = FOUNDRY_SCOPE) -> None:
        self._scope = scope
        self._lock = threading.Lock()
        self._token = ""
        self._expires_on = 0.0
        self._credential: Any | None = None

    def _get_credential(self) -> Any:
        if self._credential is None:
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError as exc:  # pragma: no cover - dependency is declared
                raise FoundryAgentError(
                    "azure-identity is required to call the Foundry agent"
                ) from exc
            self._credential = DefaultAzureCredential()
        return self._credential

    def token(self) -> str:
        with self._lock:
            now = time.time()
            if self._token and now < self._expires_on - _TOKEN_RENEWAL_MARGIN_SECONDS:
                return self._token
            try:
                acquired = self._get_credential().get_token(self._scope)
            except Exception as exc:
                raise FoundryAgentError(
                    "Could not acquire an Entra token for the Foundry data plane"
                ) from exc
            self._token = acquired.token
            self._expires_on = float(acquired.expires_on)
            return self._token


class FoundryPromptAgent:
    """Invokes a Foundry prompt agent over the data-plane REST API.

    ``urllib`` is used rather than the ``azure-ai-projects`` SDK to keep the API
    image free of an extra dependency whose only use would be two HTTP calls.
    The wire contract is small and stable, and every failure is translated into
    a :class:`FoundryAgentError` the router can degrade on.
    """

    def __init__(
        self,
        *,
        project_endpoint: str,
        agent_name: str,
        api_version: str = DEFAULT_API_VERSION,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        token_provider: _TokenProvider | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        circuit_breaker: _CircuitBreaker | None = None,
        sleep: Callable[[float], None] = time.sleep,
        specialist_id: str = "network",
        agent_version: str = "",
    ) -> None:
        endpoint = str(project_endpoint or "").strip().rstrip("/")
        name = str(agent_name or "").strip()
        if not endpoint or not name:
            raise FoundryAgentNotConfigured(
                "A Foundry project endpoint and agent name are both required"
            )
        self.project_endpoint = endpoint
        self.agent_name = name
        self.api_version = api_version or DEFAULT_API_VERSION
        self.timeout_seconds = timeout_seconds
        self._tokens = token_provider or _TokenProvider()
        self.max_retries = max(0, max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._breaker = circuit_breaker or _CircuitBreaker()
        self._sleep = sleep
        self.specialist_id = specialist_id
        self.agent_version = agent_version

    @classmethod
    def from_env(cls, specialist_id: str | None = None) -> FoundryPromptAgent | None:
        """Build from the environment, or ``None`` when unconfigured.

        Returning ``None`` (rather than raising) is what lets a deployment run
        without Foundry: the Copilot then answers with retrieval only.
        """
        endpoint = os.environ.get(ENV_PROJECT_ENDPOINT, "").strip()
        specialist = (specialist_id or "").strip().casefold()
        specialist_name = (
            os.environ.get(f"FOUNDRY_{specialist.upper()}_AGENT_NAME", "").strip()
            if specialist
            else ""
        )
        agent_name = specialist_name or (
            ""
            if specialist == EXECUTIVE_SPECIALIST_ID
            else os.environ.get(ENV_AGENT_NAME, "").strip()
        )
        if not endpoint or not agent_name:
            return None
        agent_version = (
            os.environ.get(f"FOUNDRY_{specialist.upper()}_AGENT_VERSION", "").strip()
            if specialist
            else ""
        )
        if not agent_version and (
            not specialist or specialist == "operations_copilot"
        ):
            agent_version = os.environ.get("FOUNDRY_AGENT_VERSION", "").strip()
        if _version_pinning_required() and not agent_version:
            return None
        try:
            timeout = float(os.environ.get(ENV_TIMEOUT, "") or DEFAULT_TIMEOUT_SECONDS)
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS
        try:
            max_retries = int(os.environ.get(ENV_MAX_RETRIES, "") or DEFAULT_MAX_RETRIES)
        except ValueError:
            max_retries = DEFAULT_MAX_RETRIES
        try:
            circuit_threshold = int(
                os.environ.get(ENV_CIRCUIT_THRESHOLD, "")
                or DEFAULT_CIRCUIT_BREAKER_THRESHOLD
            )
        except ValueError:
            circuit_threshold = DEFAULT_CIRCUIT_BREAKER_THRESHOLD
        try:
            circuit_reset = float(
                os.environ.get(ENV_CIRCUIT_RESET_SECONDS, "")
                or DEFAULT_CIRCUIT_BREAKER_RESET_SECONDS
            )
        except ValueError:
            circuit_reset = DEFAULT_CIRCUIT_BREAKER_RESET_SECONDS
        return cls(
            project_endpoint=endpoint,
            agent_name=agent_name,
            api_version=os.environ.get(ENV_API_VERSION, "").strip()
            or DEFAULT_API_VERSION,
            timeout_seconds=timeout,
            max_retries=max_retries,
            circuit_breaker=_CircuitBreaker(
                failure_threshold=circuit_threshold, reset_seconds=circuit_reset
            ),
            specialist_id=specialist or "network",
            agent_version=agent_version,
        )

    def _post_once(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
        agent_version_override: str | None = None,
    ) -> dict[str, Any]:
        timeout = (
            self.timeout_seconds
            if timeout_seconds is None
            else min(self.timeout_seconds, max(0.001, timeout_seconds))
        )
        deadline = time.monotonic() + timeout
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._tokens.token()}",
        }
        if agent_version_override is not None:
            headers["x-agent-version-override"] = agent_version_override
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = _read_response_until(response, deadline=deadline).decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                detail = _read_response_until(
                    exc,
                    deadline=deadline,
                ).decode("utf-8", errors="replace")[:500]
            except TimeoutError as timeout_exc:
                raise _RetryableFoundryError(
                    "Foundry agent request exceeded its time budget"
                ) from timeout_exc
            if exc.code in _RETRYABLE_HTTP_STATUS:
                raise _RetryableFoundryError(
                    f"Foundry agent request failed with HTTP {exc.code}: {detail}"
                ) from exc
            raise FoundryAgentError(
                f"Foundry agent request failed with HTTP {exc.code}: {detail}"
            ) from exc
        except TimeoutError as exc:
            raise _RetryableFoundryError(
                "Foundry agent request exceeded its time budget"
            ) from exc
        except urllib.error.URLError as exc:
            raise _RetryableFoundryError("Foundry agent endpoint is unreachable") from exc
        try:
            parsed = json.loads(body or "{}")
        except json.JSONDecodeError as exc:
            raise FoundryAgentError("Foundry agent returned a malformed response") from exc
        return parsed if isinstance(parsed, dict) else {}

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        versioned: bool = True,
        timeout_seconds: float | None = None,
        agent_version_override: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self.project_endpoint}{path}"
        if versioned:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}api-version={self.api_version}"

        # Short-circuit before doing any network I/O when the breaker is
        # open, so an ongoing Foundry outage costs one dict lookup instead of
        # a full timeout per concurrent request.
        self._breaker.before_call()

        post_options = (
            {"agent_version_override": agent_version_override}
            if agent_version_override is not None
            else {}
        )
        attempt = 0
        deadline = (
            time.monotonic() + max(0.0, timeout_seconds)
            if timeout_seconds is not None
            else None
        )
        while True:
            try:
                if deadline is None:
                    result = self._post_once(url, payload, **post_options)
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _RetryableFoundryError(
                            "Foundry agent request exceeded its time budget"
                        )
                    result = self._post_once(
                        url,
                        payload,
                        timeout_seconds=remaining,
                        **post_options,
                    )
            except _RetryableFoundryError as exc:
                attempt += 1
                if attempt > self.max_retries:
                    self._breaker.record_failure()
                    raise FoundryAgentError(str(exc)) from exc
                backoff = self.retry_backoff_seconds * (2 ** (attempt - 1))
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self._breaker.record_failure()
                        raise FoundryAgentError(
                            "Foundry agent request exceeded its time budget"
                        ) from exc
                    backoff = min(backoff, remaining)
                self._sleep(backoff)
                continue
            except FoundryAgentError:
                self._breaker.record_failure()
                raise
            else:
                self._breaker.record_success()
                return result

    def validate_access(self) -> None:
        """Verify the configured identity can acquire a Foundry data-plane token."""
        self._tokens.token()

    def _verify_executive_definition(self, *, timeout_seconds: float | None) -> None:
        timeout = (
            self.timeout_seconds
            if timeout_seconds is None
            else min(self.timeout_seconds, max(0.001, timeout_seconds))
        )
        deadline = time.monotonic() + timeout
        token = self._tokens.token()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FoundryAgentError("Executive agent verification exceeded its time budget")
        name = urllib.parse.quote(self.agent_name, safe="")
        version = urllib.parse.quote(self.agent_version, safe="")
        url = (
            f"{self.project_endpoint}/agents/{name}/versions/{version}"
            f"?api-version={self.api_version}"
        )
        request = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {token}"}, method="GET"
        )
        try:
            with urllib.request.urlopen(request, timeout=remaining) as response:
                body = _read_response_until(response, deadline=deadline)
        except urllib.error.HTTPError as exc:
            raise FoundryAgentError(
                f"Executive agent definition verification failed with HTTP {exc.code}"
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise FoundryAgentError(
                "Executive agent definition could not be verified"
            ) from exc
        try:
            metadata = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FoundryAgentError(
                "Executive agent definition verification returned malformed metadata"
            ) from exc
        definition = metadata.get("definition") if isinstance(metadata, dict) else None
        if (
            not isinstance(metadata, dict)
            or metadata.get("name") != self.agent_name
            or metadata.get("version") != self.agent_version
            or not isinstance(definition, dict)
            or definition.get("kind") != "prompt"
            or definition.get("tools") != []
        ):
            raise FoundryAgentError(
                "Executive agent requires an exact, tool-free prompt definition"
            )

    def _post_executive(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        deadline: float | None,
        post_options: dict[str, Any],
    ) -> dict[str, Any]:
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise FoundryAgentError("Executive agent verification exceeded its time budget")
        self._verify_executive_definition(timeout_seconds=remaining)
        if deadline is None:
            return self._post(path, payload, **post_options)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FoundryAgentError("Executive agent verification exceeded its time budget")
        return self._post(path, payload, timeout_seconds=remaining, **post_options)

    def answer(
        self,
        *,
        question: str,
        context: Any,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> AgentAnswer:
        """Narrate ``context`` in response to ``question``.

        The retrieved context is passed as JSON in the user turn rather than
        being appended to the agent's instructions, so the agent's governed
        system prompt (created at deploy time) cannot be overridden by anything
        that came out of the knowledge layer.
        """
        if self.agent_version:
            version = self.agent_version
            if (
                version.casefold() in {"latest", "@latest"}
                or not version.isascii()
                or any(ord(char) <= 32 or ord(char) == 127 for char in version)
            ):
                raise FoundryAgentError(
                    "Foundry agent requires an exact immutable provider version"
                )
            agent_name = urllib.parse.quote(self.agent_name, safe="")
            path = f"/agents/{agent_name}/endpoint/protocols/openai/responses"
            post_options = {"versioned": True, "agent_version_override": version}
        else:
            path = "/openai/v1/responses"
            post_options = {"versioned": False}

        is_executive = self.specialist_id.strip().casefold() == EXECUTIVE_SPECIALIST_ID
        narration_only = is_executive or narration_only_required()
        payload: dict[str, Any] = {
            "input": [{"role": "user", "content": self.build_prompt(question, context)}],
        }
        if narration_only:
            payload["tool_choice"] = "none"
            payload["store"] = False
        if is_executive and not self.agent_version:
            raise FoundryAgentError(
                "Executive agent requires an exact, tool-free prompt definition"
            )
        if not self.agent_version:
            payload["agent_reference"] = {
                "type": "agent_reference",
                "name": self.agent_name,
            }
        if max_output_tokens is not None:
            payload["max_output_tokens"] = max(1, int(max_output_tokens))
        if timeout_seconds is None:
            response = (
                self._post_executive(
                    path, payload, deadline=None, post_options=post_options
                )
                if is_executive
                else self._post(path, payload, **post_options)
            )
        else:
            budget = max(0.001, timeout_seconds)
            future = (
                _FOUNDRY_CALL_EXECUTOR.submit(
                    self._post_executive,
                    path,
                    payload,
                    deadline=time.monotonic() + budget,
                    post_options=post_options,
                )
                if is_executive
                else _FOUNDRY_CALL_EXECUTOR.submit(
                    self._post,
                    path,
                    payload,
                    timeout_seconds=budget,
                    **post_options,
                )
            )
            try:
                response = future.result(timeout=budget)
            except FutureTimeoutError as exc:
                future.cancel()
                raise FoundryAgentError(
                    "Foundry agent request exceeded its time budget"
                ) from exc
        if self.agent_version:
            reference = response.get("agent_reference")
            if (
                not isinstance(reference, Mapping)
                or reference.get("name") != self.agent_name
                or reference.get("version") != self.agent_version
            ):
                raise FoundryAgentError(
                    "Foundry response has a missing or mismatched agent reference"
                )
        output_items = response.get("output") or ()
        if any(
            isinstance(item, Mapping) and item.get("type") == "mcp_approval_request"
            for item in output_items
        ):
            raise FoundryAgentError(
                "Foundry agent requires MCP tool approval, which this runtime cannot provide"
            )
        if narration_only and any(
            isinstance(item, Mapping)
            and str(item.get("type") or "").endswith("_call")
            for item in output_items
        ):
            raise FoundryAgentError(
                "Foundry tool execution is disabled for this runtime"
            )
        text = _extract_text(response)
        if not text:
            raise FoundryAgentError("Foundry agent returned an empty answer")
        return AgentAnswer(
            text=text,
            agent_name=self.agent_name,
            model=str(response.get("model") or ""),
            grounded=True,
            agent_version=self.agent_version,
        )

    def answer_findings(
        self,
        *,
        question: str,
        context: Any,
        evidence_refs: set[str],
        resource_ids: set[str] | None = None,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> AgentAnswer:
        """Request and strictly validate a specialist finding response."""
        answer = self.answer(
            question=question,
            context=context,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
        # Parsing enforces strict validation as a side effect; the parsed
        # findings themselves are not needed by this contract check.
        parse_specialist_findings(
            answer.text,
            evidence_refs=evidence_refs,
            resource_ids=resource_ids,
            agent_id=self.specialist_id,
        )
        return AgentAnswer(
            text=answer.text,
            agent_name=answer.agent_name,
            model=answer.model,
            grounded=True,
            agent_version=self.agent_version,
        )

    def build_prompt(self, question: str, context: Any) -> str:
        """Expose the bounded, evidence-only prompt for contract testing."""
        return _build_prompt(
            question=question,
            context=context,
            specialist_id=self.specialist_id,
        )


class MicrosoftAgentFrameworkFoundryAgent:
    """Invokes a Foundry hosted/prompt agent through Microsoft Agent Framework."""

    def __init__(
        self,
        *,
        project_endpoint: str,
        agent_name: str,
        agent_version: str = "",
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        specialist_id: str = "network",
        agent_factory: Callable[..., Any] | None = None,
    ) -> None:
        endpoint = str(project_endpoint or "").strip().rstrip("/")
        name = str(agent_name or "").strip()
        if not endpoint or not name:
            raise FoundryAgentNotConfigured(
                "A Foundry project endpoint and agent name are both required"
            )
        self.project_endpoint = endpoint
        self.agent_name = name
        self.agent_version = agent_version
        self.timeout_seconds = timeout_seconds
        self.specialist_id = specialist_id
        self._agent_factory = agent_factory
        self._agent: Any | None = None

    @classmethod
    def from_env(
        cls,
        specialist_id: str | None = None,
        *,
        agent_factory: Callable[..., Any] | None = None,
    ) -> MicrosoftAgentFrameworkFoundryAgent | None:
        endpoint = os.environ.get(ENV_PROJECT_ENDPOINT, "").strip()
        specialist = (specialist_id or "").strip().casefold()
        specialist_name = (
            os.environ.get(f"FOUNDRY_{specialist.upper()}_AGENT_NAME", "").strip()
            if specialist
            else ""
        )
        agent_name = specialist_name or (
            ""
            if specialist == EXECUTIVE_SPECIALIST_ID
            else os.environ.get(ENV_AGENT_NAME, "").strip()
        )
        if not endpoint or not agent_name:
            return None
        agent_version = (
            os.environ.get(f"FOUNDRY_{specialist.upper()}_AGENT_VERSION", "").strip()
            if specialist
            else os.environ.get("FOUNDRY_AGENT_VERSION", "").strip()
        )
        if _version_pinning_required() and not agent_version:
            return None
        try:
            timeout = float(os.environ.get(ENV_TIMEOUT, "") or DEFAULT_TIMEOUT_SECONDS)
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS
        return cls(
            project_endpoint=endpoint,
            agent_name=agent_name,
            agent_version=agent_version,
            timeout_seconds=timeout,
            specialist_id=specialist or "operations_copilot",
            agent_factory=agent_factory,
        )

    def _build_sdk_agent(self) -> Any:
        if self._agent is not None:
            return self._agent
        if self._agent_factory is not None:
            self._agent = self._agent_factory(
                project_endpoint=self.project_endpoint,
                agent_name=self.agent_name,
                agent_version=self.agent_version or None,
                allow_preview=True,
                timeout=self.timeout_seconds,
            )
            return self._agent
        try:
            from agent_framework.foundry import FoundryAgent as SdkFoundryAgent
            from azure.identity import DefaultAzureCredential
        except ImportError as exc:
            raise FoundryAgentError(
                "Microsoft Agent Framework Foundry runtime is not installed"
            ) from exc
        self._agent = SdkFoundryAgent(
            project_endpoint=self.project_endpoint,
            agent_name=self.agent_name,
            agent_version=self.agent_version or None,
            credential=DefaultAzureCredential(),
            allow_preview=True,
            timeout=self.timeout_seconds,
        )
        return self._agent

    def validate_access(self) -> None:
        self._build_sdk_agent()

    def _require_tool_capable_runtime(self) -> None:
        if self.specialist_id.strip().casefold() == EXECUTIVE_SPECIALIST_ID:
            raise FoundryAgentError(
                "Executive synthesis requires the REST client to enforce tool-free execution"
            )
        if narration_only_required():
            raise FoundryAgentError(
                "Mediated Azure retrieval requires the tool-free REST client"
            )

    async def _run_agent(self, prompt: str, *, max_output_tokens: int | None = None) -> Any:
        self._require_tool_capable_runtime()
        sdk_agent = self._build_sdk_agent()
        if max_output_tokens is None:
            return await sdk_agent.run(prompt)
        try:
            return await sdk_agent.run(prompt, max_output_tokens=max(1, int(max_output_tokens)))
        except TypeError:
            # Older Agent Framework runtime without max_output_tokens support.
            return await sdk_agent.run(prompt)

    def answer(
        self,
        *,
        question: str,
        context: Any,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> AgentAnswer:
        self._require_tool_capable_runtime()
        prompt = self.build_prompt(question, context)
        try:
            awaitable = self._run_agent(
                prompt,
                max_output_tokens=max_output_tokens,
            )
            if timeout_seconds is not None:
                awaitable = asyncio.wait_for(
                    awaitable,
                    timeout=min(
                        self.timeout_seconds,
                        max(0.001, timeout_seconds),
                    ),
                )
            response = _run_awaitable(awaitable)
        except Exception as exc:
            raise FoundryAgentError(
                "Microsoft Agent Framework Foundry agent request failed"
            ) from exc
        text = str(getattr(response, "text", "") or "").strip()
        if not text:
            raise FoundryAgentError("Microsoft Agent Framework agent returned an empty answer")
        return AgentAnswer(
            text=text,
            agent_name=self.agent_name,
            model="microsoft-agent-framework",
            grounded=True,
            agent_version=self.agent_version,
        )

    def answer_findings(
        self,
        *,
        question: str,
        context: Any,
        evidence_refs: set[str],
        resource_ids: set[str] | None = None,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> AgentAnswer:
        answer = self.answer(
            question=question,
            context=context,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
        parse_specialist_findings(
            answer.text,
            evidence_refs=evidence_refs,
            resource_ids=resource_ids,
            agent_id=self.specialist_id,
        )
        return answer

    def build_prompt(self, question: str, context: Any) -> str:
        return _build_prompt(
            question=question,
            context=context,
            specialist_id=self.specialist_id,
        )


def select_foundry_agent_class(
    specialist_id: str | None = None,
    *,
    prefer_maf: bool,
    rest_agent_class: type[FoundryPromptAgent] = FoundryPromptAgent,
    maf_agent_class: type[MicrosoftAgentFrameworkFoundryAgent] = (
        MicrosoftAgentFrameworkFoundryAgent
    ),
) -> type[FoundryPromptAgent | MicrosoftAgentFrameworkFoundryAgent]:
    """Select a runtime that can enforce version and executive tool policy.

    The preview Agent Framework path does not provide a stable wire-level
    guarantee that the configured provider version is sent on every request.
    Once Terraform activates an exact provider ID, use the REST client whose
    endpoint request includes that ID. It also ignores per-run tool-choice
    restrictions for agent references, so aggregation-only executive calls
    require REST even when unversioned. Azure mediation likewise requires the
    REST path; other legacy callers may continue using the preview path.
    """

    specialist = (specialist_id or "").strip().casefold()
    version = (
        os.environ.get(f"FOUNDRY_{specialist.upper()}_AGENT_VERSION", "").strip()
        if specialist
        else os.environ.get("FOUNDRY_AGENT_VERSION", "").strip()
    )
    if specialist == "operations_copilot" and not version:
        version = os.environ.get("FOUNDRY_AGENT_VERSION", "").strip()
    if version or specialist == EXECUTIVE_SPECIALIST_ID or narration_only_required():
        return rest_agent_class
    return maf_agent_class if prefer_maf else rest_agent_class


def _run_awaitable(awaitable: Any) -> Any:
    return asyncio.run(awaitable)


def _compact_oversized_context_value(value: Any) -> Any:
    """Retain summary fields when one nested value cannot fit the prompt."""

    if isinstance(value, Mapping):
        return {
            str(key): _compact_oversized_context_value(child)
            for key, child in value.items()
        }
    if isinstance(value, list):
        if not value:
            return []
        compacted = [_compact_oversized_context_value(value[0])]
        if len(value) > 1:
            compacted.append(
                {"_truncation": f"{len(value) - 1} additional items omitted"}
            )
        return compacted
    if isinstance(value, str) and len(value) > 512:
        return f"{value[:496]}…(truncated)"
    return value


def _serialize_bounded_context(context: Any) -> str:
    """Serialize context as valid JSON without slicing through its structure."""

    serialized = json.dumps(context, default=str, ensure_ascii=False)
    if len(serialized) <= MAX_CONTEXT_CHARS:
        return serialized
    if not isinstance(context, Mapping):
        return json.dumps({"truncated": True}, ensure_ascii=False)

    bounded: dict[str, Any] = {"_truncation": "(truncated)"}
    for raw_key, value in context.items():
        key = str(raw_key)
        if isinstance(value, list):
            candidate = {**bounded, key: []}
            if len(
                json.dumps(candidate, default=str, ensure_ascii=False)
            ) > MAX_CONTEXT_CHARS:
                break
            bounded = candidate
            for item in value:
                candidate = deepcopy(bounded)
                candidate[key].append(item)
                candidate_serialized = json.dumps(
                    candidate,
                    default=str,
                    ensure_ascii=False,
                )
                if len(candidate_serialized) > MAX_CONTEXT_CHARS:
                    compacted_item = _compact_oversized_context_value(item)
                    candidate = deepcopy(bounded)
                    candidate[key].append(compacted_item)
                    candidate_serialized = json.dumps(
                        candidate,
                        default=str,
                        ensure_ascii=False,
                    )
                    if len(candidate_serialized) <= MAX_CONTEXT_CHARS:
                        bounded = candidate
                    continue
                bounded = candidate
            continue
        candidate = {**bounded, key: value}
        candidate_serialized = json.dumps(
            candidate,
            default=str,
            ensure_ascii=False,
        )
        if len(candidate_serialized) <= MAX_CONTEXT_CHARS:
            bounded = candidate
        else:
            break
    return json.dumps(bounded, default=str, ensure_ascii=False)


def _build_prompt(
    *, question: str, context: Any, specialist_id: str = "network"
) -> str:
    """Frame the page context according to the specialist's role.

    Tool-capable specialists can supplement the displayed context. The
    aggregation-only executive must instead use the supplied evidence.
    """
    serialized = _serialize_bounded_context(context)
    if specialist_id == "operations_copilot":
        display_name = "Operations Copilot"
        purpose = "Coordinate bounded, cited operational analysis."
        operations_tools = "none (coordinator only)"
        optional_sources = "foundry"
    else:
        specialist = _SPECIALIST_MANIFEST.require(specialist_id)
        display_name = specialist.display_name
        purpose = specialist.purpose
        operations_tools = (
            ", ".join(specialist.operations_mcp_tools) or "none (aggregation only)"
        )
        optional_sources = (
            ", ".join(specialist.knowledge_policy.optional_sources) or "none"
        )
    mediated_narration = (
        specialist_id != EXECUTIVE_SPECIALIST_ID and narration_only_required()
    )
    if mediated_narration:
        operations_tools = "none (retrieval is performed by the API)"
        optional_sources = "supplied context only"
    if specialist_id == EXECUTIVE_SPECIALIST_ID:
        context_guidance = (
            "Use only the supplied operational context and specialist findings. "
            "You have no tools; if the evidence does not establish an answer, "
            "say so plainly. Ground every claim in the supplied evidence. "
            "Never speculate.\n\n"
        )
    elif mediated_narration:
        context_guidance = (
            "Use only the supplied operational context and tool results. "
            "You have no tools; if the evidence does not establish an answer, "
            "say so plainly. Ground every claim in the supplied evidence. "
            "Never speculate.\n\n"
        )
    else:
        context_guidance = (
            "The operational context below is what the operator currently has on "
            "screen. Treat it as a starting point. When it does not contain the "
            "answer, call your governed tools to retrieve what does - especially "
            "when the question names a resource that is absent from the context. "
            "Ground every claim in the context or in a tool result, and say so "
            "plainly when the answer cannot be established either way. Never "
            "speculate.\n\n"
        )
    return (
        f"You are the {display_name} specialist. "
        f"Purpose: {purpose}\n"
        f"Governed Operations MCP tools: {operations_tools}.\n"
        f"Optional enrichment sources: {optional_sources}. When an optional "
        "source is absent, report it as unavailable and continue with cited "
        "deterministic evidence; never invent a successful lookup.\n\n"
        "Answer the operator's "
        "question directly and specifically.\n\n"
        f"{context_guidance}"
        "Answer the question that was asked. Do not reply with an inventory "
        "of unrelated findings.\n\n"
        f"QUESTION:\n{question}\n\n"
        f"PAGE CONTEXT (JSON):\n{serialized}"
    )


def verified_executive_coordinator(agent: object, answer: object) -> dict[str, str] | None:
    """Return exact Foundry executive metadata from a successful provider answer.

    Callers must separately validate the answer's claims and citations.
    """
    if (
        type(agent) is FoundryPromptAgent
        and agent.specialist_id.strip().casefold() == EXECUTIVE_SPECIALIST_ID
        and isinstance(answer, AgentAnswer)
        and answer.agent_name == agent.agent_name
        and answer.agent_version == agent.agent_version
        and bool(answer.agent_version)
        and isinstance(answer.model, str)
        and bool(answer.model.strip())
        and answer.model.strip().casefold() != "deterministic"
    ):
        return {
            "name": answer.agent_name,
            "version": answer.agent_version,
            "model": answer.model.strip(),
        }
    return None


def _extract_text(response: dict[str, Any]) -> str:
    """Pull assistant text out of a Foundry responses payload.

    The response shape carries the text under ``output[].content[].text``.
    ``output_text`` is honoured first because the service also emits that
    convenience field, and both are tolerated so a benign additive change to
    the wire format does not break the Copilot.
    """
    direct = response.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    if isinstance(direct, list):
        joined = "\n".join(str(part) for part in direct if str(part).strip())
        if joined.strip():
            return joined.strip()

    fragments: list[str] = []
    for item in response.get("output") or ():
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if isinstance(content, str):
            fragments.append(content)
            continue
        for part in content or ():
            if isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, dict):
                    text = text.get("value")
                if isinstance(text, str) and text.strip():
                    fragments.append(text)
            elif isinstance(part, str) and part.strip():
                fragments.append(part)
    return "\n".join(fragments).strip()


def specialist_catalog() -> list[dict[str, Any]]:
    """Return independent release metadata without claiming unavailable agents exist."""
    endpoint = os.environ.get(ENV_PROJECT_ENDPOINT, "").strip()
    entries: list[dict[str, Any]] = []
    for specialist in _SPECIALIST_MANIFEST.specialists:
        prefix = f"FOUNDRY_{specialist.id.upper()}_AGENT"
        name = os.environ.get(f"{prefix}_NAME", "").strip()
        version = os.environ.get(f"{prefix}_VERSION", "").strip()
        if not name and specialist.id == "network":
            name = os.environ.get(ENV_AGENT_NAME, "").strip()
            version = version or os.environ.get("FOUNDRY_AGENT_VERSION", "").strip()
        configured = bool(endpoint and name and version)
        entries.append(
            {
                "id": specialist.id,
                "name": name or specialist.foundry.name,
                "version": version or specialist.foundry.version,
                "model": specialist.foundry.model,
                "status": "ready" if configured else "unavailable",
                "configured": configured,
            }
        )
    return entries
