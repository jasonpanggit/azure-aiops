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

    ... [--accept-unmeasured fabric_scale,scope_isolation]

Gate status is tri-state: ``passed``, ``failed`` or ``unmeasured``. A gate whose
whole evidence section is absent is ``failed`` unless its name is listed in
``--accept-unmeasured`` (allowed: ``fabric_scale``, ``scope_isolation``), in
which case it is reported ``unmeasured`` and never ``passed``. A present but
invalid section always fails, with or without the flag. The report exposes
``passed`` (true only with no failed AND no unmeasured gate), ``complete`` (true
only when nothing is unmeasured), ``failed_gates`` and ``unmeasured_gates``, so
an accepted-unmeasured result is distinguishable from a full pass.

Exit status is 0 when no gate failed (a prominent UNMEASURED line is printed to
stderr when any gate is unmeasured; check ``passed``/``complete`` in the report
for a full pass), 1 when any gate failed, 2 when the evidence file cannot be
read as a JSON object.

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
          "inventory_product": {<identity>, "warmup_ms": [>=5], "measurement_ms": [>=20]},
          "shadow_stage":      {<identity>, "warmup_ms": [>=5], "measurement_ms": [>=20]}
        }       # shadow_stage is OPTIONAL (the staged shadow reader was retired):
                # present -> product p95 must be <= 110% of it; absent -> the
                # product p95 is only recorded ("record_only", no ratio claim)
      },
      "fabric_scale": {
        <identity>,
        "corpus_kind": "deterministic_fabric_corpus",   # or "authorized_estate"
        "scale_target_met": false,   # optional; ONLY with authorized_estate and an
                                     # expected_total below 25001 (see below)
        "drill_scope": "isolated_prefix",   # optional drill-scoped variant (see below);
        "drill_root_kind": "onelake",       # requires corpus_kind
        "drill_passed": true,               # deterministic_fabric_corpus and is
        "drill_report_digest": "sha256:<64 hex>",   # digest of the scale-drill/v1 report
                                                    # incompatible with scale_target_met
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

      # OPTIONAL drill-scoped variant of "rollback" (see below):
      "rollback": {
        <identity>,                              # well-formed, NOT cross-checked
        "drill_scope": "isolated_prefix",        # the only allowed value
        "drill_root_kind": "onelake",            # a local-root drill is rejected
        "drill_passed": true,
        "drill_report_digest": "sha256:<64 hex>",  # digest of the rollback-drill/v1 report
        "moved": ["inventory_product_pointer"],
        "preserved": {
          "<six categories as above>": {"before": 3, "after": 3, "deleted": 0},
          "audit_records": {"before": 4, "after": 5, "deleted": 0}   # after >= before
        }
      },
      "scope_isolation": {
        <identity>,
        "out_of_scope": {"status": 404, "error_code": "RESOURCE_NOT_FOUND", "body_digest": "sha256:<64 hex>"},
        "absent":       {"status": 404, "error_code": "RESOURCE_NOT_FOUND", "body_digest": "sha256:<64 hex>"}
      }
    }

``fabric_scale`` normally requires the 25,001-row corpus and a nonempty page at
offset 10,000. An ``authorized_estate`` smaller than 25,001 rows is accepted
only when the section carries ``"scale_target_met": false``: the totals, full
scan, duplicate and omission checks still run in full, the offset page may be
empty, and the gate is ``unmeasured`` (never ``passed``) because the
25,001-row/offset-10,000 requirement was not measured.

``fabric_scale`` may be evidenced by a scale drill (``scale-drill/v1``) that runs
the deterministic 25,001-row corpus through the real publisher/read path in an
ISOLATED OneLake prefix inside the deployed lakehouse (its own generation).
Such a section must say so with ``drill_scope: "isolated_prefix"`` and then
additionally requires ``drill_report_digest``, ``drill_root_kind == "onelake"``,
``drill_passed: true`` and ``corpus_kind == "deterministic_fabric_corpus"``.
Every full-scale requirement is UNCHANGED: ``expected_total`` >= 25,001, exact
unfiltered/filtered totals, a nonempty page at offset >= 10,000, a full scan
pinned to the section's generation with no duplicates or omissions and digest
equality. A drill-scoped section is never ``unmeasured`` and may not carry
``scale_target_met``. Like a rollback drill, its four identity fields are only
checked for sanitized form and are NOT required to equal the other sections'.

``rollback`` may be evidenced by a real rollback drill run with the production
rollback code in an ISOLATED OneLake prefix inside the deployed lakehouse (its
own generations; the live product pointer is not touched). Such a section must
say so with ``drill_scope: "isolated_prefix"`` and then additionally requires
``drill_report_digest``, ``drill_root_kind == "onelake"``, ``drill_passed: true``
and an explicit ``preserved.audit_records`` entry whose ``deleted`` is 0 and
whose ``after`` is >= ``before`` (rollback may add audit records, never remove
them). The six retained categories must still satisfy before == after,
deleted == 0. Because a drill has its own generations, its four identity fields
are only checked for sanitized form and are NOT required to equal the identity
of the other sections. Without ``drill_scope`` the section is held to the live
rules: identity must match and every count must be equal. A drill-evidenced
gate is never live-pointer proof: the report lists it in ``drill_scope_gates``
(``rollback`` and/or ``fabric_scale``) and the CLI prints a prominent ``DRILL-SCOPED`` line to stderr.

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
DRILL_SCOPE = "isolated_prefix"
DRILL_ROOT_KIND = "onelake"
DRILL_EXEMPT_SETS = frozenset({"rollback", "fabric_scale"})
AUDIT_CATEGORY = "audit_records"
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


PASSED = "passed"
FAILED = "failed"
UNMEASURED = "unmeasured"
ACCEPTABLE_UNMEASURED_GATES = frozenset({"fabric_scale", "scope_isolation"})


@dataclass(frozen=True, slots=True)
class GateResult:
    """Outcome of one validation gate; reasons are closed, value-free messages."""

    name: str
    status: str
    reasons: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.status == PASSED


@dataclass(frozen=True, slots=True)
class CutoverValidationReport:
    """JSON-serializable overall verdict plus per-gate results.

    ``passed`` is true only when no gate failed and none is unmeasured;
    ``complete`` is true only when nothing is unmeasured. ``drill_scope_gates``
    lists passed gates evidenced by an isolated drill rather than the live
    deployment (never live-pointer proof).
    """

    passed: bool
    complete: bool
    failed_gates: tuple[str, ...] = ()
    unmeasured_gates: tuple[str, ...] = ()
    gates: tuple[GateResult, ...] = field(default_factory=tuple)
    drill_scope_gates: tuple[str, ...] = ()
    schema_version: str = SCHEMA_VERSION

    @classmethod
    def from_gates(cls, gates: Sequence[GateResult]) -> CutoverValidationReport:
        failed = tuple(g.name for g in gates if g.status == FAILED)
        unmeasured = tuple(g.name for g in gates if g.status == UNMEASURED)
        return cls(
            passed=not failed and not unmeasured,
            complete=not unmeasured,
            failed_gates=failed,
            unmeasured_gates=unmeasured,
            gates=tuple(gates),
            drill_scope_gates=tuple(
                g.name
                for g in gates
                if g.status == PASSED and g.details.get("drill_scope") == DRILL_SCOPE
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)


def _gate(
    name: str, reasons: list[str], details: dict[str, Any] | None = None
) -> GateResult:
    return GateResult(
        name=name,
        status=FAILED if reasons else PASSED,
        reasons=tuple(reasons),
        details=details or {},
    )


def _absent_gate(
    name: str, accept_unmeasured: frozenset[str], reason: str
) -> GateResult:
    """A wholly absent evidence section: failed, or unmeasured only if accepted."""
    if name in accept_unmeasured:
        return GateResult(
            name,
            UNMEASURED,
            (f"{reason}; accepted as unmeasured, not a pass",),
            {"accepted_unmeasured": True},
        )
    return GateResult(name, FAILED, (reason,))


def _has(evidence: object, *path: str) -> bool:
    current: object = evidence
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return False
        current = current[key]
    return True


def _get(evidence: object, *path: str) -> object:
    current: object = evidence
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return None
        current = current[key]
    return current


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _measurement_sets(
    evidence: Mapping[str, Any], accept_unmeasured: frozenset[str] = frozenset()
) -> dict[str, object]:
    sets: dict[str, object] = {
        "publication.arms.inventory_product": _get(
            evidence, "publication", "arms", "inventory_product"
        ),
        "fabric_scale": _get(evidence, "fabric_scale"),
        "rollback": _get(evidence, "rollback"),
        "scope_isolation": _get(evidence, "scope_isolation"),
    }
    if _has(evidence, "publication", "arms", "shadow_stage"):
        sets["publication.arms.shadow_stage"] = _get(
            evidence, "publication", "arms", "shadow_stage"
        )
    for name in ACCEPTABLE_UNMEASURED_GATES & accept_unmeasured:
        if not _has(evidence, name):
            del sets[name]
    return sets


def _is_drill_scoped(measurement: object) -> bool:
    return (
        isinstance(measurement, Mapping)
        and measurement.get("drill_scope") == DRILL_SCOPE
    )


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


def validate_baseline_identity(
    evidence: Mapping[str, Any], accept_unmeasured: frozenset[str] = frozenset()
) -> GateResult:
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

    sets = _measurement_sets(evidence, accept_unmeasured)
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
            elif not (set_name in DRILL_EXEMPT_SETS and _is_drill_scoped(measurement)):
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
    """Exactly five tables; product measured, compared to shadow-stage if present."""
    reasons: list[str] = []
    details: dict[str, Any] = {}
    tables = _get(evidence, "publication", "tables")
    if not isinstance(tables, list) or len(tables) != len(EXPECTED_PRODUCT_TABLES):
        reasons.append(
            "publication.tables must declare exactly five inventory product tables"
        )
    elif set(tables) != EXPECTED_PRODUCT_TABLES or len(set(tables)) != len(tables):
        reasons.append(
            "publication.tables do not match the five inventory product tables"
        )
    has_shadow = _has(evidence, "publication", "arms", "shadow_stage")
    shadow = (
        _arm_samples(
            _get(evidence, "publication", "arms", "shadow_stage"),
            "shadow_stage",
            reasons,
        )
        if has_shadow
        else None
    )
    product = _arm_samples(
        _get(evidence, "publication", "arms", "inventory_product"),
        "inventory_product",
        reasons,
    )
    if product is not None:
        details["inventory_product_p95_ms"] = _p95(product)
        if not has_shadow:
            details["p95_comparison"] = "record_only"
    if shadow is not None and product is not None:
        shadow_p95, product_p95 = _p95(shadow), _p95(product)
        details["shadow_stage_p95_ms"] = shadow_p95
        details["p95_comparison"] = "compared"
        if product_p95 > shadow_p95 * P95_RATIO_LIMIT + 1e-9:
            reasons.append("inventory_product p95 exceeds 110% of shadow_stage p95")
    return _gate("publication", reasons, details)


def _total_matches(section: object, label: str, reasons: list[str]) -> None:
    expected, observed = _get(section, "expected"), _get(section, "observed")
    if not (_is_int(expected) and _is_int(observed)) or expected < 0:
        reasons.append(f"{label}: expected/observed must be integers")
    elif expected != observed:
        reasons.append(f"{label}: observed total does not match expected")


def validate_fabric_scale(
    evidence: Mapping[str, Any], accept_unmeasured: frozenset[str] = frozenset()
) -> GateResult:
    """Exact totals, deep-offset page, and generation-pinned complete scan."""
    reasons: list[str] = []
    if not _has(evidence, "fabric_scale"):
        return _absent_gate(
            "fabric_scale", accept_unmeasured, "fabric_scale section missing"
        )
    scale = _get(evidence, "fabric_scale")
    if not isinstance(scale, Mapping):
        return _gate("fabric_scale", ["fabric_scale section must be an object"])
    details: dict[str, Any] = {}
    drill = "drill_scope" in scale
    if drill:
        if scale["drill_scope"] != DRILL_SCOPE:
            reasons.append(
                f"fabric_scale.drill_scope must be '{DRILL_SCOPE}' when present"
            )
            drill = False
        else:
            details["drill_scope"] = DRILL_SCOPE
            digest = scale.get("drill_report_digest")
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                reasons.append(
                    "fabric_scale.drill_report_digest missing or not a sha256 fingerprint"
                )
            if scale.get("drill_root_kind") != DRILL_ROOT_KIND:
                reasons.append(
                    f"fabric_scale.drill_root_kind must be '{DRILL_ROOT_KIND}'; "
                    "a local-root drill is not deployed evidence"
                )
            if scale.get("drill_passed") is not True:
                reasons.append("fabric_scale.drill_passed must be true")
            if scale.get("corpus_kind") != "deterministic_fabric_corpus":
                reasons.append(
                    "fabric_scale.drill_scope requires corpus_kind "
                    "deterministic_fabric_corpus"
                )
            if "scale_target_met" in scale:
                reasons.append(
                    "scale_target_met is not allowed with drill_scope; "
                    "a drill measures the full scale"
                )
    target_flag = scale.get("scale_target_met")
    if target_flag is not None and target_flag is not False:
        reasons.append("scale_target_met may only be the explicit label false")
    below_target = target_flag is False
    _total_matches(scale.get("unfiltered_total"), "unfiltered_total", reasons)
    _total_matches(scale.get("filtered_total"), "filtered_total", reasons)
    page = scale.get("offset_page")
    offset, rows = _get(page, "offset"), _get(page, "row_count")
    if below_target:
        if (
            not (_is_int(offset) and _is_int(rows))
            or offset < OFFSET_PAGE_FLOOR
            or rows < 0
        ):
            reasons.append(
                f"offset_page must record offset >= {OFFSET_PAGE_FLOOR} and a row_count"
            )
    elif (
        not (_is_int(offset) and _is_int(rows))
        or offset < OFFSET_PAGE_FLOOR
        or rows <= 0
    ):
        reasons.append(f"offset_page must be nonempty at offset >= {OFFSET_PAGE_FLOOR}")
    scan = scale.get("full_scan")
    if not isinstance(scan, Mapping):
        reasons.append("full_scan section missing")
        return _gate("fabric_scale", reasons)
    unmeasured_detail: dict[str, Any] = {}
    total = scan.get("expected_total")
    kind = scale.get("corpus_kind")
    if kind == "deterministic_fabric_corpus":
        if below_target:
            reasons.append(
                "scale_target_met false requires an authorized_estate corpus"
            )
        if not _is_int(total) or total < MIN_CORPUS_ROWS:
            reasons.append(
                f"deterministic corpus must contain at least {MIN_CORPUS_ROWS} rows"
            )
    elif kind == "authorized_estate":
        if below_target:
            if not _is_int(total) or not 0 < total < MIN_CORPUS_ROWS:
                reasons.append(
                    f"scale_target_met false requires 0 < expected_total < {MIN_CORPUS_ROWS}"
                )
            else:
                unmeasured_detail = {
                    "scale_target_met": False,
                    "observed_total": total,
                    "required_total": MIN_CORPUS_ROWS,
                    "required_offset_page": OFFSET_PAGE_FLOOR,
                }
        elif not _is_int(total) or total < MIN_CORPUS_ROWS:
            reasons.append(
                f"authorized estate below {MIN_CORPUS_ROWS} rows requires "
                "scale_target_met false and is then unmeasured"
            )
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
    if not reasons and unmeasured_detail:
        return GateResult(
            "fabric_scale",
            UNMEASURED,
            (
                (
                    f"estate smaller than {MIN_CORPUS_ROWS} rows labelled "
                    "scale_target_met false: scan checks passed but the "
                    f"{MIN_CORPUS_ROWS}-row/offset-{OFFSET_PAGE_FLOOR} requirement "
                    "is unmeasured"
                ),
            ),
            unmeasured_detail,
        )
    return _gate("fabric_scale", reasons, details)


def validate_rollback(evidence: Mapping[str, Any]) -> GateResult:
    """Only the selector/pointer moves; every retained authority is preserved."""
    reasons: list[str] = []
    rollback = _get(evidence, "rollback")
    if not isinstance(rollback, Mapping):
        return _gate("rollback", ["rollback section missing"])
    details: dict[str, Any] = {}
    drill = "drill_scope" in rollback
    if drill:
        if rollback["drill_scope"] != DRILL_SCOPE:
            reasons.append(f"rollback.drill_scope must be '{DRILL_SCOPE}' when present")
            drill = False
        else:
            details["drill_scope"] = DRILL_SCOPE
            digest = rollback.get("drill_report_digest")
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                reasons.append(
                    "rollback.drill_report_digest missing or not a sha256 fingerprint"
                )
            if rollback.get("drill_root_kind") != DRILL_ROOT_KIND:
                reasons.append(
                    f"rollback.drill_root_kind must be '{DRILL_ROOT_KIND}'; "
                    "a local-root drill is not deployed evidence"
                )
            if rollback.get("drill_passed") is not True:
                reasons.append("rollback.drill_passed must be true")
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
    if drill:
        entry = preserved.get(AUDIT_CATEGORY)
        before, after, deleted = (
            _get(entry, k) for k in ("before", "after", "deleted")
        )
        if not all(_is_int(v) and v >= 0 for v in (before, after, deleted)):
            reasons.append(f"{AUDIT_CATEGORY}: before/after/deleted counts missing")
        elif deleted != 0 or after < before:
            reasons.append(f"{AUDIT_CATEGORY}: audit records were removed by rollback")
    return _gate("rollback", reasons, details)


def validate_scope_isolation(
    evidence: Mapping[str, Any], accept_unmeasured: frozenset[str] = frozenset()
) -> GateResult:
    """Out-of-scope and absent lookups must be indistinguishable."""
    reasons: list[str] = []
    if not _has(evidence, "scope_isolation"):
        return _absent_gate(
            "scope_isolation", accept_unmeasured, "scope_isolation section missing"
        )
    section = _get(evidence, "scope_isolation")
    if not isinstance(section, Mapping):
        return _gate("scope_isolation", ["scope_isolation section must be an object"])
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


def _accept_unmeasured_arg(value: str) -> frozenset[str]:
    names = frozenset(part.strip() for part in value.split(",") if part.strip())
    unknown = names - ACCEPTABLE_UNMEASURED_GATES
    if unknown or not names:
        raise argparse.ArgumentTypeError(
            "allowed gates: " + ", ".join(sorted(ACCEPTABLE_UNMEASURED_GATES))
        )
    return names


def validate_cutover_evidence(
    evidence: object, accept_unmeasured: frozenset[str] = frozenset()
) -> CutoverValidationReport:
    """Run every gate and return the overall report."""
    if not isinstance(evidence, Mapping):
        return CutoverValidationReport.from_gates(
            [GateResult("sanitization", FAILED, ("evidence must be a JSON object",))]
        )
    return CutoverValidationReport.from_gates(
        [
            validate_sanitization(evidence),
            validate_baseline_identity(evidence, accept_unmeasured),
            validate_publication_gates(evidence),
            validate_fabric_scale(evidence, accept_unmeasured),
            validate_rollback(evidence),
            validate_scope_isolation(evidence, accept_unmeasured),
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("evidence", type=Path, help="sanitized evidence JSON file")
    parser.add_argument(
        "--output", type=Path, help="write the report JSON to this path"
    )
    parser.add_argument(
        "--accept-unmeasured",
        type=_accept_unmeasured_arg,
        default=frozenset(),
        metavar="GATE[,GATE...]",
        help=(
            "report a wholly absent evidence section as 'unmeasured' instead of "
            "failed; allowed: " + ", ".join(sorted(ACCEPTABLE_UNMEASURED_GATES))
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read evidence: {type(exc).__name__}", file=sys.stderr)
        return 2
    report = validate_cutover_evidence(evidence, args.accept_unmeasured)
    rendered = report.to_json()
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    if report.unmeasured_gates:
        print(
            "UNMEASURED (not a full pass; complete=false): "
            + ", ".join(report.unmeasured_gates),
            file=sys.stderr,
        )
    if report.drill_scope_gates:
        print(
            "DRILL-SCOPED (isolated-prefix drill, not live-pointer proof): "
            + ", ".join(report.drill_scope_gates),
            file=sys.stderr,
        )
    return 1 if report.failed_gates else 0


if __name__ == "__main__":
    raise SystemExit(main())
