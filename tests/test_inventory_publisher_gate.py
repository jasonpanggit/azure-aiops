"""Pre-promotion candidate gate: data fidelity, served behaviour, modes and durable results."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
import test_inventory_sql_routing as routing
import test_product_publication as publication
from test_inventory_sql_routing import SqliteInventoryReader

from fabric.product_publisher import ProductPublicationSafetyError
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.publisher_gate import (
    GATE_VERSION,
    GateMode,
    InventoryCandidateGate,
    gate_settings_from_environment,
)
from intelligence.inventory.query_adapter import InventorySqlReader
from intelligence.inventory.sql_generation import FabricSqlInventoryGenerationVerifier
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore
from storage.product_reads import ProductReadError

# Re-exported so pytest resolves the shared fixtures by name.
product = routing.product
readers = routing.readers
combined_generation = publication.combined_generation

SENTINELS = ("SENTINEL-ROW-DATA", "\u00e9-sentinel")


@pytest.fixture(autouse=True)
def _candidate_is_not_yet_gated(request):
    """The shared fixture stands in for an already gated generation; the gate writes its own."""
    if "readers" in request.fixturenames:
        fixture = request.getfixturevalue("readers")
        results = (
            Path(fixture.product.root) / "generations" / fixture.product.generation / "gate-results"
        )
        (results / "passed.json").unlink(missing_ok=True)
        if results.is_dir() and not any(results.iterdir()):
            results.rmdir()


class _DocumentPublisher:
    """The slice of FabricProductPublisher the gate uses, over a local document store."""

    def __init__(self, product_root: Path) -> None:
        self.product_root = product_root
        self._documents = OneLakeDocumentStore(product_root)

    def create_generation_document(self, generation: str, name: str, payload: dict[str, Any]) -> None:
        self._documents.create_only(f"generations/{generation}/{name}", payload)

    def result(self, generation: str, name: str) -> dict[str, Any]:
        return self._documents.read(f"generations/{generation}/gate-results/{name}")


def _gate(readers: Any, mode: GateMode = GateMode.RECORD, **options: Any) -> tuple[Any, Any]:
    reader = InventorySqlReader(readers.sql)
    publisher = _DocumentPublisher(readers.product.root)
    options.setdefault("admission_authority", InventoryProductAuthority(readers.product.root))
    gate = InventoryCandidateGate(
        mode=mode, reader=reader,
        verifier=FabricSqlInventoryGenerationVerifier(
            reader=reader, authority=InventoryProductAuthority(readers.product.root)
        ),
        publisher=publisher, source_root=readers.source_root,
        reference_services=lambda: (readers.legacy.eol_review, readers.legacy.mapping_repository),
        **options,
    )
    return gate, publisher


def _run(readers: Any, mode: GateMode = GateMode.RECORD, **options: Any) -> dict[str, Any]:
    gate, publisher = _gate(readers, mode, **options)
    gate(readers.product)
    return publisher.result(readers.product.generation, "1.json")


def test_clean_candidate_passes_every_probe_and_attests(readers) -> None:
    result = _run(readers)
    assert result["outcome"] == "passed", result
    assert result["failed_probe"] == "" and result["gate_version"] == GATE_VERSION
    ids = [probe["id"] for probe in result["probes"]]
    assert {"g1.schema.os_observations", "g1.content.resource_observations", "g2.listing_scan",
            "g2.text_probes", "g2.m.page_concat"} <= set(ids)
    assert all(probe["outcome"] == "passed" for probe in result["probes"])
    publisher = _DocumentPublisher(readers.product.root)
    attestation = publisher.result(readers.product.generation, "passed.json")
    assert attestation["product_hash"] == readers.product.manifest.product_hash
    assert attestation["mode"] == "record"


def _resource_table(readers: Any) -> str:
    return next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/resource_observations"
    )


def _sql(readers: Any, statement: str, *parameters: Any) -> None:
    readers.sql.connection.execute(statement, parameters)


def _mutate_altered_non_ascii(readers: Any) -> None:
    table = _resource_table(readers)
    _sql(readers, f'UPDATE dbo."{table}" SET tags_json = ?', '{"name":"\u65e5\u672c\u8a9e!"}')


def _mutate_truncated_text(readers: Any) -> None:
    table = _resource_table(readers)
    _sql(readers, f'UPDATE dbo."{table}" SET provider_payload_json = substr(provider_payload_json, 1, 10)')


def _mutate_swapped_family(readers: Any) -> None:
    _sql(readers, f'UPDATE dbo."{_resource_table(readers)}" SET family = ?', "os")


def _mutate_missing_row(readers: Any) -> None:
    _sql(readers, f'DELETE FROM dbo."{_resource_table(readers)}"')


def _mutate_extra_row(readers: Any) -> None:
    table = _resource_table(readers)
    _sql(
        readers,
        f'INSERT INTO dbo."{table}" SELECT * FROM dbo."{table}"',
    )


def _mutate_count_lag(readers: Any) -> None:
    name = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/software_source_status"
    )
    _sql(readers, f'DELETE FROM dbo."{name}"')


def _mutate_schema_drift(readers: Any) -> None:
    name = _resource_table(readers)
    readers.sql.columns[name] = readers.sql.columns[name] - {"tier"}


MUTATIONS = [
    (_mutate_altered_non_ascii, "g1.content.resource_observations"),
    (_mutate_truncated_text, "g1.content.resource_observations"),
    (_mutate_swapped_family, "g1.content.resource_observations"),
    (_mutate_missing_row, "g1.rows.resource_observations"),
    (_mutate_extra_row, "g1.rows.resource_observations"),
    (_mutate_count_lag, "g1.rows.software_source_status"),
    (_mutate_schema_drift, "g1.schema.resource_observations"),
]


@pytest.mark.parametrize(("mutate", "probe"), MUTATIONS, ids=[m.__name__ for m, _ in MUTATIONS])
def test_each_mutation_fails_the_right_probe_without_blocking_in_record_mode(
    readers, mutate, probe
) -> None:
    mutate(readers)
    result = _run(readers)  # record mode: returns normally
    assert result["outcome"] == "failed" and result["failed_probe"] == probe
    assert result["mode"] == "record"
    assert not (Path(readers.product.root) / "generations" / readers.product.generation
                / "gate-results" / "passed.json").exists()


@pytest.mark.parametrize(("mutate", "probe"), MUTATIONS, ids=[m.__name__ for m, _ in MUTATIONS])
def test_enforce_blocks_each_mutation_with_a_safety_error(readers, mutate, probe) -> None:
    mutate(readers)
    gate, publisher = _gate(readers, GateMode.ENFORCE)
    with pytest.raises(ProductPublicationSafetyError, match=probe):
        gate(readers.product)
    result = publisher.result(readers.product.generation, "1.json")
    assert result["outcome"] == "failed" and result["mode"] == "enforce"


def test_enforce_passes_a_clean_candidate_and_attests(readers) -> None:
    result = _run(readers, GateMode.ENFORCE)
    assert result["outcome"] == "passed" and result["mode"] == "enforce"


def test_record_mode_records_and_swallows_a_gate_crash(readers, caplog) -> None:
    readers.sql.failure = RuntimeError("driver text with SENTINEL-ROW-DATA")
    with caplog.at_level(logging.INFO):
        result = _run(readers)
    assert result["outcome"] == "error" and result["error_class"] == "RuntimeError"
    assert "SENTINEL-ROW-DATA" not in json.dumps(result)
    assert any("inventory_gate_result" in record.message and "outcome=error" in record.message
               for record in caplog.records)


def test_enforce_mode_fails_closed_on_a_gate_crash(readers) -> None:
    readers.sql.failure = RuntimeError("boom")
    gate, publisher = _gate(readers, GateMode.ENFORCE)
    with pytest.raises(ProductPublicationSafetyError, match="g1.rows"):
        gate(readers.product)
    assert publisher.result(readers.product.generation, "1.json")["outcome"] == "error"


class _Clock:
    def __init__(self, step: float) -> None:
        self.now, self.step = 0.0, step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_deadline_is_recorded_and_swallowed_in_record_mode_and_blocks_in_enforce(readers) -> None:
    result = _run(readers, GateMode.RECORD, deadline_seconds=25.0, monotonic=_Clock(10.0))
    assert result["outcome"] == "timeout" and result["failed_probe"]
    gate, _ = _gate(readers, GateMode.ENFORCE, deadline_seconds=25.0, monotonic=_Clock(10.0))
    with pytest.raises(ProductPublicationSafetyError):
        gate(readers.product)


def test_lock_is_asserted_between_probes_and_lease_loss_is_never_swallowed(readers) -> None:
    from storage.locking import LeaseLostError

    calls: list[int] = []

    def held() -> None:
        calls.append(1)
        if len(calls) > 3:
            raise LeaseLostError("lost")

    gate, _ = _gate(readers, GateMode.RECORD, assert_lock_held=held)
    with pytest.raises(LeaseLostError):
        gate(readers.product)
    clean_calls: list[int] = []
    _run(readers, assert_lock_held=lambda: clean_calls.append(1))
    assert len(clean_calls) > 20


def test_off_mode_does_nothing(readers) -> None:
    gate, _ = _gate(readers, GateMode.OFF)
    gate(readers.product)
    assert not (Path(readers.product.root) / "generations" / readers.product.generation
                / "gate-results").exists()


def test_rerun_of_the_same_generation_writes_the_next_attempt_and_never_overwrites(readers) -> None:
    gate, publisher = _gate(readers)
    gate(readers.product)
    first = publisher.result(readers.product.generation, "1.json")
    _mutate_swapped_family(readers)
    gate(readers.product)
    assert publisher.result(readers.product.generation, "1.json") == first
    second = publisher.result(readers.product.generation, "2.json")
    assert second["attempt"] == 2 and second["outcome"] == "failed"
    # The attestation of the earlier pass is immutable; a later failure never rewrites it.
    assert publisher.result(readers.product.generation, "passed.json")["attempt"] == 1


def test_results_never_contain_row_data(readers) -> None:
    table = _resource_table(readers)
    _sql(readers, f'UPDATE dbo."{table}" SET resource_name = ?, tags_json = ?',
         SENTINELS[0], json.dumps({"k": SENTINELS[1]}, ensure_ascii=False))
    readers.sql.failure = None
    result = _run(readers)
    assert result["outcome"] == "failed"
    documents = Path(readers.product.root) / "generations" / readers.product.generation / "gate-results"
    text = "".join(path.read_text(encoding="utf-8") for path in documents.glob("*.json"))
    assert text and not any(sentinel in text for sentinel in SENTINELS)
    assert not any(token in text for token in ("sub-a", "microsoft.web", "/subscriptions"))
    diagnostics = result["tables"]["resource_observations"]["diagnostics"]
    assert diagnostics["mismatching_columns"] == {"resource_name": 1, "tags_json": 1}
    assert re.fullmatch(r"[0-9a-f]{12}", diagnostics["rows"][0]["key_id"])


def test_gate_settings_default_to_enforce_and_reject_unknown_values() -> None:
    assert gate_settings_from_environment({}) == (GateMode.ENFORCE, 600.0)
    assert gate_settings_from_environment(
        {"AIOPS_INVENTORY_PUBLISHER_GATE_MODE": " Enforce ",
         "AIOPS_INVENTORY_PUBLISHER_GATE_DEADLINE_SECONDS": "30"}
    ) == (GateMode.ENFORCE, 30.0)
    for bad in ({"AIOPS_INVENTORY_PUBLISHER_GATE_MODE": "block"},
                {"AIOPS_INVENTORY_PUBLISHER_GATE_DEADLINE_SECONDS": "0"}):
        with pytest.raises(ValueError):
            gate_settings_from_environment(bad)


@pytest.mark.parametrize("mode", ["record", "off"])
def test_non_enforcing_modes_are_refused_without_the_explicit_test_opt_in(mode) -> None:
    with pytest.raises(ValueError, match="only enforce"):
        gate_settings_from_environment({"AIOPS_INVENTORY_PUBLISHER_GATE_MODE": mode})
    allowed = gate_settings_from_environment({
        "AIOPS_INVENTORY_PUBLISHER_GATE_MODE": mode,
        "AIOPS_INVENTORY_PUBLISHER_GATE_ALLOW_NON_ENFORCING": "true",
    })
    assert allowed[0] is GateMode(mode)


def test_documents_cannot_be_overwritten_by_the_publisher_primitive(tmp_path) -> None:
    from fabric.product_publisher import FabricProductPublisher
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )
    from storage.datasets import DatasetStore

    publisher = FabricProductPublisher(
        DatasetStore(tmp_path / "products"), product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    publisher.create_generation_document("gen-1", "gate-results/1.json", {"a": 1})
    with pytest.raises(DocumentConflictError):
        publisher.create_generation_document("gen-1", "gate-results/1.json", {"a": 2})
    for bad_generation, bad_name in (("../x", "a.json"), ("gen-1", "../a.json"), ("gen-1", "a/../b")):
        with pytest.raises(ProductPublicationSafetyError):
            publisher.create_generation_document(bad_generation, bad_name, {})


def test_reference_divergence_fails_the_served_behaviour_probe_not_the_data_gate(readers) -> None:
    from intelligence.inventory.publisher_gate import read_source_datasets

    def diverged(generation: str) -> Any:
        manifest, datasets = read_source_datasets(readers.source_root, generation)
        return manifest, {**datasets, "inventory/resource_observations": []}

    result = _run(readers, source_datasets=diverged)
    assert result["outcome"] == "failed"
    assert result["failed_probe"].startswith("g2.") and result["failed_probe"] != "g2.setup"
    # The probe id covers several comparisons; the reason names the one that differed.
    assert result["reason"].startswith("Inventory ")
    assert all(
        probe["outcome"] == "passed" for probe in result["probes"] if probe["id"].startswith("g1.")
    )


# ---------------------------------------------------------------------------
# Publisher integration: a local-store FabricProductPublisher with the real gate
# ---------------------------------------------------------------------------

@pytest.fixture
def staged(request):
    return _staged(request)


@pytest.fixture
def staged_oversized(request):
    """A candidate whose only resource row carries a payload over SQL's 8000-byte limit."""
    return _staged(request, oversize=True)


def _staged(request, *, oversize=False):
    from fabric.product_publisher import FabricProductPublisher
    from intelligence.inventory.fabric_publication import (
        InventoryProductSubmission,
        build_inventory_domain_product,
        inventory_product_table_contracts,
        submit_inventory_domain_product,
    )
    from intelligence.inventory.publisher_gate import default_reference_services
    from storage.datasets import DatasetStore, GenerationPointerConditions

    store, manifest = request.getfixturevalue("combined_generation")
    from intelligence.inventory.combine import _load_combined_inventory_generation

    datasets, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    if oversize:
        row = datasets["inventory/resource_observations"][0]
        payload = json.loads(row["provider_payload_json"])
        payload.setdefault("properties", {})["blob"] = "\u00e9" * 9000
        row["provider_payload_json"] = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    publisher = FabricProductPublisher(
        DatasetStore(store.document_root), product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )

    def product(generation: str) -> Any:
        return build_inventory_domain_product(
            datasets=datasets, source_generation=manifest["runId"], product_generation_id=generation,
        )

    first = submit_inventory_domain_product(
        publisher, InventoryProductSubmission(product("first"), GenerationPointerConditions.initial(), "a", 1),
    )
    candidate = product("second")
    sql = SqliteInventoryReader(candidate.tables)
    reader = InventorySqlReader(sql)

    def resident_source(generation: str) -> Any:
        # The reference must see the same (mutated) rows the product was built from.
        from intelligence.inventory.publisher_gate import read_source_datasets

        return read_source_datasets(store.document_root, generation)[0], datasets

    def gate(mode: GateMode, **options: Any) -> InventoryCandidateGate:
        if oversize:
            options.setdefault("source_datasets", resident_source)
        return InventoryCandidateGate(
            mode=mode, reader=reader,
            verifier=FabricSqlInventoryGenerationVerifier(reader=reader, publisher=publisher),
            publisher=publisher, source_root=store.document_root,
            reference_services=lambda: default_reference_services(store.document_root),
            **options,
        )

    def submit(candidate_gate: Any, owner: str = "b", fence: int = 2) -> Any:
        return submit_inventory_domain_product(
            publisher,
            InventoryProductSubmission(
                candidate, GenerationPointerConditions.from_snapshot(first), owner, fence
            ),
            candidate_gate=candidate_gate,
        )

    from types import SimpleNamespace

    return SimpleNamespace(
        publisher=publisher, first=first, candidate=candidate, sql=sql, gate=gate, submit=submit,
        first_manifest=publisher.read_manifest("first"),
        results=Path(publisher.product_root) / "generations" / "second" / "gate-results",
    )


def test_enforce_failure_leaves_the_pointer_unchanged_with_a_staged_audited_generation(staged) -> None:
    staged.sql.connection.execute(
        'UPDATE dbo."inventory_resource_observations_product_v1" SET resource_name = resource_name || ?',
        ("x",),
    )
    with pytest.raises(ProductPublicationSafetyError, match="g1.content.resource_observations"):
        staged.submit(staged.gate(GateMode.ENFORCE))
    assert staged.publisher.read_pointer() == staged.first
    assert staged.publisher.read_manifest("second") == staged.candidate.manifest
    audits = list((Path(staged.publisher.product_root) / "publication-audits").glob("promotion-*"))
    assert audits
    assert json.loads((staged.results / "1.json").read_text())["outcome"] == "failed"
    assert not (staged.results / "passed.json").exists()


def test_record_failure_never_blocks_promotion(staged) -> None:
    staged.sql.connection.execute(
        'UPDATE dbo."inventory_resource_observations_product_v1" SET resource_name = resource_name || ?',
        ("x",),
    )
    promoted = staged.submit(staged.gate(GateMode.RECORD))
    assert promoted.pointer.active_generation == "second"
    assert json.loads((staged.results / "1.json").read_text())["outcome"] == "failed"


def test_enforce_clean_run_promotes_and_attests_then_the_active_path_regates(staged) -> None:
    promoted = staged.submit(staged.gate(GateMode.ENFORCE))
    assert promoted.pointer.active_generation == "second"
    attestation = json.loads((staged.results / "passed.json").read_text())
    assert attestation["product_hash"] == staged.candidate.manifest.product_hash
    # Retrying the already-active generation runs the gate again (attempt 2) and returns it.
    again = staged.submit(staged.gate(GateMode.ENFORCE))
    assert again.pointer.active_generation == "second"
    assert json.loads((staged.results / "2.json").read_text())["attempt"] == 2


def test_record_crash_during_integration_is_swallowed_and_promotion_proceeds(staged) -> None:
    staged.sql.failure = RuntimeError("boom")
    promoted = staged.submit(staged.gate(GateMode.RECORD))
    assert promoted.pointer.active_generation == "second"
    assert json.loads((staged.results / "1.json").read_text())["outcome"] == "error"


def test_gate_runs_after_the_visibility_check_before_promotion(staged) -> None:
    order: list[str] = []
    from intelligence.inventory.fabric_publication import (
        InventoryProductSubmission,
        submit_inventory_domain_product,
    )
    from storage.datasets import GenerationPointerConditions

    promoted = submit_inventory_domain_product(
        staged.publisher,
        InventoryProductSubmission(
            staged.candidate, GenerationPointerConditions.from_snapshot(staged.first), "b", 2
        ),
        visibility_check=lambda generation: order.append(f"visible:{generation}"),
        candidate_gate=lambda product: order.append(
            f"gate:{product.manifest.product_generation_id}:"
            f"{staged.publisher.read_pointer().pointer.active_generation}"
        ),
    )
    assert order == ["visible:second", "gate:second:first"]
    assert promoted.pointer.active_generation == "second"


def test_combine_builds_the_gate_from_the_environment(monkeypatch, tmp_path) -> None:
    from intelligence.inventory.combine import _build_candidate_gate
    from storage.datasets import DatasetStore

    store = DatasetStore(tmp_path / "root")
    options = {
        "sql_reader": type("Reader", (), {"endpoint": None})(), "verifier": object(),
        "publisher": type("Publisher", (), {"product_root": tmp_path / "root" / "inventory-products"})(),
        "store": store, "source_manifest": {"runId": "run"},
        "source_datasets": {}, "assert_lock_held": None,
    }
    monkeypatch.delenv("AIOPS_INVENTORY_PUBLISHER_GATE_MODE", raising=False)
    monkeypatch.delenv("AIOPS_INVENTORY_PUBLISHER_GATE_ALLOW_NON_ENFORCING", raising=False)
    gate = _build_candidate_gate(**options)
    assert gate.mode is GateMode.ENFORCE
    # The gate admits with the API's own authority at its default cumulative budgets.
    api_defaults = InventoryProductAuthority(tmp_path / "root" / "inventory-products")
    assert (gate._admission_authority._max_rows, gate._admission_authority._max_total_bytes) == (
        api_defaults._max_rows, api_defaults._max_total_bytes
    ) == (50_000, 128 * 1024 * 1024)
    monkeypatch.setenv("AIOPS_INVENTORY_PUBLISHER_GATE_MODE", "off")
    with pytest.raises(ValueError, match="refused"):
        _build_candidate_gate(**options)
    monkeypatch.setenv("AIOPS_INVENTORY_PUBLISHER_GATE_ALLOW_NON_ENFORCING", "1")
    assert _build_candidate_gate(**options) is None
    monkeypatch.setenv("AIOPS_INVENTORY_PUBLISHER_GATE_MODE", "enforce")
    assert _build_candidate_gate(**options).mode is GateMode.ENFORCE
    # The API would refuse every unsigned generation, so the publisher refuses to start.
    monkeypatch.setenv("AIOPS_INVENTORY_ATTESTATION_SIGNATURE_MODE", "required")
    monkeypatch.setenv(
        "AIOPS_INVENTORY_ATTESTATION_SIGNING_KEY_ID",
        "https://example-attest.vault.azure.net/keys/inventory-attestation",
    )
    monkeypatch.delenv("AIOPS_INVENTORY_ATTESTATION_SIGNER_CLIENT_ID", raising=False)
    with pytest.raises(ValueError, match="signer client id"):
        _build_candidate_gate(**options)


def _truncate_in_sql(staged: Any) -> None:
    """Cut the payload where the Fabric SQL endpoint does: at 8000 UTF-8 bytes."""
    table = "inventory_resource_observations_product_v1"
    (value,) = staged.sql.connection.execute(
        f'SELECT provider_payload_json FROM dbo."{table}"'
    ).fetchone()
    cut = value.encode("utf-8")[:8000].decode("utf-8", errors="ignore")
    assert 7997 <= len(cut.encode("utf-8")) <= 8000 < len(value.encode("utf-8"))
    staged.sql.connection.execute(f'UPDATE dbo."{table}" SET provider_payload_json = ?', (cut,))


def test_sql_truncated_oversized_payload_is_recovered_like_the_api_and_the_gate_passes(
    staged_oversized,
) -> None:
    _truncate_in_sql(staged_oversized)
    promoted = staged_oversized.submit(staged_oversized.gate(GateMode.ENFORCE))
    assert promoted.pointer.active_generation == "second"
    result = json.loads((staged_oversized.results / "1.json").read_text())
    assert result["outcome"] == "passed" and result["gate_version"] == GATE_VERSION
    table = result["tables"]["resource_observations"]
    assert table["payload_recovered_rows"] == 1 and "diagnostics" not in table


def test_truncation_is_not_excused_without_the_staged_payload_and_is_diagnosed(
    staged_oversized,
) -> None:
    _truncate_in_sql(staged_oversized)
    gate = staged_oversized.gate(GateMode.RECORD)

    def gate_without_sidecars(product: Any) -> None:
        for sidecar in (Path(staged_oversized.publisher.product_root) / "payloads").glob("*.json"):
            sidecar.unlink()
        gate(product)

    staged_oversized.submit(gate_without_sidecars)
    table = json.loads((staged_oversized.results / "1.json").read_text())["tables"][
        "resource_observations"
    ]
    row = table["diagnostics"]["rows"][0]["columns"]["provider_payload_json"]
    assert table["diagnostics"]["mismatching_columns"] == {"provider_payload_json": 1}
    assert row["relation"] == "actual_is_prefix_truncation"
    assert row["expected"]["utf8_bytes"] > 8000 and row["actual"]["utf8_bytes"] <= 8000
    assert row["actual"]["non_ascii"] is True


def test_an_altered_oversized_payload_is_not_mistaken_for_truncation(staged_oversized) -> None:
    staged_oversized.sql.connection.execute(
        'UPDATE dbo."inventory_resource_observations_product_v1" '
        "SET provider_payload_json = ?",
        ("x" * 100,),
    )
    staged_oversized.submit(staged_oversized.gate(GateMode.RECORD))
    table = json.loads((staged_oversized.results / "1.json").read_text())["tables"][
        "resource_observations"
    ]
    assert table["payload_recovered_rows"] == 0
    assert table["diagnostics"]["mismatching_columns"] == {"provider_payload_json": 1}


def test_diagnostic_relations_classify_without_revealing_values() -> None:
    from intelligence.inventory.gate_diagnostics import relation, shape

    assert relation("abc", "abc  ") == "trailing_whitespace"
    assert relation("abcdef", "abc") == "actual_is_prefix_truncation"
    assert relation('{"a":1,"b":2}', '{"b": 2, "a": 1}') == "json_equivalent"
    assert relation("e\u0301", "\u00e9") == "unicode_normalization"
    assert relation("ABC", "abc") == "case_only"
    assert relation("", None) == "none_vs_empty"
    assert relation("abc", "abd") == "same_length_different_content"
    described = shape("\u00a0caf\u00e9 ")
    assert described == {
        "type": "str", "length": 6, "utf8_bytes": 8, "empty": False, "non_ascii": True,
        "leading_whitespace": True, "trailing_whitespace": True, "nbsp": True,
        "replacement_char": False, "control_chars": False,
    }


def _budget_needs(readers: Any) -> tuple[int, int]:
    """The cumulative rows and bytes the API's authority consumes loading this candidate."""
    authority = InventoryProductAuthority(readers.product.root)
    manifest = readers.product.manifest
    rows = sum(entry.row_count for entry in manifest.tables)
    used = sum(
        authority._read_table(entry, manifest.product_generation_id, 1 << 40)[1]
        for entry in manifest.tables
    )
    return rows, used


@pytest.mark.parametrize("budget", ["rows", "bytes"])
def test_the_gate_applies_the_apis_cumulative_budgets_before_the_pointer_moves(
    readers, budget
) -> None:
    rows, used = _budget_needs(readers)
    assert rows > 0 and used > 0
    exact = {"rows": {"max_rows": rows}, "bytes": {"max_total_bytes": used}}[budget]
    passing = InventoryProductAuthority(readers.product.root, **exact)
    result = _run(readers, GateMode.ENFORCE, admission_authority=passing)
    assert result["outcome"] == "passed"
    assert result["probes"][0] == {**result["probes"][0], "id": "admission.budget", "outcome": "passed"}


@pytest.mark.parametrize("budget", ["rows", "bytes"])
def test_a_candidate_over_the_api_budget_fails_the_gate_with_the_admission_probe(
    readers, budget
) -> None:
    rows, used = _budget_needs(readers)
    over = {"rows": {"max_rows": rows - 1}, "bytes": {"max_total_bytes": used - 1}}[budget]
    refusing = InventoryProductAuthority(readers.product.root, **over)
    gate, publisher = _gate(readers, GateMode.ENFORCE, admission_authority=refusing)
    with pytest.raises(ProductPublicationSafetyError, match="admission.budget"):
        gate(readers.product)
    result = publisher.result(readers.product.generation, "1.json")
    assert result["outcome"] == "failed" and result["failed_probe"] == "admission.budget"
    # Enforce stops before any SQL probe, and nothing attests the generation.
    assert [probe["id"] for probe in result["probes"]] == ["admission.budget"]
    assert not (Path(readers.product.root) / "generations" / readers.product.generation
                / "gate-results" / "passed.json").exists()
    record = _run(readers, GateMode.RECORD, admission_authority=refusing)
    assert record["failed_probe"] == "admission.budget"


def _write_marker(readers: Any, name: str, **overrides: Any) -> Path:
    generation = readers.product.generation
    path = Path(readers.product.root) / "generations" / generation / "gate-results" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "gate_version": GATE_VERSION, "generation": generation, "outcome": "passed",
        "product_hash": readers.product.manifest.product_hash, "mode": "record", "attempt": 1,
        "recorded_at": "2026-12-01T14:30:40+00:00", **overrides,
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


STALE_MARKERS = {
    "lower-gate-version": {"gate_version": 1},
    "failed-outcome": {"outcome": "failed"},
    "other-manifest": {"product_hash": "0" * 64},
    "off-mode": {"mode": "off"},
}


@pytest.mark.parametrize("stale", sorted(STALE_MARKERS))
def test_a_stale_marker_is_superseded_by_a_versioned_one_after_a_successful_enforce_rerun(
    readers, stale
) -> None:
    legacy = _write_marker(readers, "passed.json", **STALE_MARKERS[stale])
    authority = InventoryProductAuthority(readers.product.root)
    with pytest.raises(ProductReadError):
        authority.read_gate_attestation(readers.product.generation)
    result = _run(readers, GateMode.ENFORCE)
    assert result["outcome"] == "passed"
    # The immutable stale document is untouched; the API admits the versioned replacement.
    assert json.loads(legacy.read_text())["gate_version"] == STALE_MARKERS[stale].get(
        "gate_version", GATE_VERSION
    )
    assert (legacy.parent / f"passed.v{GATE_VERSION}.json").is_file()
    admitted = authority.read_gate_attestation(readers.product.generation)
    assert admitted.gate_version == GATE_VERSION and admitted.mode == "enforce"


def test_an_admissible_existing_marker_is_kept_and_no_replacement_is_written(readers) -> None:
    legacy = _write_marker(readers, "passed.json", mode="record")
    result = _run(readers, GateMode.ENFORCE)
    assert result["outcome"] == "passed"
    assert not (legacy.parent / f"passed.v{GATE_VERSION}.json").exists()
    assert json.loads(legacy.read_text())["mode"] == "record"


def test_enforce_fails_before_the_cas_when_no_admissible_marker_can_result(readers) -> None:
    _write_marker(readers, "passed.json", gate_version=1)

    class _NeverAdmits:
        def read_gate_attestation(self, generation: str) -> Any:
            raise ProductReadError("no admissible marker")

        def read_manifest(self, generation: str) -> Any:
            return InventoryProductAuthority(readers.product.root).read_manifest(generation)

    gate, _ = _gate(readers, GateMode.ENFORCE, admission_authority=_NeverAdmits())
    with pytest.raises(ProductPublicationSafetyError, match="gate-result"):
        gate(readers.product)


def test_gate_version_the_publisher_writes_is_one_the_api_reads() -> None:
    from intelligence.inventory.gate_attestation import MAX_SUPPORTED_GATE_VERSION

    assert GATE_VERSION <= MAX_SUPPORTED_GATE_VERSION


def _cut(full: str) -> str:
    return full.encode("utf-8")[:8000].decode("utf-8", errors="ignore")


@pytest.mark.parametrize("full", [
    "a" * 9000,
    "\u00e9" * 5000,
    "a" + "\u00e9" * 5000,  # the cut lands inside a two-byte character
    "aaa" + "\u20ac" * 3000,  # ... and inside a three-byte character
    "aa" + "\u20ac" * 3000,
    "\U0001f600" * 3000 + "z",  # ... and inside a four-byte character
], ids=["ascii", "two-byte", "two-byte-split", "three-byte-split", "three-byte-exact", "four-byte"])
def test_the_exact_sql_cut_of_an_oversized_value_is_a_truncation(full) -> None:
    from intelligence.inventory.publisher_gate import _is_sql_truncation

    cut = _cut(full)
    assert 7997 <= len(cut.encode("utf-8")) <= 8000
    assert _is_sql_truncation(cut, full)
    for replacements in range(1, 4):
        assert _is_sql_truncation(cut + "\ufffd" * replacements, full)
    assert not _is_sql_truncation(cut + "\ufffd" * 4, full)


@pytest.mark.parametrize("make", [
    lambda full, cut: "",
    lambda full, cut: "\ufffd\ufffd",
    lambda full, cut: cut.encode("utf-8")[:100].decode("utf-8", errors="ignore"),
    lambda full, cut: cut.encode("utf-8")[:7000].decode("utf-8", errors="ignore"),
    lambda full, cut: cut[:-1],
    lambda full, cut: "X" + cut[1:],
    lambda full, cut: cut[:-3] + "!!!",
    lambda full, cut: full,
    lambda full, cut: cut + full[len(cut):][:1],
    lambda full, cut: None,
], ids=["empty", "only-replacement", "short", "7000-bytes", "one-char-short", "altered-head",
        "altered-tail", "uncut-longer-than-limit", "one-char-over", "not-text"])
def test_anything_but_the_exact_sql_cut_is_not_excused(make) -> None:
    from intelligence.inventory.publisher_gate import _is_sql_truncation

    full = "caf\u00e9-" * 3000
    assert len(full.encode("utf-8")) > 8000
    assert not _is_sql_truncation(make(full, _cut(full)), full)


def test_a_value_within_the_limit_is_never_a_truncation() -> None:
    from intelligence.inventory.publisher_gate import _is_sql_truncation

    assert not _is_sql_truncation("abc", "abcdef")
    assert not _is_sql_truncation("a" * 100, "a" * 8000)


@pytest.mark.parametrize("keep", [0, 100, 7000])
def test_a_short_or_empty_sql_prefix_of_an_oversized_payload_fails_the_gate(
    staged_oversized, keep
) -> None:
    staged_oversized.sql.connection.execute(
        'UPDATE dbo."inventory_resource_observations_product_v1" '
        "SET provider_payload_json = substr(provider_payload_json, 1, ?)", (keep,),
    )
    staged_oversized.submit(staged_oversized.gate(GateMode.RECORD))
    result = json.loads((staged_oversized.results / "1.json").read_text())
    assert result["outcome"] == "failed" and result["failed_probe"].startswith("g1.content")


class _JumpClock:
    """Advances a tiny step per read and jumps once on demand (a slow query)."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 0.001
        return self.now


def _query_count(readers: Any) -> int:
    calls = []
    original = readers.sql.query

    def counting(sql: str, parameters: Any = (), **kwargs: Any) -> Any:
        calls.append(1)
        return original(sql, parameters, **kwargs)

    readers.sql.query = counting
    _run(readers, GateMode.RECORD, deadline_seconds=3600.0)
    readers.sql.query = original
    return len(calls)


def test_a_slow_final_query_cannot_record_a_pass_after_the_deadline(readers) -> None:
    total = _query_count(readers)
    clock = _JumpClock()
    original = readers.sql.query
    seen = []

    def slow_last(sql: str, parameters: Any = (), **kwargs: Any) -> Any:
        seen.append(1)
        rows = original(sql, parameters, **kwargs)
        if len(seen) == total:
            clock.now += 10_000.0  # the final probe's last query ran past the deadline
        return rows

    readers.sql.query = slow_last
    (Path(readers.product.root) / "generations" / readers.product.generation
     / "gate-results" / "1.json").unlink()
    (Path(readers.product.root) / "generations" / readers.product.generation
     / "gate-results" / "passed.json").unlink(missing_ok=True)
    gate, publisher = _gate(readers, GateMode.ENFORCE, deadline_seconds=60.0, monotonic=clock)
    with pytest.raises(ProductPublicationSafetyError, match="timeout|gate.complete"):
        gate(readers.product)
    result = publisher.result(readers.product.generation, "1.json")
    assert result["outcome"] == "timeout" and result["probes"][-1]["id"] == "gate.complete"
    assert not (Path(readers.product.root) / "generations" / readers.product.generation
                / "gate-results" / "passed.json").exists()


def test_a_lost_lease_after_the_last_probe_is_never_swallowed(readers) -> None:
    from storage.locking import LeaseLostError

    total_checks: list[int] = []
    _run(readers, assert_lock_held=lambda: total_checks.append(1))
    last = len(total_checks)
    calls: list[int] = []

    def held() -> None:
        calls.append(1)
        if len(calls) == last:  # the check that follows the final probe
            raise LeaseLostError("lost after the final probe")

    for name in ("1.json", "passed.json"):
        (Path(readers.product.root) / "generations" / readers.product.generation
         / "gate-results" / name).unlink(missing_ok=True)
    gate, _ = _gate(readers, GateMode.ENFORCE, assert_lock_held=held)
    with pytest.raises(LeaseLostError):
        gate(readers.product)
    assert not (Path(readers.product.root) / "generations" / readers.product.generation
                / "gate-results" / "passed.json").exists()


def test_the_pre_cas_budget_is_the_visibility_wait_plus_the_gate_deadline() -> None:
    from intelligence.inventory.combine import (
        _QUERY_ALLOWANCE_SECONDS,
        pre_cas_budget_seconds,
    )

    assert pre_cas_budget_seconds(1, 600.0) == _QUERY_ALLOWANCE_SECONDS + 600.0
    # 1 + 2 + 4 + 8 + 16 seconds of sleeps between six attempts.
    assert pre_cas_budget_seconds(6, 0.0) == 31 + 6 * _QUERY_ALLOWANCE_SECONDS
    # The documented worst case for 20 attempts: 451 s of sleeps.
    assert pre_cas_budget_seconds(20, 600.0) == 451 + 20 * _QUERY_ALLOWANCE_SECONDS + 600.0


def test_the_overall_pre_cas_budget_refuses_promotion_once_spent() -> None:
    from intelligence.inventory.combine import _PreCasBudget

    clock = _JumpClock()
    budget = _PreCasBudget(100.0, clock)
    budget.check()  # not started: nothing to refuse
    budget.start()
    budget.check()
    clock.now += 101.0
    with pytest.raises(ProductPublicationSafetyError, match="overall time budget"):
        budget.check()
    budget.start()  # a new publication attempt gets a fresh budget
    budget.check()


def test_forced_gate_rejection_drill_keeps_serving_and_reports_one_terminal_summary(
    staged, monkeypatch, capsys, tmp_path
) -> None:
    """End to end on a local store: the gate rejects pre-CAS, the job says so and fails."""
    from intelligence.inventory import publication_cli

    for name, value in (
        ("AIOPS_CONFIG_PATH", "/app/config.yaml"), ("AIOPS_FABRIC_CONFIG", "/app/fabric.yaml"),
        ("AIOPS_CONNECTION_HOME", "abfss://workspace/root"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", raising=False)
    output = tmp_path / "job-output"
    output.mkdir()
    monkeypatch.setattr(
        publication_cli.ConnectorConfig, "load",
        lambda _path: publication_cli.ConnectorConfig(output_dir=output, identity_source="inventory"),
    )
    # SQL drifts from the canonical rows: exactly what the forced-failure drill produces.
    staged.sql.connection.execute(
        'UPDATE dbo."inventory_resource_observations_product_v1" SET resource_name = resource_name || ?',
        ("x",),
    )
    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections",
        lambda *_a, **_k: staged.submit(staged.gate(GateMode.ENFORCE)),
    )
    monkeypatch.setattr(
        publication_cli, "run_domain_refresh_locked",
        lambda *_a, **_k: pytest.fail("a rejected candidate must not reach domain refresh"),
    )
    assert publication_cli.main() == 1

    out = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(out) == 1
    summary = json.loads(out[0])
    assert summary["outcome"] == "pre_cas_rejection" and summary["status"] == "failed"
    assert summary["probe"] == "g1.content.resource_observations"
    assert summary["generation"] == "second"
    assert "resource_name" not in out[0]
    # The previous generation is still the one the API's authority qualifies and would serve.
    authority = InventoryProductAuthority(staged.publisher.product_root)
    assert authority.read_pointer().pointer.active_generation == "first"
    assert authority.read_manifest("first") == staged.first_manifest
    # The rejected candidate stays staged and audited, with a failed (never passed) gate result.
    assert staged.publisher.read_manifest("second") == staged.candidate.manifest
    assert list((Path(staged.publisher.product_root) / "publication-audits").glob("promotion-*"))
    assert json.loads((staged.results / "1.json").read_text())["outcome"] == "failed"
    assert not (staged.results / "passed.json").exists()
    assert not (staged.results / f"passed.v{GATE_VERSION}.json").exists()
