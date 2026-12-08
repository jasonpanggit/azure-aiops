from __future__ import annotations

import logging

import pytest

from api.failure_log import FailureLogger


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def failures(clock: _Clock) -> FailureLogger:
    return FailureLogger(interval_seconds=300, monotonic=clock)


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records]


def test_first_failure_logs_with_traceback_then_repeats_are_suppressed(
    failures: FailureLogger, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("test.failure_log")
    exc = OSError("onelake down")
    with caplog.at_level(logging.INFO, logger="test.failure_log"):
        assert failures.failure(logger, "refresh_failed", exc) is True
        for _ in range(50):
            assert failures.failure(logger, "refresh_failed", exc) is False
    assert _messages(caplog) == ["refresh_failed"]
    assert caplog.records[0].exc_info is not None


def test_summary_line_after_interval_reports_suppressed_count(
    failures: FailureLogger, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("test.failure_log")
    exc = OSError("onelake down")
    with caplog.at_level(logging.INFO, logger="test.failure_log"):
        failures.failure(logger, "refresh_failed", exc)
        for _ in range(7):
            failures.failure(logger, "refresh_failed", exc)
        clock.now += 301
        assert failures.failure(logger, "refresh_failed", exc) is True
    assert _messages(caplog)[-1] == (
        "refresh_failed (repeated 7 more times in the last 300s)"
    )


def test_different_exception_type_is_not_hidden_by_an_earlier_failure(
    failures: FailureLogger, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("test.failure_log")
    with caplog.at_level(logging.INFO, logger="test.failure_log"):
        failures.failure(logger, "refresh_failed", OSError("a"))
        assert failures.failure(logger, "refresh_failed", ValueError("b")) is True
    assert len(caplog.records) == 2


def test_fields_scope_the_signature_and_recovery(
    failures: FailureLogger, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("test.failure_log")
    exc = OSError("x")
    with caplog.at_level(logging.INFO, logger="test.failure_log"):
        failures.failure(logger, "provider_refresh_failed", exc, provider="a")
        failures.failure(logger, "provider_refresh_failed", exc, provider="b")
        # Provider a recovering must not reset provider b's throttle.
        assert failures.recovered(logger, "provider_refresh_failed", provider="a")
        assert failures.failure(logger, "provider_refresh_failed", exc, provider="b") is False
        assert failures.failure(logger, "provider_refresh_failed", exc, provider="a") is True
    messages = _messages(caplog)
    assert "provider_refresh_failed provider=a" in messages
    assert "provider_refresh_failed provider=b" in messages
    assert "provider_refresh_failed_recovered provider=a suppressed=0" in messages


def test_recovery_is_logged_once_with_the_suppressed_count(
    failures: FailureLogger, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("test.failure_log")
    exc = OSError("x")
    with caplog.at_level(logging.INFO, logger="test.failure_log"):
        failures.failure(logger, "refresh_failed", exc)
        failures.failure(logger, "refresh_failed", exc)
        failures.failure(logger, "refresh_failed", exc)
        assert failures.recovered(logger, "refresh_failed") is True
        assert failures.recovered(logger, "refresh_failed") is False
    assert _messages(caplog)[-1] == "refresh_failed_recovered suppressed=2"


def test_repeated_provider_refresh_failures_log_once(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api import failure_log, providers

    monkeypatch.setattr(failure_log, "FAILURES", FailureLogger())
    monkeypatch.setattr(providers, "FAILURES", failure_log.FAILURES)

    def boom() -> None:
        raise OSError("onelake unavailable")

    runtime = providers.ProviderRuntime(
        specs={
            "inventory": providers.ProviderSpec(
                loader=boom, configured=True, required=False
            )
        }
    )
    with caplog.at_level(logging.INFO, logger=providers.__name__):
        for _ in range(30):
            runtime.refresh(force=True)
    failed = [m for m in _messages(caplog) if m.startswith("provider_refresh_failed")]
    assert failed == ["provider_refresh_failed provider=inventory"]
