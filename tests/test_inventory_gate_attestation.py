"""The API serves a generation only on the publisher gate's attestation; it never reconciles."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_inventory_publisher_gate as gate_tests
import test_inventory_sql_routing as routing
from test_inventory_product_read_foundation import _attest
from test_inventory_sql_routing import SCOPE

from api import runtime as runtime_module
from intelligence.inventory.gate_attestation import (
    ATTESTATION_DOCUMENT,
    MIN_ATTESTED_GATE_VERSION,
)
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.product_reader import inventory_product_provider
from intelligence.inventory.publisher_gate import GATE_VERSION
from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

# Re-exported so pytest resolves the shared fixtures by name.
product = routing.product
readers = routing.readers


class _CountingAuthority(InventoryProductAuthority):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.attestation_reads = 0

    def read_gate_attestation(self, generation: str):
        self.attestation_reads += 1
        return super().read_gate_attestation(generation)


def _provider(readers: Any, *, clock: Any = None, **kwargs: Any) -> Any:
    authority = _CountingAuthority(readers.product.root)
    options = {} if clock is None else {"monotonic": lambda: clock.now}
    provider = inventory_product_provider(
        authority, readers.sql, source_root=readers.source_root,
        eol_review=readers.legacy.eol_review,
        mapping_repository=readers.legacy.mapping_repository, **options, **kwargs,
    )
    provider.authority = authority
    return provider


def _document(readers: Any) -> Path:
    return (
        Path(readers.product.root) / "generations" / readers.product.generation / ATTESTATION_DOCUMENT
    )


def _rewrite(readers: Any, **overrides: Any) -> None:
    _attest(Path(readers.product.root), readers.product.manifest, **overrides)


def test_the_gate_version_the_publisher_writes_satisfies_the_api_minimum() -> None:
    assert GATE_VERSION >= MIN_ATTESTED_GATE_VERSION == 2


def test_an_attested_generation_is_served(readers) -> None:
    assert _provider(readers)().list_resources(SCOPE, limit=5)["total"] > 0


def test_the_document_the_gate_writes_is_what_the_api_accepts(readers) -> None:
    _document(readers).unlink()
    assert gate_tests._run(readers)["outcome"] == "passed"
    assert _provider(readers)().list_resources(SCOPE, limit=5)["total"] > 0


@pytest.mark.parametrize("overrides", [
    {"product_hash": "0" * 64},
    {"generation": "some-other-generation"},
    {"gate_version": MIN_ATTESTED_GATE_VERSION - 1},
    {"gate_version": "2"},
    {"gate_version": True},
    {"outcome": "failed"},
    {"mode": "off"},
    {"mode": "shadow"},
    {"mode": None},
], ids=lambda value: ",".join(f"{k}={v}" for k, v in value.items()))
def test_a_missing_or_mismatched_attestation_fails_closed(readers, overrides) -> None:
    _rewrite(readers, **overrides)
    with pytest.raises(InventoryQueryUnavailableError, match="attestation is unavailable"):
        _provider(readers)()


@pytest.mark.parametrize("mode", ["record", "enforce"])
def test_record_and_enforce_attestations_are_served(readers, mode) -> None:
    _rewrite(readers, mode=mode)
    assert _provider(readers)().list_resources(SCOPE, limit=5)["total"] > 0


def test_a_generation_promoted_without_the_gate_never_serves(readers, caplog) -> None:
    """Rolling the pointer back to a pre-gate generation fails closed, never serves it."""
    _document(readers).unlink()
    provider = _provider(readers)
    with caplog.at_level(logging.WARNING), pytest.raises(
        InventoryQueryUnavailableError, match="attestation is unavailable"
    ):
        provider()
    assert f"inventory_generation_unattested generation={readers.product.generation}" in caplog.text
    # The SQL checks are never reached for an unattested generation.
    assert not readers.sql.calls


def test_an_attestation_missing_a_required_field_or_oversized_or_not_json_fails_closed(readers) -> None:
    for text in (
        json.dumps({"gate_version": GATE_VERSION}),
        "[]",
        "{not json",
        json.dumps({"padding": "x" * 20_000}),
    ):
        _document(readers).write_text(text, encoding="utf-8")
        with pytest.raises(InventoryQueryUnavailableError):
            _provider(readers)()


def test_a_failed_load_is_remembered_briefly_then_retried(readers) -> None:
    clock = SimpleNamespace(now=0.0)
    document = _document(readers).read_text(encoding="utf-8")
    _document(readers).unlink()
    provider = _provider(readers, clock=clock, failure_ttl_seconds=10.0)
    for _ in range(3):
        with pytest.raises(InventoryQueryUnavailableError):
            provider()
    assert provider.authority.attestation_reads == 1
    _document(readers).write_text(document, encoding="utf-8")
    clock.now = 9.0
    with pytest.raises(InventoryQueryUnavailableError):
        provider()  # still inside the failure TTL
    assert provider.authority.attestation_reads == 1
    clock.now = 10.5
    assert provider().list_resources(SCOPE, limit=5)["total"] > 0
    assert provider.authority.attestation_reads == 2


def test_a_not_yet_visible_generation_does_not_repeat_its_sql_checks_per_request(readers) -> None:
    clock = SimpleNamespace(now=0.0)
    table = readers.product.tables[4].physical_name
    readers.sql.connection.execute(f'DELETE FROM dbo."{table}"')  # SQL view lags the product
    provider = _provider(readers, clock=clock)
    with pytest.raises(InventoryQueryUnavailableError):
        provider()
    first = len(readers.sql.calls)
    assert 0 < first <= 6  # schema checks and at most one COUNT per table
    for _ in range(5):
        with pytest.raises(InventoryQueryUnavailableError):
            provider()
    assert len(readers.sql.calls) == first
    clock.now = 11.0
    with pytest.raises(InventoryQueryUnavailableError):
        provider()
    assert len(readers.sql.calls) > first  # retried after the TTL


def test_attestation_is_logged_once_per_generation(readers, caplog) -> None:
    provider = _provider(readers)
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            provider()
    attested = [
        r.getMessage() for r in caplog.records if "inventory_generation_attested" in r.getMessage()
    ]
    expected = (
        f"inventory_generation_attested generation={readers.product.generation} "
        f"gate_version={GATE_VERSION} mode=record"
    )
    assert attested == [expected]


def test_the_provider_never_reconciles(readers, monkeypatch) -> None:
    from intelligence.inventory import generation_reconcile

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the API reconciled a generation")

    monkeypatch.setattr(generation_reconcile, "reconcile_generation", forbidden)
    provider = _provider(readers)
    assert not hasattr(provider, "reconciler")
    provider().list_resources(SCOPE, limit=5)


@pytest.mark.parametrize("sql_configured", [True, False])
def test_only_a_non_sql_runtime_registers_the_in_memory_inventory_provider(
    monkeypatch, sql_configured
) -> None:
    monkeypatch.setattr(runtime_module, "_inventory_sql_configured", lambda: sql_configured)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the in-memory inventory service was loaded")

    monkeypatch.setattr(runtime_module, "_load_inventory_service", forbidden)
    providers = runtime_module._build_provider_runtime(object())
    assert ("inventory" in providers.specs) is (not sql_configured)
    assert providers.specs["inventory_read_port"].depends_on == (
        () if sql_configured else ("inventory",)
    )
    assert providers.get("inventory", optional=True) is None


def test_a_sql_runtime_builds_its_read_port_without_a_service(monkeypatch, tmp_path) -> None:
    from intelligence.inventory.service import InventoryService

    monkeypatch.setattr(runtime_module, "_inventory_sql_configured", lambda: True)
    monkeypatch.setattr(runtime_module, "_load_eol_review_service", lambda: object())
    monkeypatch.setattr(runtime_module, "aiops_home", lambda: tmp_path)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("an InventoryService was constructed in a SQL runtime")

    monkeypatch.setattr(InventoryService, "__init__", forbidden)
    port = runtime_module._load_inventory_read_port(None)
    assert type(port).__name__ == "SqlRoutedInventoryReadPort"


def _versioned(readers: Any, version: int = GATE_VERSION) -> Path:
    return _document(readers).with_name(f"passed.v{version}.json")


def _legacy_document_without_outcome(readers: Any, **overrides: Any) -> None:
    document = {
        "gate_version": 2, "generation": readers.product.generation,
        "product_hash": readers.product.manifest.product_hash, "mode": "record",
        "attempt": 1, "recorded_at": "2026-12-01T14:30:40+00:00", **overrides,
    }
    _document(readers).write_text(json.dumps(document), encoding="utf-8")


def test_a_version_two_document_without_an_outcome_is_the_accepted_legacy_form(readers) -> None:
    _legacy_document_without_outcome(readers)
    assert _provider(readers)().list_resources(SCOPE, limit=5)["total"] > 0


@pytest.mark.parametrize("version", [3, 4, 99])
def test_a_missing_outcome_is_never_accepted_for_another_gate_version(readers, version) -> None:
    _legacy_document_without_outcome(readers, gate_version=version)
    with pytest.raises(InventoryQueryUnavailableError, match="attestation is unavailable"):
        _provider(readers)()


def test_an_explicit_null_outcome_is_not_the_legacy_form(readers) -> None:
    _legacy_document_without_outcome(readers, outcome=None)
    with pytest.raises(InventoryQueryUnavailableError, match="attestation is unavailable"):
        _provider(readers)()


def test_the_versioned_marker_is_served_when_the_legacy_one_is_inadmissible(readers) -> None:
    _rewrite(readers, gate_version=MIN_ATTESTED_GATE_VERSION - 1)
    _versioned(readers).write_text(
        json.dumps({
            "gate_version": GATE_VERSION, "generation": readers.product.generation,
            "outcome": "passed", "product_hash": readers.product.manifest.product_hash,
            "mode": "enforce", "attempt": 2, "recorded_at": "2026-12-01T14:30:40+00:00",
        }), encoding="utf-8",
    )
    assert _provider(readers)().list_resources(SCOPE, limit=5)["total"] > 0


def test_an_inadmissible_versioned_marker_does_not_hide_a_valid_legacy_one(readers) -> None:
    _versioned(readers).write_text(
        json.dumps({"gate_version": GATE_VERSION, "generation": "other", "outcome": "passed"}),
        encoding="utf-8",
    )
    assert _provider(readers)().list_resources(SCOPE, limit=5)["total"] > 0


def test_a_marker_for_a_future_gate_version_is_never_read(readers) -> None:
    _document(readers).unlink()
    _versioned(readers, 3).write_text(
        json.dumps({
            "gate_version": 3, "generation": readers.product.generation, "outcome": "passed",
            "product_hash": readers.product.manifest.product_hash, "mode": "enforce",
        }), encoding="utf-8",
    )
    with pytest.raises(InventoryQueryUnavailableError, match="attestation is unavailable"):
        _provider(readers)()
