"""Validate sanitized deployed evidence for the inventory product cutover.

Phase 03.7 plan 11. The validator is offline and stdlib-only: it consumes one
sanitized JSON evidence document and emits a machine-readable
``CutoverValidationReport``. It validates the NEW inventory product only. The
legacy reader, compat mode and the staged shadow/canary rollout were retired by
the cutover, so there is no shadow-vs-legacy comparison, no legacy baseline and
no alias observation-window or alias-disposition gate (``validate_alias_*`` are
intentionally omitted). Any evidence key mentioning ``legacy`` is rejected so
that no unmeasured legacy performance claim can slip through.

Usage::

    python scripts/validate_inventory_product_cutover.py evidence.json [--output report.json]

Exit status is 0 only when every gate passes, 1 when any gate fails, 2 when the
evidence file cannot be read as a JSON object.

Evidence schema (``inventory-cutover-evidence/v1``). Every measurement set
(``publication.arms.*``, ``fabric_scale``, ``rollback``, ``scope_isolation``)
carries the same four identity fields, called ``<identity>`` below::

    {
      "schema_version": "inventory-cutover-evidence/v1",
      "environment": {
        "kind": "deployed",                      # local/fixture is rejected
        "image_digest": "sha256:<64 hex>",
        "implementation_commit": "<40-64 hex git sha>"
      },
      "publication": {
        "tables": ["inventory_os_observations_product_v1", "... exactly five"],
        "arms": {
          "shadow_stage":      {<identity>, "warmup_ms": [>=5], "measurement_ms": [>=20]},
          "inventory_product": {<identity>, "warmup_ms": [>=5], "measurement_ms": [>=20]}
        }
      },
      "fabric_scale": {
        <identity>,
        "corpus_kind": "deterministic_fabric_corpus",   # or "authorized_estate"
        "unfiltered_total": {"expected": 25001, "observed": 25001},
        "filtered_total":   {"expected": 120,   "observed": 120},
        "offset_page": {"offset": 10000, "row_count": 1},
        "full_scan": {
          "pinned_generation": "<same as source_generation>",
          "expected_total": 25001, "scan_count": 25001, "unique_count": 25001,
          "duplicate_count": 0, "omission_count": 0,
          "ordered_id_digest": "sha256:<64 hex>",
          "expected_ordered_id_digest": "sha256:<64 hex>"
        }
      },
      "rollback": {
        <identity>,
        "moved": ["inventory_product_pointer"],  # only selector/pointer entries
        "preserved": {
          "<category>": {"before": 3, "after": 3, "deleted": 0}
        }   # categories: source_observations, product_history,
            # ontology_generations, ontology_audits,
            # exposure_gold_generations, page_snapshots
      },
      "scope_isolation": {
        <identity>,
        "out_of_scope": {"status": 404, "error_code": "RESOURCE_NOT_FOUND", "body_digest": "sha256:<64 hex>"},
        "absent":       {"status": 404, "error_code": "RESOURCE_NOT_FOUND", "body_digest": "sha256:<64 hex>"}
      }
    }

``<identity>`` is ``source_generation`` (safe generation id), plus
``deployment_id``, ``fabric_capacity_id`` and ``config_hash`` as sanitized
``sha256:<64 hex>`` fingerprints (raw subscription/workspace/capacity ids are
rejected by format). Evidence carries counts and digests, never rows, and must
not contain secret-like keys (token, secret, password, authorization, ...).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "inventory-cutover-evidence/v1"

# Physical names of intelligence.inventory.fabric_publication.inventory_product_table_contracts().
EXPECTED_PRODUCT_TABLES = frozenset(
    {
        "inventory_os_observations_product_v1",
        "inventory_resource_observations_product_v1",
        "inventory_software_observations_product_v1",
        "inventory_software_source_status_product_v1",
        "inventory_source_status_product_v1",
    }
)

MIN_WARMUPS = 5
MIN_MEASUREMENTS = 20
P95_RATIO_LIMIT = 1.10
MIN_CORPUS_ROWS = 25_001
OFFSET_PAGE_FLOOR = 10_000
ALLOWED_ROLLBACK_MOVES = frozenset(
    {"inventory_product_pointer", "inventory_reader_selector"}
)
PRESERVED_CATEGORIES = (
    "source_observations",
    "product_history",
    "ontology_generations",
    "ontology_audits",
    "exposure_gold_generations",
    "page_snapshots",
)
IDENTITY_FIELDS = (
    "source_generation",
    "deployment_id",
    "fabric_capacity_id",
    "config_hash",
)

_SHA256_RE = re.compile(r"sha256:[0-9a-f]{64}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40,64}")
_GENERATION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_SECRET_KEY_RE = re.compile(
    r"token|secret|passw(or)?d|authorization|credential|api[_-]?key|private[_-]?key"
    r"|connection[_-]?string|bearer|sas[_-]?url",
    re.IGNORECASE,
)
_SECRET_VALUE_RE = re.compile(
    r"^\s*bearer\s+\S+|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.|AccountKey=|SharedAccessSignature"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class GateResult:
    """Outcome of one validation gate; reasons are closed, value-free messages."""

    name: str
    passed: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CutoverValidationReport:
    """JSON-serializable overall verdict plus per-gate results."""

    passed: bool
    gates: tuple[GateResult, ...] = field(default_factory=tuple)
    schema_version: str = SCHEMA_VERSION

    @classmethod
    def from_gates(cls, gates: Sequence[GateResult]) -> CutoverValidationReport:
        return cls(passed=all(gate.passed for gate in gates), gates=tuple(gates))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)


def _gate(name: str, reasons: list[str]) -> GateResult:
    return GateResult(name=name, passed=not reasons, reasons=tuple(reasons))


def _get(evidence: object, *path: str) -> object:
    current: object = evidence
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return None
        current = current[key]
    return current


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _measurement_sets(evidence: Mapping[str, Any]) -> dict[str, object]:
    return {
        "publication.arms.shadow_stage": _get(
            evidence, "publication", "arms", "shadow_stage"
        ),
        "publication.arms.inventory_product": _get(
            evidence, "publication", "arms", "inventory_product"
        ),
        "fabric_scale": _get(evidence, "fabric_scale"),
        "rollback": _get(evidence, "rollback"),
        "scope_isolation": _get(evidence, "scope_isolation"),
    }


def _walk_keys(value: object, prefix: str = "") -> list[tuple[str, object]]:
    found: list[tuple[str, object]] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            found.append((path, child))
            found.extend(_walk_keys(child, path))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            found.extend(_walk_keys(child, f"{prefix}[{index}]"))
    return found


def validate_sanitization(evidence: Mapping[str, Any]) -> GateResult:
    """Reject secret-like keys/values and any legacy performance claim."""
    reasons: list[str] = []
    if _get(evidence, "schema_version") != SCHEMA_VERSION:
        reasons.append(f"schema_version must be {SCHEMA_VERSION}")
    for path, child in _walk_keys(evidence):
        leaf = path.rsplit(".", 1)[-1]
        if _SECRET_KEY_RE.search(leaf):
            reasons.append(f"secret-like key rejected: {path}")
        elif "legacy" in leaf.lower():
            reasons.append(
                f"legacy comparison/claim rejected (no measured baseline): {path}"
            )
        if isinstance(child, str) and _SECRET_VALUE_RE.search(child):
            reasons.append(f"secret-like value rejected at: {path}")
    return _gate("sanitization", reasons)


def validate_baseline_identity(evidence: Mapping[str, Any]) -> GateResult:
    """Qualify same-source, same-environment deployed evidence and provenance."""
    reasons: list[str] = []
    env = _get(evidence, "environment")
    if not isinstance(env, Mapping):
        reasons.append("environment section missing")
        env = {}
    if env.get("kind") != "deployed":
        reasons.append(
            "environment.kind must be 'deployed'; local/fixture evidence is rejected"
        )
    digest = env.get("image_digest")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        reasons.append(
            "environment.image_digest missing or not an immutable sha256 digest"
        )
    commit = env.get("implementation_commit")
    if not isinstance(commit, str) or not _COMMIT_RE.fullmatch(commit):
        reasons.append(
            "environment.implementation_commit missing or not a full git sha"
        )

    sets = _measurement_sets(evidence)
    seen: dict[str, set[str]] = {name: set() for name in IDENTITY_FIELDS}
    for set_name, measurement in sets.items():
        if not isinstance(measurement, Mapping):
            reasons.append(f"{set_name}: measurement set missing")
            continue
        for name in IDENTITY_FIELDS:
            value = measurement.get(name)
            pattern = _GENERATION_RE if name == "source_generation" else _SHA256_RE
            if not isinstance(value, str) or not pattern.fullmatch(value):
                reasons.append(f"{set_name}: {name} missing or not sanitized")
            else:
                seen[name].add(value)
    for name, values in seen.items():
        if len(values) > 1:
            reasons.append(
                f"{name} differs across measurement sets (cross-environment comparison)"
            )
    return _gate("baseline_identity", reasons)


def _p95(samples: Sequence[float]) -> float:
    ordered = sorted(samples)
    return round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3)


def _arm_samples(arm: object, label: str, reasons: list[str]) -> list[float] | None:
    if not isinstance(arm, Mapping):
        reasons.append(f"{label}: arm missing")
        return None
    warmups, samples = arm.get("warmup_ms"), arm.get("measurement_ms")
    valid = True
    for series, key, minimum in (
        (warmups, "warmup_ms", MIN_WARMUPS),
        (samples, "measurement_ms", MIN_MEASUREMENTS),
    ):
        if not isinstance(series, list) or len(series) < minimum:
            reasons.append(f"{label}: {key} needs at least {minimum} samples")
            valid = False
        elif any(
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            or v < 0
            for v in series
        ):
            reasons.append(f"{label}: {key} must be finite non-negative numbers")
            valid = False
    return [float(v) for v in samples] if valid and isinstance(samples, list) else None


def validate_publication_gates(evidence: Mapping[str, Any]) -> GateResult:
    """Exactly five tables; product p95 <= 110% of shadow-stage p95."""
    reasons: list[str] = []
    tables = _get(evidence, "publication", "tables")
    if not isinstance(tables, list) or len(tables) != len(EXPECTED_PRODUCT_TABLES):
        reasons.append(
            "publication.tables must declare exactly five inventory product tables"
        )
    elif set(tables) != EXPECTED_PRODUCT_TABLES or len(set(tables)) != len(tables):
        reasons.append(
            "publication.tables do not match the five inventory product tables"
        )
    shadow = _arm_samples(
        _get(evidence, "publication", "arms", "shadow_stage"), "shadow_stage", reasons
    )
    product = _arm_samples(
        _get(evidence, "publication", "arms", "inventory_product"),
        "inventory_product",
        reasons,
    )
    if shadow is not None and product is not None:
        shadow_p95, product_p95 = _p95(shadow), _p95(product)
        if product_p95 > shadow_p95 * P95_RATIO_LIMIT + 1e-9:
            reasons.append("inventory_product p95 exceeds 110% of shadow_stage p95")
    return _gate("publication", reasons)


def _total_matches(section: object, label: str, reasons: list[str]) -> None:
    expected, observed = _get(section, "expected"), _get(section, "observed")
    if not (_is_int(expected) and _is_int(observed)) or expected < 0:
        reasons.append(f"{label}: expected/observed must be integers")
    elif expected != observed:
        reasons.append(f"{label}: observed total does not match expected")


def validate_fabric_scale(evidence: Mapping[str, Any]) -> GateResult:
    """Exact totals, deep-offset page, and generation-pinned complete scan."""
    reasons: list[str] = []
    scale = _get(evidence, "fabric_scale")
    if not isinstance(scale, Mapping):
        return _gate("fabric_scale", ["fabric_scale section missing"])
    _total_matches(scale.get("unfiltered_total"), "unfiltered_total", reasons)
    _total_matches(scale.get("filtered_total"), "filtered_total", reasons)
    page = scale.get("offset_page")
    offset, rows = _get(page, "offset"), _get(page, "row_count")
    if (
        not (_is_int(offset) and _is_int(rows))
        or offset < OFFSET_PAGE_FLOOR
        or rows <= 0
    ):
        reasons.append(f"offset_page must be nonempty at offset >= {OFFSET_PAGE_FLOOR}")
    scan = scale.get("full_scan")
    if not isinstance(scan, Mapping):
        reasons.append("full_scan section missing")
        return _gate("fabric_scale", reasons)
    total = scan.get("expected_total")
    kind = scale.get("corpus_kind")
    if kind == "deterministic_fabric_corpus":
        if not _is_int(total) or total < MIN_CORPUS_ROWS:
            reasons.append(
                f"deterministic corpus must contain at least {MIN_CORPUS_ROWS} rows"
            )
    elif kind == "authorized_estate":
        if not _is_int(total) or total <= OFFSET_PAGE_FLOOR:
            reasons.append(f"authorized estate total must exceed {OFFSET_PAGE_FLOOR}")
    else:
        reasons.append(
            "corpus_kind must be deterministic_fabric_corpus or authorized_estate"
        )
    if scan.get("pinned_generation") != scale.get("source_generation"):
        reasons.append("full_scan is not pinned to the evidence source_generation")
    unfiltered = _get(scale, "unfiltered_total", "expected")
    if _is_int(total) and _is_int(unfiltered) and total != unfiltered:
        reasons.append("full_scan expected_total differs from unfiltered_total")
    counts = [
        scan.get(k)
        for k in ("scan_count", "unique_count", "duplicate_count", "omission_count")
    ]
    if not all(_is_int(c) and c >= 0 for c in counts) or not _is_int(total):
        reasons.append("full_scan counts must be non-negative integers")
    else:
        scanned, unique, duplicates, omissions = counts
        if duplicates != 0 or unique != scanned:
            reasons.append("full_scan contains duplicates")
        if omissions != 0 or unique != total:
            reasons.append("full_scan omits rows")
    digest, expected_digest = (
        scan.get("ordered_id_digest"),
        scan.get("expected_ordered_id_digest"),
    )
    if not (
        isinstance(digest, str)
        and isinstance(expected_digest, str)
        and _SHA256_RE.fullmatch(digest)
        and _SHA256_RE.fullmatch(expected_digest)
    ):
        reasons.append("full_scan digests must be sha256 fingerprints")
    elif digest != expected_digest:
        reasons.append("full_scan ordered id digest does not match expected")
    return _gate("fabric_scale", reasons)


def validate_rollback(evidence: Mapping[str, Any]) -> GateResult:
    """Only the selector/pointer moves; every retained authority is preserved."""
    reasons: list[str] = []
    rollback = _get(evidence, "rollback")
    if not isinstance(rollback, Mapping):
        return _gate("rollback", ["rollback section missing"])
    moved = rollback.get("moved")
    if not isinstance(moved, list) or not moved:
        reasons.append("rollback.moved must list the moved selector/pointer")
    elif not set(moved) <= ALLOWED_ROLLBACK_MOVES:
        reasons.append(
            "rollback moved something other than the inventory selector/pointer"
        )
    preserved = rollback.get("preserved")
    if not isinstance(preserved, Mapping):
        reasons.append("rollback.preserved missing")
        return _gate("rollback", reasons)
    for category in PRESERVED_CATEGORIES:
        entry = preserved.get(category)
        before, after, deleted = (
            _get(entry, k) for k in ("before", "after", "deleted")
        )
        if not all(_is_int(v) and v >= 0 for v in (before, after, deleted)):
            reasons.append(f"{category}: before/after/deleted counts missing")
        elif deleted != 0 or before != after:
            reasons.append(f"{category}: not preserved by rollback")
    return _gate("rollback", reasons)


def validate_scope_isolation(evidence: Mapping[str, Any]) -> GateResult:
    """Out-of-scope and absent lookups must be indistinguishable."""
    reasons: list[str] = []
    section = _get(evidence, "scope_isolation")
    if not isinstance(section, Mapping):
        return _gate("scope_isolation", ["scope_isolation section missing"])
    out_of_scope, absent = section.get("out_of_scope"), section.get("absent")
    if not isinstance(out_of_scope, Mapping) or not isinstance(absent, Mapping):
        reasons.append("out_of_scope and absent lookup evidence are both required")
    else:
        digests = (out_of_scope.get("body_digest"), absent.get("body_digest"))
        if not all(isinstance(d, str) and _SHA256_RE.fullmatch(d) for d in digests):
            reasons.append("body_digest must be a sha256 fingerprint for both lookups")
        if any(
            out_of_scope.get(k) != absent.get(k)
            for k in ("status", "error_code", "body_digest")
        ):
            reasons.append("out-of-scope and absent lookups are distinguishable")
    return _gate("scope_isolation", reasons)


def validate_cutover_evidence(evidence: object) -> CutoverValidationReport:
    """Run every gate and return the overall report."""
    if not isinstance(evidence, Mapping):
        return CutoverValidationReport.from_gates(
            [GateResult("sanitization", False, ("evidence must be a JSON object",))]
        )
    return CutoverValidationReport.from_gates(
        [
            validate_sanitization(evidence),
            validate_baseline_identity(evidence),
            validate_publication_gates(evidence),
            validate_fabric_scale(evidence),
            validate_rollback(evidence),
            validate_scope_isolation(evidence),
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("evidence", type=Path, help="sanitized evidence JSON file")
    parser.add_argument(
        "--output", type=Path, help="write the report JSON to this path"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read evidence: {type(exc).__name__}", file=sys.stderr)
        return 2
    report = validate_cutover_evidence(evidence)
    rendered = report.to_json()
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
