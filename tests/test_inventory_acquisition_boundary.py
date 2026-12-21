from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from threading import Event

from intelligence.inventory.sources.arg import inventory_os_specs
from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
)
from onboarding.discovery_source import AzureResourceGraphSource


def test_inventory_query_batch_timeout_returns_typed_failures(monkeypatch) -> None:
    release = Event()
    entered = Event()

    class SlowArg:
        def query(self, _spec, _scope):
            entered.set()
            release.wait()
            return []

    def await_started(futures, timeout):
        assert entered.wait(timeout=2), "provider did not start"
        return as_completed(futures, timeout=timeout)

    monkeypatch.setattr("onboarding.discovery_source.as_completed", await_started)
    source = AzureResourceGraphSource(
        mcp=None,
        arg=SlowArg(),
        connection_id="conn-a",
        discovery_timeout_seconds=0.01,
    )
    specs = inventory_os_specs()
    executor = ThreadPoolExecutor(max_workers=1)
    result = executor.submit(source.fetch, specs, ["sub-a"])
    try:
        assert entered.wait(timeout=2), "provider did not start"
        outcomes = result.result(timeout=2)
    finally:
        release.set()
        wait([result], timeout=3)
        executor.shutdown(wait=False)

    assert set(outcomes) == {spec.name for spec in specs}
    for spec in specs:
        outcome = outcomes[spec.name]
        assert isinstance(outcome, AcquisitionFailure)
        assert outcome.error_code is AcquisitionFailureCode.PROVIDER_TIMEOUT
        assert outcome.source_family == spec.name
