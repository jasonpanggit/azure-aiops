"""Diagnostics expose stage timing, never exception contents or success on interruption."""

import asyncio
import logging
from types import FunctionType, SimpleNamespace

import pytest

from onboarding.inventory_coverage import InventoryCoverageError
from ontology_discovery import diagnostics


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("Patch snapshot tenant identity is required", "patch_snapshot_tenant_missing"),
        ("Patch snapshot tenant identity is ambiguous", "patch_snapshot_tenant_conflict"),
        ("PRIVATE_TOKEN", "unclassified"),
        ("Patch snapshot tenant identity is required PRIVATE_TOKEN", "unclassified"),
    ],
)
def test_failure_location_reports_mapper_without_contents(message, reason, caplog):
    def fail():
        raise ValueError(message)

    mapper = FunctionType(
        fail.__code__, {"__name__": "fabric.dataset_mapper", "__builtins__": __builtins__},
        closure=fail.__closure__,
    )
    with (
        caplog.at_level(logging.INFO),
        pytest.raises(ValueError),
        diagnostics.timed_stage(logging.getLogger("test.failure"), "source_inputs", "ODR-test"),
    ):
        mapper()
    assert "failure_module=fabric.dataset_mapper" in caplog.text
    assert "failure_function=fail" in caplog.text
    assert f"failure_reason={reason}" in caplog.text
    assert "PRIVATE_TOKEN" not in caplog.text
    assert message not in caplog.text
    assert "failure_line=0" not in caplog.text


def test_failure_location_does_not_stringify_arbitrary_exception():
    class Failure(Exception):
        def __str__(self):
            raise AssertionError("must not stringify provider exceptions")

    assert diagnostics.failure_location(Failure("PRIVATE_TOKEN"))["reason"] == "unclassified"
    assert diagnostics.failure_location(asyncio.CancelledError())["reason"] == "unclassified"


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (InventoryCoverageError("inventory_firewall_policy_unresolved"),
         "inventory_firewall_policy_unresolved"),
        (InventoryCoverageError("inventory_dns_link_unresolved"), "inventory_dns_link_unresolved"),
        (InventoryCoverageError("inventory_attack_path_graph_unproved"),
         "inventory_attack_path_graph_unproved"),
        (InventoryCoverageError("cost_coverage_incomplete"), "cost_coverage_incomplete"),
        (InventoryCoverageError("inventory_firewall_policy_unresolved PRIVATE_TOKEN"),
         "unclassified"),
        (InventoryCoverageError("PRIVATE_TOKEN"), "unclassified"),
        (RuntimeError("inventory_firewall_policy_unresolved"), "unclassified"),
    ],
)
def test_inventory_coverage_diagnostics_allow_only_fixed_reasons(failure, reason, caplog):
    with (
        caplog.at_level(logging.INFO),
        pytest.raises(type(failure)),
        diagnostics.timed_stage(logging.getLogger("test.inventory"), "source_inputs", "ODR-test"),
    ):
        raise failure
    assert f"failure_reason={reason}" in caplog.text
    assert "PRIVATE_TOKEN" not in caplog.text


@pytest.mark.parametrize("failure", [None, RuntimeError("PRIVATE_TOKEN"), asyncio.CancelledError("PRIVATE_TOKEN")])
def test_timed_stage_reports_outcome_and_preserves_exception(failure, caplog, monkeypatch):
    clock = iter([10.0, 10.125])
    monkeypatch.setattr(diagnostics, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    logger = logging.getLogger("test.ontology.diagnostics")
    with caplog.at_level(logging.INFO):
        if failure is None:
            with diagnostics.timed_stage(logger, "wave_provider", "ODR-test", pending_batches=16):
                pass
        else:
            with (
                pytest.raises(type(failure)) as raised,
                diagnostics.timed_stage(logger, "wave_provider", "ODR-test", pending_batches=16),
            ):
                raise failure
            assert raised.value is failure
    assert len(caplog.messages) == 2
    assert "event=start stage=wave_provider run_id=ODR-test" in caplog.messages[0]
    assert "elapsed_ms=125.0" in caplog.messages[1]
    assert ("event=complete" if failure is None else "event=interrupted") in caplog.messages[1]
    assert "PRIVATE_TOKEN" not in caplog.text
    if failure is not None:
        assert f"exception_type={type(failure).__name__}" in caplog.messages[1]
        assert "event=complete" not in caplog.text


def test_cli_enables_diagnostic_events_without_sdk_http_logs(monkeypatch, capsys):
    from ontology_discovery import cli

    names = ("ontology_discovery", "aiops.ontology_discovery")
    loggers = [logging.getLogger(name) for name in names]
    previous = [(logger.level, logger.handlers[:], logger.propagate) for logger in loggers]
    sdk_level = logging.getLogger("azure").getEffectiveLevel()

    class Runtime:
        async def run_once(self, **_kwargs):
            logging.getLogger("ontology_discovery.runtime").info("ontology_source_projected run_id=ODR-cli")
            return {"processed": 1}

        async def aclose(self):
            pass

    monkeypatch.setattr(cli, "build_production_runtime", lambda **_: Runtime())
    try:
        for logger in loggers:
            logger.handlers = []
        assert cli.main(["run-once", "--owner", "diagnostic-test"]) == 0
        captured = capsys.readouterr()
        assert '"processed": 1' in captured.out
        assert "ontology_source_projected run_id=ODR-cli" in captured.err
        assert logging.getLogger("azure").getEffectiveLevel() == sdk_level
        diagnostics.configure_diagnostics()
        assert all(len(logger.handlers) == 1 for logger in loggers)
    finally:
        for logger, (level, handlers, propagate) in zip(loggers, previous, strict=True):
            logger.setLevel(level)
            logger.handlers = handlers
            logger.propagate = propagate
