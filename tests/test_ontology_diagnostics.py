"""The CLI's opt-in timings do not expose runtime or exception contents."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from ontology_discovery import cli, diagnostics


@pytest.mark.parametrize("enabled", [False, True])
def test_cli_timing_is_opt_in_and_does_not_change_runtime_or_logging(
    enabled, monkeypatch, capsys
):
    calls = []

    class Runtime:
        async def run_once(self, *, limit):
            calls.append(("run", limit))
            return {"processed": 1}

        async def aclose(self):
            calls.append(("close",))

    def build(*, owner):
        calls.append(("build", owner))
        return Runtime()

    monkeypatch.setattr(cli, "build_production_runtime", build)
    clock = iter([1.0, 1.125, 2.0, 2.250, 3.0, 3.500])
    monkeypatch.setattr(diagnostics, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    loggers = [logging.getLogger(name) for name in ("azure", "aiops.ontology_discovery")]
    original = [(logger.level, logger.propagate, logger.handlers[:]) for logger in loggers]
    args = ["run-once", "--owner", "PRIVATE_OWNER"]
    if enabled:
        args.append("--diagnostics")

    assert cli.main(args) == 0
    captured = capsys.readouterr()
    assert calls == [("build", "PRIVATE_OWNER"), ("run", 1), ("close",)]
    assert captured.out == '{"processed": 1}\n'
    assert [(logger.level, logger.propagate, logger.handlers[:]) for logger in loggers] == original
    if not enabled:
        assert captured.err == ""
    else:
        assert captured.err.splitlines() == [
            "ontology_stage event=start stage=initialize",
            "ontology_stage event=complete stage=initialize elapsed_ms=125.0",
            "ontology_stage event=start stage=run",
            "ontology_stage event=complete stage=run elapsed_ms=250.0",
            "ontology_stage event=start stage=close",
            "ontology_stage event=complete stage=close elapsed_ms=500.0",
        ]
        assert "PRIVATE_OWNER" not in captured.err


@pytest.mark.parametrize("stage", ["initialize", "run", "close"])
@pytest.mark.parametrize("failure_type", [RuntimeError, asyncio.CancelledError])
def test_cli_interruption_preserves_failure_and_does_not_log_its_content(
    stage, failure_type, monkeypatch, capsys
):
    failure = failure_type("PRIVATE_EXCEPTION")
    calls = []

    class Runtime:
        async def run_once(self, *, limit):
            calls.append("run")
            if stage == "run":
                raise failure
            return {"processed": 1}

        async def aclose(self):
            calls.append("close")
            if stage == "close":
                raise failure

    def build(*, owner):
        calls.append("build")
        if stage == "initialize":
            raise failure
        return Runtime()

    monkeypatch.setattr(cli, "build_production_runtime", build)
    with pytest.raises(failure_type) as caught:
        cli.main(["run-once", "--owner", "PRIVATE_OWNER", "--diagnostics"])

    assert caught.value is failure
    assert calls == (["build"] if stage == "initialize" else ["build", "run", "close"])
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"event=interrupted stage={stage} " in captured.err
    assert f"event=complete stage={stage} " not in captured.err
    assert "PRIVATE_EXCEPTION" not in captured.err
    assert "PRIVATE_OWNER" not in captured.err


def test_schema_command_does_not_activate_run_diagnostics(monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_schema_import", lambda _args: {"status": "imported"})
    assert cli.main(["schema-proposal-import", "--diagnostics"]) == 0
    captured = capsys.readouterr()
    assert captured.out == '{"status": "imported"}\n'
    assert captured.err == ""
