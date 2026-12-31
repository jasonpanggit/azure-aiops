"""Pre-promotion candidate gate for the inventory product, run by the publisher.

The publisher already holds the verified source rows and the exact canonical product
rows it wrote, and the candidate generation is readable from Fabric SQL before the
pointer moves. The gate proves, before promotion, what the API otherwise proves on its
first request for a generation:

* **Admission** - the API's own bounded admission of a generation (the read-only
  ``InventoryProductAuthority`` with its cumulative row and byte budgets, schema and
  integrity checks) runs against the candidate, so the gate cannot pass a generation the
  API would refuse to load. The SQL schema and COUNT half of that admission is G1.
* **G1 data fidelity** - every row of each of the five product tables is streamed back
  from SQL for the candidate generation, projected to the SQL-represented columns and
  compared as a multiset with the canonical product rows. No second implementation.
* **G2 served behaviour** - the production ``ReconciledInventorySqlReadPort`` pinned to
  the candidate is reconciled against the publisher-held reference with the *same* probe
  engine the API reconciler uses (``reconcile_generation``), then checked against
  oracle-free metamorphic invariants.

``enforce`` mode (the only production mode) raises ``ProductPublicationSafetyError``
before the pointer CAS on any non-passing outcome. ``record`` mode runs the gate and
records the outcome but never blocks promotion and swallows (while recording) any gate
crash or timeout; with an attesting API that promotes unservable generations, so it and
``off`` are refused unless explicitly allowed (tests and local experiments).
Results are written once per attempt as counts, probe ids and timings only - never rows.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

import pyarrow as pa

from api.scope import Scope
from fabric.product_publisher import PreCasRejectionError, ProductPublicationSafetyError
from storage.locking import LeaseLostError
from storage.onelake_documents import DocumentConflictError
from storage.product_reads import ProductReadError, read_bounded_verified_generation

from .attestation_signing import AttestationSigner, SignatureMode, sign_document
from .fabric_contracts import generation_qualified_inventory_contracts
from .gate_attestation import (
    ATTESTATION_DOCUMENT,
    versioned_attestation_document,
)
from .gate_diagnostics import SAMPLE_ROWS, diagnose
from .generation_reconcile import InventoryReconciliationError, reconcile_generation
from .models import resource_payload_hash
from .payload_store import InventoryPayloadStore
from .product_reader import build_generation_ports
from .query_adapter import _COLLATION, InventoryQueryUnavailableError, _identifier
from .served_generation import read_served_generation
from .sql_generation import sql_represented_columns

_LOGGER = logging.getLogger(__name__)

GATE_VERSION = 2
ENV_GATE_MODE = "AIOPS_INVENTORY_PUBLISHER_GATE_MODE"
ENV_GATE_DEADLINE = "AIOPS_INVENTORY_PUBLISHER_GATE_DEADLINE_SECONDS"
# The API serves a generation only with this gate's attestation, so a gate that does not
# block promotion (record) or does not run (off) promotes generations the API refuses.
# Both exist for tests and local experiments and need this explicit opt-in; production
# configuration (Terraform) never sets it and the job refuses them without it.
ENV_ALLOW_NON_ENFORCING = "AIOPS_INVENTORY_PUBLISHER_GATE_ALLOW_NON_ENFORCING"
DEFAULT_DEADLINE_SECONDS = 600.0
DEFAULT_PAGE_SIZE = 2_000
_MAX_ATTEMPTS = 1_000
_MAX_REFERENCE_BYTES = 128 * 1024 * 1024
_MAX_SUBSCRIPTIONS = 16
_SQL_STRING_BYTES = 8000
# The checked port fails closed with fixed messages. Transport, visibility and bound
# failures say so; every other message is a proven difference from the reference.
_NOT_A_DIFFERENCE = re.compile(r"unavailable|not fully visible|not confirmed|exceed|bound|timed out")


def _is_difference(exc: InventoryQueryUnavailableError) -> bool:
    return _NOT_A_DIFFERENCE.search(str(exc)) is None
_GENERATION_COLUMN = "product_generation_id"


class GateMode(str, Enum):
    """How the gate affects promotion."""

    OFF = "off"
    RECORD = "record"
    ENFORCE = "enforce"


def gate_settings_from_environment(
    environ: Mapping[str, str] | None = None,
) -> tuple[GateMode, float]:
    """Read the gate mode (default ``enforce``) and its deadline; reject bad values early.

    ``record`` and ``off`` are refused unless ``ENV_ALLOW_NON_ENFORCING`` is truthy.
    """
    environ = os.environ if environ is None else environ
    raw_mode = str(environ.get(ENV_GATE_MODE, "") or "").strip().lower() or GateMode.ENFORCE.value
    try:
        mode = GateMode(raw_mode)
    except ValueError as exc:
        raise ValueError(f"{ENV_GATE_MODE} must be enforce") from exc
    allowed = str(environ.get(ENV_ALLOW_NON_ENFORCING, "") or "").strip().lower()
    if mode is not GateMode.ENFORCE and allowed not in {"1", "true", "yes"}:
        raise ValueError(
            f"{ENV_GATE_MODE}={mode.value} is refused: the API requires the gate's attestation, "
            "so only enforce is a valid production mode"
        )
    raw_deadline = str(environ.get(ENV_GATE_DEADLINE, "") or "").strip()
    if not raw_deadline:
        return mode, DEFAULT_DEADLINE_SECONDS
    try:
        deadline = float(raw_deadline)
    except ValueError as exc:
        raise ValueError(f"{ENV_GATE_DEADLINE} must be a positive number") from exc
    if not 0 < deadline < 86_400:
        raise ValueError(f"{ENV_GATE_DEADLINE} must be a positive number")
    return mode, deadline


def read_source_datasets(
    source_root: Path | str, source_generation: str
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Read one verified source generation as the API's reconciliation reference does."""
    return read_bounded_verified_generation(
        source_root, source_generation, max_total_bytes=_MAX_REFERENCE_BYTES,
        required_datasets=tuple(generation_qualified_inventory_contracts()),
    )


def _is_sql_truncation(sql_value: Any, full: str) -> bool:
    """True only when SQL's ``varchar(8000)`` cut of ``full`` is exactly ``sql_value``.

    The cut keeps the first 8000 UTF-8 bytes of a longer value. A cut inside a multi-byte
    character leaves up to three undecodable bytes, which the endpoint drops or shows as
    trailing replacement characters. So SQL text must be a non-empty prefix that is
    byte-for-byte the longest whole-character prefix of ``full`` within 8000 bytes (its
    length therefore lies in 7997..8000), optionally followed by at most three replacement
    characters. Anything else (empty, short, altered, longer) is a real difference.
    """
    if not isinstance(sql_value, str):
        return False
    full_bytes = full.encode("utf-8")
    if len(full_bytes) <= _SQL_STRING_BYTES:
        return False
    expected = full_bytes[:_SQL_STRING_BYTES].decode("utf-8", errors="ignore")
    shown = sql_value.rstrip("\ufffd")
    return bool(expected) and shown == expected and len(sql_value) - len(shown) <= 3


class _GateTimeout(Exception):
    """The gate's own deadline passed between probes."""


def _short(logical_name: str) -> str:
    return logical_name.rsplit("/", 1)[-1]


def _normalize(field: pa.Field, value: Any) -> Any:
    """Coerce one value to its Arrow type's JSON form so SQL and Delta values compare."""
    if value is None:
        return None
    if pa.types.is_boolean(field.type):
        # A bit column arrives as bool/int; a stand-in may hand back "0"/"1" text.
        return value.strip().lower() in {"1", "true"} if isinstance(value, str) else bool(value)
    if pa.types.is_integer(field.type):
        return int(value)
    if pa.types.is_floating(field.type):
        return float(value)
    return value


def _digest(columns: list[pa.Field], row: Mapping[str, Any]) -> bytes:
    payload = {field.name: _normalize(field, row.get(field.name)) for field in columns}
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        ).encode("utf-8")
    ).digest()


class _Probes:
    """Ordered probe outcomes with timings; ids are fixed strings, never data."""

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self._monotonic = monotonic
        self.items: list[dict[str, Any]] = []
        self._current: tuple[str, float] | None = None
        self.current_id: str | None = None
        #: Why a served-behaviour comparison failed; fixed text, never data.
        self.reason = ""
    def begin(self, probe_id: str) -> None:
        self.close("passed")
        self._current = (probe_id, self._monotonic())
        self.current_id = probe_id

    def close(self, outcome: str) -> None:
        if self._current is not None:
            probe_id, started = self._current
            self.items.append(
                {"id": probe_id, "outcome": outcome, "seconds": round(self._monotonic() - started, 3)}
            )
            self._current = None

    @property
    def failed(self) -> list[str]:
        return [item["id"] for item in self.items if item["outcome"] != "passed"]


class InventoryCandidateGate:
    """Run G1 and G2 for a staged candidate product; see the module docstring."""

    def __init__(
        self,
        *,
        mode: GateMode,
        reader: Any,
        verifier: Any,
        publisher: Any,
        source_root: Path | str,
        source_datasets: Callable[[str], tuple[Mapping[str, Any], Mapping[str, Any]]] | None = None,
        reference_services: Callable[[], tuple[Any, Any]],
        assert_lock_held: Callable[[], None] | None = None,
        deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
        page_size: int = DEFAULT_PAGE_SIZE,
        admission_authority: Any = None,
        attestation_signer: AttestationSigner | None = None,
        signature_mode: SignatureMode = SignatureMode.OFF,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.mode = mode
        self._reader = reader
        self._verifier = verifier
        self._publisher = publisher
        self._source_root = source_root
        self._source_datasets = source_datasets or (
            lambda generation: read_source_datasets(source_root, generation)
        )
        self._reference_services = reference_services
        self._assert_lock_held = assert_lock_held
        self._deadline_seconds = deadline_seconds
        self._page_size = page_size
        self._admission_authority = admission_authority
        self._attestation_signer = attestation_signer
        self._signature_mode = signature_mode
        self._monotonic = monotonic
        self._now = now

    @property
    def deadline_seconds(self) -> float:
        """The gate's own time budget, which starts when the gate itself starts."""
        return self._deadline_seconds

    def __call__(self, product: Any) -> None:
        if self.mode is GateMode.OFF:
            return
        generation = product.manifest.product_generation_id
        started = self._monotonic()
        self._deadline = started + self._deadline_seconds
        self._served: Any = None
        probes = _Probes(self._monotonic)
        tables: dict[str, dict[str, Any]] = {}
        outcome, error_class = "passed", ""
        try:
            self._tick()
            self._run(product, probes, tables)
            # The deadline and the lease are cooperative checks between probes; without one
            # after the last probe a pass could be recorded (and attest) after both ran out.
            if not probes.failed:
                probes.begin("gate.complete")
                self._tick()
                probes.close("passed")
            outcome = "failed" if probes.failed else "passed"
        except LeaseLostError:
            raise
        except _GateTimeout:
            probes.close("timeout")
            outcome = "timeout"
        except InventoryReconciliationError:
            probes.close("timeout")
            outcome = "timeout"
        except InventoryQueryUnavailableError as exc:
            # These messages are fixed text in the code, never data.
            probes.reason = probes.reason or str(exc)
            if _is_difference(exc):
                probes.close("failed")
                outcome = "failed"
            else:
                probes.close("error")
                outcome, error_class = "error", type(exc).__name__
        except Exception as exc:  # noqa: BLE001 - a gate crash is recorded, never trusted
            probes.close("error")
            outcome, error_class = "error", type(exc).__name__
        probes.close("passed")
        if any(item["outcome"] == "failed" for item in probes.items):
            # A proven data difference outranks a later probe that crashed or timed out.
            outcome = "failed"
        seconds = self._monotonic() - started
        failed = probes.failed
        failed_probe = failed[0] if failed else ""
        result = {
            "gate_version": GATE_VERSION,
            "generation": generation,
            "source_generation": product.manifest.source_generation,
            "product_hash": product.manifest.product_hash,
            "mode": self.mode.value,
            "outcome": outcome,
            "failed_probe": failed_probe,
            "error_class": error_class,
            "reason": probes.reason,
            "seconds": round(seconds, 3),
            "recorded_at": self._now().isoformat(),
            "probes": probes.items,
            "tables": tables,
        }
        self._served = None
        recorded = self._record(generation, result)
        log = _LOGGER.info if outcome == "passed" else _LOGGER.warning
        log(
            "inventory_gate_result gate_version=%d generation=%s mode=%s outcome=%s "
            "seconds=%.2f probes=%d failed_probe=%s reason=%s",
            GATE_VERSION, generation, self.mode.value, outcome, seconds,
            len(probes.items), failed_probe or "none", probes.reason or "none",
        )
        if self.mode is GateMode.ENFORCE and (outcome != "passed" or not recorded):
            probe = failed_probe or ("gate-result" if not recorded else outcome)
            raise PreCasRejectionError(
                f"inventory product failed the SQL candidate gate: {probe}",
                probe=probe, generation=generation,
            )

    # -- orchestration -------------------------------------------------------

    def _tick(self) -> None:
        if self._assert_lock_held is not None:
            self._assert_lock_held()
        if self._monotonic() > self._deadline:
            raise _GateTimeout

    def _run(self, product: Any, probes: _Probes, tables: dict[str, dict[str, Any]]) -> None:
        enforce = self.mode is GateMode.ENFORCE
        self._admission(product, probes)
        if probes.failed and enforce:
            return
        self._g1(product, probes, tables)
        if probes.failed and enforce:
            return
        try:
            self._g2_engine(product, probes)
        except InventoryReconciliationError:
            raise
        except InventoryQueryUnavailableError as exc:
            if not _is_difference(exc):
                raise
            probes.reason = probes.reason or str(exc)
            probes.close("failed")
        if (probes.failed and enforce) or self._served is None:
            return
        self._g2_metamorphic(product, probes)

    # -- API admission -------------------------------------------------------

    def _admission(self, product: Any, probes: _Probes) -> None:
        """Load the candidate exactly as the API's read-only authority would."""
        if self._admission_authority is None:
            return
        probes.begin("admission.budget")
        self._tick()
        try:
            self._admission_authority.read_manifest(product.manifest.product_generation_id)
        except ProductReadError:
            probes.close("failed")
        probes.close("passed")

    # -- G1: data fidelity ---------------------------------------------------

    def _g1(self, product: Any, probes: _Probes, tables: dict[str, dict[str, Any]]) -> None:
        generation = product.manifest.product_generation_id
        contracts = generation_qualified_inventory_contracts()
        schema = _identifier(getattr(getattr(self._reader, "endpoint", None), "schema", None) or "dbo")
        for table in sorted(product.tables, key=lambda item: item.logical_name):
            logical = table.logical_name
            short = _short(logical)
            contract = contracts[logical]
            columns = [
                contract.schema.field(name) for name in sql_represented_columns(logical, contract.schema)
            ]
            summary = tables.setdefault(short, {"expected_rows": len(table.canonical_rows)})

            probes.begin(f"g1.schema.{short}")
            self._tick()
            sql_columns = self._reader.column_names(contract.table_name)
            summary["schema_match"] = sql_columns == {field.name for field in columns}
            if not summary["schema_match"]:
                probes.close("failed")
                continue

            probes.begin(f"g1.rows.{short}")
            self._tick()
            relation = f"{schema}.{_identifier(contract.table_name)}"
            where = f"[{_GENERATION_COLUMN}] COLLATE {_COLLATION} = ?"
            count = self._reader.query(
                f"SELECT COUNT_BIG(*) AS [total_count] FROM {relation} WHERE {where}",
                (generation,), max_rows=1,
            )
            total = count[0].get("total_count") if len(count) == 1 else None
            summary["sql_rows"] = total if type(total) is int else None
            if type(total) is not int or total != len(table.canonical_rows):
                probes.close("failed")
                continue

            probes.begin(f"g1.content.{short}")
            order = ", ".join(
                f"[{name}] COLLATE {_COLLATION}"
                for name in contract.identity_fields if name != _GENERATION_COLUMN
            )
            sql = (
                f"SELECT {', '.join(f'[{field.name}]' for field in columns)} FROM {relation} "
                f"WHERE {where} ORDER BY {order} OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
            )
            key_names = [name for name in contract.identity_fields if name != _GENERATION_COLUMN]
            missing, unexpected, recovered, diagnostics = self._compare_table(
                table, columns, key_names, sql, generation, total,
            )
            summary["missing_rows"], summary["unexpected_rows"] = missing, unexpected
            summary["payload_recovered_rows"] = recovered
            if diagnostics is not None:
                summary["diagnostics"] = diagnostics
                probes.close("failed")
        probes.close("passed")

    def _payload_recovery(self) -> Callable[[dict[str, Any]], tuple[dict[str, Any], bool]]:
        """Recover an over-limit resource payload by digest, exactly as the API does.

        The SQL endpoint exposes strings as ``varchar(8000)``, so a resource row whose
        ``tags_json`` or ``provider_payload_json`` is larger is truncated in SQL; the
        publisher stages the full pair content-addressed by ``resource_payload_hash`` and
        every served read recovers it from there when the SQL pair does not hash to it.
        """
        store = InventoryPayloadStore(self._publisher.product_root)

        def recover(row: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            digest = row.get("resource_payload_hash")
            if not isinstance(digest, str):
                return row, False
            try:
                if resource_payload_hash(row.get("tags_json"), row.get("provider_payload_json")) == digest:
                    return row, False
            except TypeError:
                pass
            try:
                tags, payload = store.read(digest)
            except (ProductReadError, OSError, ValueError, TypeError):
                return row, False
            # Only a genuine SQL truncation is excused: each column is equal or an
            # at-most-8000-byte prefix of a longer staged value (never altered text).
            for sql_value, full in ((row.get("tags_json"), tags), (row.get("provider_payload_json"), payload)):
                if sql_value != full and not _is_sql_truncation(sql_value, full):
                    return row, False
            return {**row, "tags_json": tags, "provider_payload_json": payload}, True

        return recover

    def _compare_table(
        self, table: Any, columns: list[pa.Field], key_names: list[str], sql: str,
        generation: str, total: int,
    ) -> tuple[int, int, int, dict[str, Any] | None]:
        recover = (
            self._payload_recovery()
            if table.logical_name == "inventory/resource_observations" else None
        )
        remaining: Counter[bytes] = Counter(
            _digest(columns, json.loads(row)) for row in table.canonical_rows
        )
        unexpected = recovered = 0
        sample: list[dict[str, Any]] = []
        offset = 0
        while offset < total:
            self._tick()
            wanted = min(self._page_size, total - offset)
            rows = self._reader.query(
                sql, (generation, offset, wanted), max_rows=self._page_size
            )
            if len(rows) != wanted:
                raise InventoryQueryUnavailableError("Inventory SQL page differs from its verified source")
            for row in rows:
                if recover is not None:
                    row, was_recovered = recover(row)
                    recovered += was_recovered
                key = _digest(columns, row)
                if remaining[key] > 0:
                    remaining[key] -= 1
                else:
                    unexpected += 1
                    if len(sample) < SAMPLE_ROWS:
                        sample.append(row)
            offset += wanted
        missing = sum(remaining.values())
        diagnostics = None
        if missing or unexpected:
            diagnostics = diagnose(
                table, columns, key_names, sample, _normalize,
                unexpected=unexpected, missing=missing,
            )
        return missing, unexpected, recovered, diagnostics

    # -- G2: served behaviour ------------------------------------------------

    def _served_port(self, product: Any) -> tuple[Any, Callable[[], Any]]:
        manifest = product.manifest
        eol_review, mapping_repository = self._reference_services()
        served_generation = read_served_generation(
            manifest, product_root=self._publisher.product_root, source_root=self._source_root,
        )
        return build_generation_ports(
            self._reader, manifest.product_generation_id, served_generation,
            lambda: self._source_datasets(manifest.source_generation),
            verifier=self._verifier, product_root=self._publisher.product_root,
            eol_review=eol_review, mapping_repository=mapping_repository,
        )

    def _g2_engine(self, product: Any, probes: _Probes) -> None:
        probes.begin("g2.setup")
        self._tick()
        served, reference = self._served_port(product)
        checked = reference()
        self._served = served
        remaining = max(self._deadline - self._monotonic(), 0.001)
        reconcile_generation(
            checked, served=served, deadline_seconds=remaining, monotonic=self._monotonic,
            on_step=lambda name: probes.begin(f"g2.{name}"), on_tick=self._tick,
        )
        probes.close("passed")

    def _g2_metamorphic(self, product: Any, probes: _Probes) -> None:
        served = self._served
        everything = Scope.unrestricted()

        probes.begin("g2.m.determinism")
        self._tick()
        first = served.list_all_resources(everything)
        second = served.list_all_resources(everything)
        if first["resources"] != second["resources"] or first["total"] != second["total"]:
            probes.close("failed")
        rows = first["resources"]

        probes.begin("g2.m.page_concat")
        self._tick()
        if first["total"] != len(rows) or not self._pages_equal(served, everything, rows):
            probes.close("failed")

        probes.begin("g2.m.family_totals")
        self._tick()
        families = sorted({row["family"] for row in rows})
        listed = sum(
            served.list_resources(everything, family=family, offset=0, limit=1)["total"]
            for family in families
        )
        if listed != first["total"]:
            probes.close("failed")

        probes.begin("g2.m.subscription_partition")
        self._tick()
        subscriptions = sorted({str(row.get("subscription_id") or "") for row in rows})
        if (
            subscriptions and "" not in subscriptions and len(subscriptions) <= _MAX_SUBSCRIPTIONS
            and sum(
                served.list_resources(
                    Scope.from_mapping({"subscription": [value]}), offset=0, limit=1
                )["total"]
                for value in subscriptions
            ) != first["total"]
        ):
            probes.close("failed")

        probes.begin("g2.m.absent_subscription")
        self._tick()
        absent = served.list_resources(
            Scope.from_mapping({"subscription": ["gate-absent-subscription"]}), offset=0, limit=1
        )
        if absent["total"] != 0 or absent["resources"]:
            probes.close("failed")

        probes.begin("g2.m.resolve_asset")
        self._tick()
        for resource in self._sample(rows):
            asset = served.resolve_asset(everything, resource["resource_id"])
            # The asset adds fields (containment) to the listing row it resolves.
            if any(asset.resource.get(key) != value for key, value in resource.items()):
                probes.close("failed")
                break
        probes.close("passed")

    def _pages_equal(self, served: Any, scope: Scope, rows: list[dict[str, Any]]) -> bool:
        collected: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = served.list_resources(scope, offset=offset, limit=self._page_size)
            collected.extend(page["resources"])
            offset += self._page_size
            self._tick()
            if not page.get("has_more", offset < page["total"]) or not page["resources"]:
                break
        return collected == rows

    @staticmethod
    def _sample(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The first row and up to two rows whose identity carries non-ASCII text."""
        chosen = rows[:1]
        chosen += [
            row for row in rows
            if isinstance(row.get("resource_id"), str) and not row["resource_id"].isascii()
        ][:2]
        return list({row["resource_id"]: row for row in chosen}.values())

    # -- durable result ------------------------------------------------------

    def _attest(self, generation: str, result: dict[str, Any], attempt: int) -> None:
        """Make sure an attestation the API admits exists; documents are never rewritten.

        The legacy ``passed.json`` is written first so an older API revision keeps
        working. If one already exists it is only trusted after the API's own admission
        policy accepts it; a stale or inadmissible one (a lower gate version, another
        mode, a failed outcome) is superseded by the immutable versioned marker, and the
        run fails (before the CAS in enforce mode) if no admissible marker results.
        """
        document = {
            "gate_version": GATE_VERSION,
            "generation": generation,
            "outcome": "passed",
            "product_hash": result["product_hash"],
            "mode": result["mode"],
            "attempt": attempt,
            "recorded_at": result["recorded_at"],
        }
        if self._signature_mode is not SignatureMode.OFF and self._attestation_signer is not None:
            try:
                document = sign_document(document, self._attestation_signer)
            except Exception as exc:  # only ``required`` refuses on a signing failure
                if self._signature_mode is SignatureMode.REQUIRED:
                    raise
                _LOGGER.warning(
                    "inventory_attestation_unsigned generation=%s error=%s",
                    generation, type(exc).__name__,
                )
        try:
            self._publisher.create_generation_document(generation, ATTESTATION_DOCUMENT, document)
            # ``required`` refuses a new marker the API would refuse, before anything is promoted.
            if self._signature_mode is SignatureMode.REQUIRED and not (
                self._admission_authority is not None and self._admitted(generation)
            ):
                raise ProductPublicationSafetyError("inventory gate attestation is not admissible")
            return
        except DocumentConflictError:
            pass  # an earlier run already wrote the immutable legacy marker
        if self._admission_authority is None:
            return
        if self._admitted(generation):
            return
        try:
            self._publisher.create_generation_document(
                generation, versioned_attestation_document(GATE_VERSION), document
            )
        except DocumentConflictError:
            pass  # a concurrent rerun wrote it; the check below decides
        if not self._admitted(generation):
            raise ProductPublicationSafetyError("inventory gate attestation is not admissible")

    def _admitted(self, generation: str) -> bool:
        try:
            self._admission_authority.read_gate_attestation(generation)
        except ProductReadError:
            return False
        return True

    def _record(self, generation: str, result: dict[str, Any]) -> bool:
        """Write the next-attempt result (and, when passed, the attestation); never row data."""
        try:
            for attempt in range(1, _MAX_ATTEMPTS + 1):
                try:
                    self._publisher.create_generation_document(
                        generation, f"gate-results/{attempt}.json", {**result, "attempt": attempt}
                    )
                except DocumentConflictError:
                    continue
                break
            else:
                raise ProductPublicationSafetyError("gate result attempts exhausted")
            if result["outcome"] == "passed":
                self._attest(generation, result, attempt)
        except LeaseLostError:
            raise
        except Exception as exc:  # noqa: BLE001 - recording must not block a record-mode run
            _LOGGER.warning(
                "inventory_gate_result_unrecorded generation=%s error=%s",
                generation, type(exc).__name__,
            )
            return False
        return True


def default_reference_services(document_root: Path | str) -> tuple[Any, Any]:
    """The lifecycle review and mapping repository the API builds from the same state root.

    The lifecycle search provider is deliberately the unavailable one: the gate never
    makes network calls, and the catalog document is the only lifecycle input it reads.
    """
    from storage.onelake_documents import OneLakeDocumentStore

    from .eol_repository import LocalEOLCatalogRepository
    from .eol_review import (
        CandidateResolver,
        EOLReviewService,
        UnavailableLifecycleSearchProvider,
    )
    from .mapping_repository import SoftwareMappingRepository

    store = OneLakeDocumentStore(str(document_root))
    review = EOLReviewService(
        repository=LocalEOLCatalogRepository(
            base_catalog=None, document_store=store, document_name="state/eol_catalog.json",
        ),
        resolver=CandidateResolver(web_search_fetch=UnavailableLifecycleSearchProvider().resolve),
    )
    mapping = SoftwareMappingRepository(
        document_store=OneLakeDocumentStore(str(document_root)),
        document_name="state/software_mappings.json",
    )
    return review, mapping


__all__ = [
    "GATE_VERSION",
    "GateMode",
    "InventoryCandidateGate",
    "default_reference_services",
    "gate_settings_from_environment",
    "read_source_datasets",
]
