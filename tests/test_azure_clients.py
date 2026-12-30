from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from io import BytesIO
from time import monotonic
from types import SimpleNamespace

import httpx
import pytest
import requests
from azure.core.exceptions import ClientAuthenticationError
from azure.core.pipeline.transport import RequestsTransport
from azure.identity import ClientSecretCredential
from test_service import FIXTURE, FakeSource
from urllib3.response import HTTPResponse

from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
    AcquisitionSuccess,
    safe_error_summary,
)
from onboarding import discovery_source, query_catalog, runtime
from onboarding.azure_clients import (
    AzureCliArgClient,
    AzureCostManagementClient,
    AzureMcpClient,
    AzureMonitorMetricsClient,
    AzureResourceGraphClient,
    CommandResult,
)
from onboarding.config import ConnectorConfig
from onboarding.ingestion_service import IngestionService
from onboarding.paths import connection_dataset_root
from onboarding.query_catalog import QuerySpec
from ontology.subscription_connection import SubscriptionConnection
from storage.locking import RunLock

_MONITOR_SUB = "00000000-0000-4000-8000-000000000001"
_MONITOR_TENANT = "00000000-0000-4000-8000-000000000002"
_MONITOR_ROOT = (
    f"/subscriptions/{_MONITOR_SUB}/resourcegroups/example-rg"
    "/providers/microsoft.compute/virtualmachines/example-vm"
)
_MONITOR_UNTIL = datetime(2026, 12, 22, 12, tzinfo=UTC)
_MONITOR_SINCE = _MONITOR_UNTIL - timedelta(hours=24)
_MONITOR_ID = f"/subscriptions/{_MONITOR_SUB}/providers/Microsoft.AlertsManagement/alerts/Example"
_MONITOR_QUERY = (
    "AlertsManagementResources "
    "| where type =~ 'microsoft.alertsmanagement/alerts' "
    "| extend essentials=properties.essentials "
    f"| where tostring(essentials.targetResource) =~ '{_MONITOR_ROOT}' "
    "| where todatetime(essentials.startDateTime) >= datetime(2026-12-21T12:00:00Z) "
    "and todatetime(essentials.startDateTime) <= datetime(2026-12-22T12:00:00Z) "
    "| project id, type, tenantId, subscriptionId, properties=bag_pack('essentials', "
    "bag_pack('targetResource', tostring(essentials.targetResource), "
    "'targetResourceId', tostring(essentials.targetResourceId), "
    "'startDateTime', tostring(essentials.startDateTime), "
    "'alertState', iff(tostring(essentials.alertState) in~ ('New','Acknowledged','Closed'), "
    "tostring(essentials.alertState), ''), "
    "'severity', iff(tostring(essentials.severity) in~ ('Sev0','Sev1','Sev2','Sev3','Sev4'), "
    "tostring(essentials.severity), ''))) | order by id asc | take 21"
)


def _monitor_spec():
    # Before the catalog is introduced, exercise the current source behavior
    # on the very same reserved query, rather than fail at test collection.
    builder = getattr(query_catalog, "monitor_alert_lineage_query", None)
    if builder is not None:
        return builder(_MONITOR_ROOT, _MONITOR_SINCE, _MONITOR_UNTIL)
    return QuerySpec(
        "monitor_alert_lineage", "AlertsManagementResources", _MONITOR_QUERY, False,
        version="arg-monitor-alert-lineage-v1", source_family="monitor_alert_lineage",
    )


def _monitor_page(rows):
    return {"data": rows, "count": len(rows), "totalRecords": len(rows), "resultTruncated": "false"}


def _acquire_monitor(source, spec=None, scope=None):
    spec = _monitor_spec() if spec is None else spec
    scope = [_MONITOR_SUB] if scope is None else scope
    binding = source.monitor_lineage_binding
    if binding is None:
        return source.fetch([spec], scope)[spec.name]
    with RunLock(binding.root) as lock:
        permit = query_catalog.MonitorLineageSendPermit(
            binding=binding, spec=_monitor_spec(), run_id="fixture-run",
            deadline=monotonic() + 10, assert_lease_held=lock.assert_held,
        )
        return source.fetch([spec], scope, monitor_permit=permit)[spec.name]


@pytest.fixture
def monitor_single_page_harness(tmp_path, monkeypatch):
    connection = SubscriptionConnection("example-monitor", "Example", _MONITOR_TENANT, _MONITOR_SUB)
    config = ConnectorConfig(tmp_path, cost_management_enabled=False)
    token_calls = []
    requests = []

    def prohibited(*args, **kwargs):
        pytest.fail("A non-fixture provider path was used")

    monkeypatch.setattr(httpx, "request", prohibited)
    monkeypatch.setattr(runtime, "build_connection_logs_client", lambda *_: None)

    class FixtureCredential:
        def get_token(self, scope):
            token_calls.append(scope)
            return SimpleNamespace(token="fixture-monitor-token")

    monkeypatch.setattr(runtime, "build_connection_credential", lambda *_: FixtureCredential())

    def build(reply, *, route="configured"):
        def requester(method, url, **kwargs):
            requests.append((method, url, kwargs))
            if len(requests) > 1:
                raise httpx.TransportError("fixture-repeat")
            return reply()

        if route == "remote":
            # Keep all storage/reconciliation ports local while exercising the
            # factory branch whose configuration would otherwise use a URI.
            scoped = replace(config, output_dir="abfss://example@onelake.dfs.fabric.microsoft.com/root")
            original = runtime.build_connection_ingestion
            registry = runtime.ConnectionRegistry
            service_factory = runtime.SubscriptionOnboardingService
            monkeypatch.setattr(runtime, "ConnectionRegistry", lambda _: registry(tmp_path))
            monkeypatch.setattr(
                runtime, "SubscriptionOnboardingService",
                lambda _root, **kwargs: service_factory(tmp_path, **kwargs),
            )

            def no_remote_store(runtime_config, conn, resolver, **options):
                source = original(config, conn, resolver, **options).source
                return SimpleNamespace(source=source)

            monkeypatch.setattr(runtime, "build_connection_ingestion", no_remote_store)
        else:
            scoped = config
        if route in {"unbound", "partitioned"}:
            ingestion = runtime.build_connection_ingestion(
                scoped, connection, retirement_safe_partitioning=route == "partitioned"
            )
        else:
            service = runtime.build_onboarding_service(scoped, resolver=SimpleNamespace())
            ingestion = service.sync_coordinator.ingestion_factory(connection)
        source = ingestion.source
        assert type(source.arg) is AzureResourceGraphClient
        source.arg.requester = requester
        source.arg.retry_sleep = lambda _: None
        if route == "cli":
            runner = FakeRunner([CommandResult(0, json.dumps(_monitor_page([])), "")])
            source.arg = AzureCliArgClient(runner)
        if route == "custom":
            def legacy_query(*args):
                requests.append(("legacy", "", {}))
                return []
            source.arg = SimpleNamespace(query=legacy_query)
        return source

    def assert_send(count):
        assert len(requests) == count
        assert token_calls == ["https://management.azure.com/.default"] * count
        for method, url, args in requests:
            assert (method, url) == (
                "POST", "https://management.azure.com/providers/Microsoft.ResourceGraph/resources",
            )
            assert args["params"] == {"api-version": AzureResourceGraphClient.api_version}
            assert args["headers"] == {
                "Authorization": "Bearer fixture-monitor-token", "Content-Type": "application/json",
            }
            assert args["json"] == {
                "subscriptions": [_MONITOR_SUB], "query": _MONITOR_QUERY, "options": {"$top": 21},
            }

    return build, assert_send, config


def test_monitor_single_page_catalog_binding():
    spec = _monitor_spec()
    assert type(spec).__name__ == "MonitorAlertLineageSpec"
    assert (spec.resource_id, spec.since, spec.until) == (_MONITOR_ROOT, _MONITOR_SINCE, _MONITOR_UNTIL)
    assert spec.query == _MONITOR_QUERY
    builder = query_catalog.monitor_alert_lineage_query
    for since, root in (
        (_MONITOR_SINCE.replace(tzinfo=None), _MONITOR_ROOT),
        (_MONITOR_SINCE - timedelta(seconds=1), _MONITOR_ROOT),
        (_MONITOR_SINCE, _MONITOR_ROOT + "/"),
    ):
        with pytest.raises(ValueError):
            builder(root, since, _MONITOR_UNTIL)


@pytest.mark.parametrize("positive", [True, False], ids=["exact-request", "verified-empty"])
def test_monitor_single_page_wired_acquisition(monitor_single_page_harness, positive):
    build, assert_send, config = monitor_single_page_harness
    row = {
        "id": _MONITOR_ID, "type": "microsoft.alertsmanagement/alerts",
        "tenantId": _MONITOR_TENANT, "subscriptionId": _MONITOR_SUB,
        "properties": {"essentials": {
            "targetResource": _MONITOR_ROOT, "startDateTime": "2026-12-22T11:00:00Z",
            "severity": "Sev2", "alertState": "New",
        }},
    }
    source = build(lambda: httpx.Response(200, json=_monitor_page([row] if positive else [])))
    result = _acquire_monitor(source)
    assert isinstance(result, AcquisitionSuccess)
    assert result.rows == ((row,) if positive else ())
    assert result.scope == (_MONITOR_SUB,) and result.connection_id == "example-monitor"
    assert result.query_name == result.source_family == "monitor_alert_lineage"
    paging = result.paging
    assert (paging.pages_fetched, paging.max_pages, paging.page_size, paging.row_count) == (
        1, 1, 21, int(positive),
    )
    assert paging.complete and paging.provider_verified and not paging.provider_count_conflict
    assert str(source.monitor_lineage_binding.root) == connection_dataset_root(
        config.output_dir, result.connection_id,
    )
    assert_send(1)


@pytest.mark.parametrize(("payload", "expected"), [
    ({**_monitor_page([]), "$skipToken": "fixture-next"}, "paging_incomplete"),
    ({**_monitor_page([]), "skipToken": ""}, "paging_incomplete"),
    ({**_monitor_page([]), "resultTruncated": "true"}, "paging_incomplete"),
    ({**_monitor_page([]), "result_truncated": True}, "malformed_response"),
    ({"data": [], "resultTruncated": False}, "malformed_response"),
    ({"data": [], "count": 0, "totalRecords": 0}, "malformed_response"),
    ({**_monitor_page([]), "count": True}, "malformed_response"),
    ({**_monitor_page([]), "count": 1}, "malformed_response"),
    ({**_monitor_page([]), "totalRecords": 1}, "malformed_response"),
    ({**_monitor_page([]), "total_records": 1}, "malformed_response"),
    (_monitor_page([{"id": f"example-{i}"} for i in range(21)]), "paging_incomplete"),
    (_monitor_page([None]), "malformed_response"),
    ([], "malformed_response"),
], ids=[
    "continuation", "empty-alias", "truncation", "truncation-conflict", "missing-count",
    "missing-truncation", "bool-count", "page-count-conflict", "total-conflict", "alias-conflict",
    "sentinel-overflow", "non-object-row", "unstructured-page",
])
def test_monitor_single_page_incomplete_reply(monitor_single_page_harness, payload, expected):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: httpx.Response(200, json=payload))
    result = _acquire_monitor(source)
    assert isinstance(result, AcquisitionFailure)
    assert result.error_code == expected
    assert not hasattr(result, "rows")
    assert_send(1)


@pytest.mark.parametrize("reply", [
    httpx.Response(206, json=_monitor_page([])),
    httpx.Response(200, content=b'{"data":[],"count":0,"count":0,"totalRecords":0,"resultTruncated":false}'),
], ids=["partial-status", "duplicate-page-member"])
def test_monitor_single_page_requires_unambiguous_completed_response(monitor_single_page_harness, reply):
    build, assert_send, _ = monitor_single_page_harness
    result = _acquire_monitor(build(lambda: reply))
    assert isinstance(result, AcquisitionFailure)
    assert not hasattr(result, "rows")
    assert_send(1)


@pytest.mark.parametrize(("fault", "expected"), [
    (403, "authorization_failed"), (429, "provider_unavailable"), (503, "provider_unavailable"),
    ("transport", "provider_unavailable"), ("timeout", "provider_timeout"),
    ("decode", "malformed_response"),
])
def test_monitor_single_page_private_failure_diagnostics(
    monitor_single_page_harness, caplog, fault, expected,
):
    build, assert_send, _ = monitor_single_page_harness
    marker = "benign-fixture-detail"

    def reply():
        if fault == "transport":
            raise httpx.ConnectError(marker)
        if fault == "timeout":
            raise httpx.ReadTimeout(marker)
        return httpx.Response(200 if fault == "decode" else fault, text=marker)

    source = build(reply)
    result = _acquire_monitor(source)
    assert isinstance(result, AcquisitionFailure)
    assert result.error_code == expected
    assert result.error_summary == safe_error_summary(AcquisitionFailureCode(expected))
    records = [record for record in caplog.records if record.name == "onboarding.discovery_source"]
    assert len(records) == 1
    assert records[0].exc_info is None and records[0].args == (expected,)
    assert records[0].getMessage() == f"Private Monitor acquisition unavailable: {expected}"
    for protected in (marker, "fixture-monitor-token", _MONITOR_ROOT, "management.azure.com"):
        assert protected not in caplog.text
    assert_send(1)


@pytest.mark.parametrize("invalid", [
    "query", "projection", "limit", "window", "group-skip", "empty-scope",
    "extra-scope", "foreign-scope", "name-only", "family-only", "version-only",
])
def test_monitor_single_page_request_refusal(monitor_single_page_harness, invalid):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: httpx.Response(200, json=_monitor_page([])))
    spec, scope = _monitor_spec(), [_MONITOR_SUB]
    match invalid:
        case "query":
            spec = replace(spec, query="AlertsManagementResources")
        case "projection":
            spec = replace(spec, query=spec.query.replace("project id", "project properties, id"))
        case "limit":
            spec = replace(spec, query=spec.query.replace("take 21", "take 22"))
        case "window":
            if hasattr(spec, "until"):
                spec = replace(spec, until=spec.until + timedelta(seconds=1))
            else:
                spec = replace(spec, query=spec.query.replace("22T12", "22T13"))
        case "group-skip":
            spec = replace(spec, scope="management_groups")
        case "empty-scope":
            scope = []
        case "extra-scope":
            scope = [_MONITOR_SUB, _MONITOR_SUB]
        case "foreign-scope":
            scope = [_MONITOR_TENANT]
        case "name-only":
            spec = QuerySpec(spec.name, spec.table, spec.query, False)
        case "family-only":
            spec = QuerySpec("other", spec.table, spec.query, False, source_family=spec.source_family)
        case "version-only":
            spec = QuerySpec("other", spec.table, spec.query, False, version=spec.version)
    result = _acquire_monitor(source, spec, scope)
    assert isinstance(result, AcquisitionFailure)
    assert_send(0)


@pytest.mark.parametrize("route", ["unbound", "partitioned", "cli", "custom", "remote"])
def test_monitor_single_page_routing_refusal(monitor_single_page_harness, route):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: httpx.Response(200, json=_monitor_page([])), route=route)
    result = _acquire_monitor(source)
    assert isinstance(result, AcquisitionFailure)
    assert_send(0)
    if route == "cli":
        assert source.arg.runner.commands == []


def test_monitor_single_page_configured_source_without_publisher_permit(monitor_single_page_harness):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: pytest.fail("No private request is authorized"))
    assert isinstance(source.fetch([_monitor_spec()], [_MONITOR_SUB])["monitor_alert_lineage"], AcquisitionFailure)
    assert_send(0)


def test_monitor_single_page_transport_logs_stay_private(monitor_single_page_harness, monkeypatch, caplog):
    build, _, _ = monitor_single_page_harness
    source = build(lambda: pytest.fail("Use the fixture-backed default request"))
    from httpx import _api

    requests = []
    client_type = httpx.Client

    def reply(request):
        requests.append(request)
        logging.getLogger("httpcore.connection").debug("benign-transport-marker")
        return httpx.Response(503, json={"fixture": "unavailable"})

    monkeypatch.setattr(_api, "Client", lambda **options: client_type(
        transport=httpx.MockTransport(reply), **options,
    ))
    source.arg.requester = _api.request
    with caplog.at_level(logging.DEBUG):
        fail = _acquire_monitor(source)
        assert isinstance(fail, AcquisitionFailure)
        assert fail.error_code == AcquisitionFailureCode.PROVIDER_UNAVAILABLE
        assert len(requests) == 1
        assert not any(record.name in {"httpx", "httpcore.connection"} for record in caplog.records)
        _api.request("GET", "https://example.invalid/ordinary-fixture")
        assert "ordinary-fixture" in caplog.text
        assert "benign-transport-marker" in caplog.text


@pytest.mark.parametrize("json_error", [True, False], ids=["identity-error", "msal-non-json"])
def test_monitor_single_page_credentials_log_only_safe_failure(monitor_single_page_harness, caplog, json_error):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: pytest.fail("No ARG request is authorized without a token"))
    marker = "benign-auth-fixture-detail"
    authority = f"https://login.microsoftonline.com/{_MONITOR_TENANT}"
    token_url = f"{authority}/oauth2/v2.0/token"
    tokens = []

    class FixtureSession(requests.Session):
        def request(self, method, url, **kwargs):
            response = requests.Response()
            response.url = url
            if (method, url) == ("GET", f"{authority}/v2.0/.well-known/openid-configuration"):
                response.status_code = 200
                response.headers["Content-Type"] = "application/json"
                body = json.dumps({
                    "issuer": f"{authority}/v2.0", "token_endpoint": token_url,
                    "authorization_endpoint": f"{authority}/oauth2/v2.0/authorize",
                }).encode()
            elif (method, url) == ("POST", token_url):
                tokens.append(url)
                response.status_code = 400
                response.headers["Content-Type"] = "application/json" if json_error else "text/plain"
                body = (
                    json.dumps({"error": "invalid_client", "error_description": marker}) if json_error else marker
                ).encode()
            else:
                pytest.fail("An unexpected credential endpoint was used")
            response.raw = HTTPResponse(body=BytesIO(body), headers=response.headers, preload_content=False)
            return response

    transport = RequestsTransport(session=FixtureSession())
    with ClientSecretCredential(
        _MONITOR_TENANT, _MONITOR_SUB, "fixture-not-a-secret", transport=transport,
        disable_instance_discovery=True, retry_total=0,
    ) as credential, caplog.at_level(logging.DEBUG):
        source.arg.credential = credential
        result = _acquire_monitor(source)
        assert isinstance(result, AcquisitionFailure)
        assert result.error_code == AcquisitionFailureCode.AUTHORIZATION_FAILED
        assert tokens == [token_url]
        assert marker not in caplog.text
        assert not any(record.exc_info for record in caplog.records)
        caplog.clear()
        with pytest.raises(ClientAuthenticationError):
            credential.get_token("https://management.azure.com/.default")
        assert marker in caplog.text
    assert_send(0)


def test_monitor_single_page_unexpected_failure_has_distinct_private_reason(monitor_single_page_harness, caplog):
    build, assert_send, _ = monitor_single_page_harness

    def fail():
        raise ValueError("benign-unexpected-marker")

    result = _acquire_monitor(build(fail))
    assert isinstance(result, AcquisitionFailure)
    assert result.reason == "unexpected_private_failure"
    assert result.error_summary == safe_error_summary(AcquisitionFailureCode.PROVIDER_UNAVAILABLE)
    assert "unexpected_private_failure" in caplog.text and "benign-unexpected-marker" not in caplog.text
    assert_send(1)


@pytest.mark.parametrize(("lost", "expected"), [
    ("lease", AcquisitionFailureCode.AUTHORIZATION_FAILED),
    ("deadline", AcquisitionFailureCode.PROVIDER_TIMEOUT),
    ("revoked", AcquisitionFailureCode.PROVIDER_TIMEOUT),
])
def test_monitor_single_page_requires_active_permit_after_getting_token(
    monitor_single_page_harness, monkeypatch, lost, expected,
):
    build, _, _ = monitor_single_page_harness
    source = build(lambda: pytest.fail("No private request is authorized"))
    binding = source.monitor_lineage_binding
    local_clock = [0.0]
    monkeypatch.setattr(query_catalog, "monotonic", lambda: local_clock[0])

    def credential(*_):
        if lost == "lease":
            lock.__exit__(None, None, None)
        elif lost == "deadline":
            local_clock[0] = 10.0
        else:
            permit.revoke()
        return "benign-fixture-token"

    monkeypatch.setattr(source.arg, "_access_token", credential)
    lock = RunLock(binding.root)
    lock.__enter__()
    try:
        permit = query_catalog.MonitorLineageSendPermit(binding, _monitor_spec(), "fixture-run", 10.0, lock.assert_held)
        result = source.fetch([_monitor_spec()], [_MONITOR_SUB], monitor_permit=permit)["monitor_alert_lineage"]
        assert isinstance(result, AcquisitionFailure)
        assert result.error_code == expected
    finally:
        if lost != "lease":
            lock.__exit__(None, None, None)


def test_monitor_single_page_permit_cannot_be_reused(monitor_single_page_harness):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: httpx.Response(200, json=_monitor_page([])))
    binding, spec = source.monitor_lineage_binding, _monitor_spec()
    with RunLock(binding.root) as lock:
        permit = query_catalog.MonitorLineageSendPermit(binding, spec, "fixture-run", monotonic() + 10, lock.assert_held)
        assert isinstance(source.fetch([spec], [_MONITOR_SUB], monitor_permit=permit)[spec.name], AcquisitionSuccess)
        assert isinstance(source.fetch([spec], [_MONITOR_SUB], monitor_permit=permit)[spec.name], AcquisitionFailure)
    assert_send(1)


def test_monitor_single_page_discards_response_past_permit_deadline(monitor_single_page_harness, monkeypatch):
    build, assert_send, _ = monitor_single_page_harness
    local_clock = [0.0]
    monkeypatch.setattr(query_catalog, "monotonic", lambda: local_clock[0])

    def reply():
        local_clock[0] = 10.0
        return httpx.Response(200, json=_monitor_page([]))

    source = build(reply)
    binding, spec = source.monitor_lineage_binding, _monitor_spec()
    with RunLock(binding.root) as lock:
        permit = query_catalog.MonitorLineageSendPermit(binding, spec, "fixture-run", 10.0, lock.assert_held)
        outcome = source.fetch([spec], [_MONITOR_SUB], monitor_permit=permit)[spec.name]
    assert isinstance(outcome, AcquisitionFailure)
    assert outcome.error_code == AcquisitionFailureCode.PROVIDER_TIMEOUT
    assert_send(1)


@pytest.mark.parametrize(("expired", "expected"), [
    ("deadline", AcquisitionFailureCode.PROVIDER_TIMEOUT),
    ("revoked", AcquisitionFailureCode.PROVIDER_TIMEOUT),
    ("lease", AcquisitionFailureCode.AUTHORIZATION_FAILED),
])
def test_monitor_single_page_rechecks_permit_at_result_acceptance(monitor_single_page_harness, monkeypatch, expired, expected):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: httpx.Response(200, json=_monitor_page([])))
    binding, spec = source.monitor_lineage_binding, _monitor_spec()
    local_clock = [0.0]
    monkeypatch.setattr(query_catalog, "monotonic", lambda: local_clock[0])
    observations = iter((False, True))
    lease_current = True

    def assert_lease():
        if not lease_current:
            raise PermissionError("fixture lease expired")

    def observed_at():
        nonlocal lease_current
        if next(observations):
            if expired == "deadline":
                local_clock[0] = 10.0
            elif expired == "revoked":
                permit.revoke()
            else:
                lease_current = False
        return _MONITOR_UNTIL

    source.clock = observed_at
    permit = query_catalog.MonitorLineageSendPermit(binding, spec, "fixture-run", 10.0, assert_lease)
    outcome = source.fetch([spec], [_MONITOR_SUB], monitor_permit=permit)[spec.name]
    assert isinstance(outcome, AcquisitionFailure)
    assert outcome.error_code == expected
    assert not hasattr(outcome, "rows")
    assert_send(1)


def test_monitor_single_page_wait_uses_only_remaining_permit_budget(monitor_single_page_harness, monkeypatch):
    build, assert_send, _ = monitor_single_page_harness
    source = build(lambda: httpx.Response(200, json=_monitor_page([])))
    binding, spec = source.monitor_lineage_binding, _monitor_spec()
    monkeypatch.setattr(query_catalog, "monotonic", lambda: 4.0)
    actual_wait = discovery_source.as_completed
    timeouts = []

    def wait(futures, *, timeout):
        timeouts.append(timeout)
        return actual_wait(futures, timeout=timeout)

    monkeypatch.setattr(discovery_source, "as_completed", wait)
    with RunLock(binding.root) as lock:
        permit = query_catalog.MonitorLineageSendPermit(binding, spec, "fixture-run", 10.0, lock.assert_held)
        outcome = source.fetch([spec], [_MONITOR_SUB], monitor_permit=permit)[spec.name]
    assert isinstance(outcome, AcquisitionSuccess)
    assert timeouts == [6.0]
    assert_send(1)


@dataclass
class FakeRunner:
    responses: list[CommandResult]

    def __post_init__(self) -> None:
        self.commands: list[list[str]] = []

    def run(self, command: list[str], timeout: int) -> CommandResult:
        self.commands.append(command)
        return self.responses.pop(0)


def test_azure_mcp_lists_subscriptions_using_pinned_package() -> None:
    payload = {"status": 200, "results": [{"subscriptionId": "sub-1", "tenantId": "tenant-1"}]}
    runner = FakeRunner([CommandResult(0, json.dumps(payload), "")])
    client = AzureMcpClient(
        runner=runner,
        command_prefix=("npx", "-y", "@azure/mcp@3.0.0-beta.35"),
    )

    subscriptions = client.list_subscriptions()

    assert subscriptions == payload["results"]
    assert runner.commands[0][:4] == ["npx", "-y", "@azure/mcp@3.0.0-beta.35", "subscription"]
    assert runner.commands[0][4:] == ["list"]


def test_azure_mcp_defaults_to_preinstalled_executable() -> None:
    payload = {"status": 200, "results": {"subscriptions": []}}
    runner = FakeRunner([CommandResult(0, json.dumps(payload), "")])

    AzureMcpClient(runner=runner).list_subscriptions()

    assert runner.commands[0] == ["azmcp", "subscription", "list"]


def test_azure_mcp_accepts_nested_subscription_payload() -> None:
    payload = {
        "status": 200,
        "results": {"subscriptions": [{"subscriptionId": "sub-1", "tenantId": "tenant-1"}]},
    }
    runner = FakeRunner([CommandResult(0, json.dumps(payload), "")])

    subscriptions = AzureMcpClient(runner=runner).list_subscriptions()

    assert subscriptions == payload["results"]["subscriptions"]


def test_arg_client_follows_skip_tokens() -> None:
    first = {"data": [{"id": "a"}], "skip_token": "next"}
    second = {"data": [{"id": "b"}]}
    runner = FakeRunner([
        CommandResult(0, json.dumps(first), ""),
        CommandResult(0, json.dumps(second), ""),
    ])
    client = AzureCliArgClient(runner=runner, page_size=1000)
    spec = QuerySpec("resources", "Resources", "Resources | project id", False)

    rows = client.query(spec, ["sub-1"])

    assert rows == [{"id": "a"}, {"id": "b"}]
    assert "--skip-token" not in runner.commands[0]
    assert runner.commands[1][-2:] == ["--skip-token", "next"]


def test_arg_client_raises_actionable_error() -> None:
    runner = FakeRunner([CommandResult(1, "", "not logged in")])
    client = AzureCliArgClient(runner=runner)
    spec = QuerySpec("resources", "Resources", "Resources", False)

    try:
        client.query(spec, ["sub-1"])
    except RuntimeError as exc:
        assert "not logged in" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")


def test_arg_client_uses_management_group_scope() -> None:
    runner = FakeRunner([CommandResult(0, json.dumps({"data": []}), "")])
    client = AzureCliArgClient(runner=runner)
    spec = QuerySpec(
        "management_groups",
        "ResourceContainers",
        "ResourceContainers",
        False,
        "management_groups",
    )

    client.query(spec, ["mg-root"])

    assert "--management-groups" in runner.commands[0]
    assert "--subscriptions" not in runner.commands[0]


def test_resource_graph_client_uses_connection_credential_and_subscription_scope() -> None:
    class Token:
        token = "connection-token"

    class Credential:
        def __init__(self) -> None:
            self.scopes: list[str] = []

        def get_token(self, scope: str):
            self.scopes.append(scope)
            return Token()

    requests: list[dict] = []

    def requester(method: str, url: str, **kwargs):
        requests.append({"method": method, "url": url, **kwargs})
        return httpx.Response(200, json={"data": [{"id": "resource-1"}]})

    credential = Credential()
    client = AzureResourceGraphClient(credential, requester=requester)
    spec = QuerySpec("resources", "Resources", "Resources | project id", False)

    assert client.query(spec, ["connection-subscription"]) == [{"id": "resource-1"}]
    assert credential.scopes == ["https://management.azure.com/.default"]
    assert requests[0]["headers"]["Authorization"] == "Bearer connection-token"
    assert requests[0]["json"]["subscriptions"] == ["connection-subscription"]


def test_cost_management_client_queries_daily_actual_costs() -> None:
    class Token:
        token = "connection-token"

    class Credential:
        def __init__(self) -> None:
            self.scopes: list[str] = []

        def get_token(self, scope: str):
            self.scopes.append(scope)
            return Token()

    requests: list[dict] = []

    def requester(method: str, url: str, **kwargs):
        requests.append({"method": method, "url": url, **kwargs})
        return httpx.Response(
            200,
            json={
                "properties": {
                    "columns": [
                        {"name": "PreTaxCost"},
                        {"name": "UsageDate"},
                        {"name": "Currency"},
                        {"name": "ResourceId"},
                        {"name": "ServiceName"},
                    ],
                    "rows": [
                        [
                            12.34,
                            "20260823",
                            "AUD",
                            "/subscriptions/sub-1/resourceGroups/rg/providers/x/y",
                            "Virtual Machines",
                        ]
                    ],
                }
            },
        )

    rows = AzureCostManagementClient(Credential(), requester=requester).query_actual_costs(
        ["sub-1"]
    )

    assert rows[0]["usageDate"] == "2026-08-23"
    assert rows[0]["cost"] == 12.34
    assert rows[0]["currency"] == "AUD"
    assert rows[0]["serviceName"] == "Virtual Machines"
    assert requests[0]["json"]["type"] == "ActualCost"
    assert requests[0]["json"]["dataset"]["granularity"] == "Daily"
    assert requests[0]["headers"]["Authorization"] == "Bearer connection-token"
    assert requests[0]["url"].endswith(
        "/subscriptions/sub-1/providers/Microsoft.CostManagement/query"
    )


def test_cost_management_client_retries_throttled_requests() -> None:
    class Token:
        token = "connection-token"

    class Credential:
        def get_token(self, scope: str):
            return Token()

    responses = [
        httpx.Response(429, json={"error": {"code": "429"}}, headers={"Retry-After": "0"}),
        httpx.Response(200, json=_cost_body(1.23, usage_date=20260824)),
    ]
    sleeps: list[float] = []

    def requester(method: str, url: str, **kwargs):
        return responses.pop(0)

    rows = AzureCostManagementClient(
        Credential(),
        requester=requester,
        retry_sleep=sleeps.append,
    ).query_actual_costs(["sub-1"])

    assert rows[0]["cost"] == 1.23
    assert rows[0]["usageDate"] == "2026-08-24"
    assert sleeps == [0.0]


def test_cost_management_client_isolates_a_throttled_subscription() -> None:
    """One throttled subscription must not discard other subscriptions' costs."""

    class Token:
        token = "connection-token"

    class Credential:
        def get_token(self, scope: str):
            return Token()

    def requester(method: str, url: str, **kwargs):
        if "sub-throttled" in url:
            return httpx.Response(
                429,
                json={"error": {"code": "429", "message": "Too many requests."}},
                headers={"Retry-After": "0"},
            )
        return httpx.Response(
            200, json=_cost_body(4.56, subscription="sub-ok", usage_date=20260824)
        )

    rows = AzureCostManagementClient(
        Credential(),
        requester=requester,
        retry_sleep=lambda _: None,
    ).query_actual_costs(["sub-throttled", "sub-ok"])

    assert [row["subscriptionId"] for row in rows] == ["sub-ok"]
    assert rows[0]["cost"] == 4.56


def test_cost_management_client_raises_when_every_subscription_fails() -> None:
    class Token:
        token = "connection-token"

    class Credential:
        def get_token(self, scope: str):
            return Token()

    def requester(method: str, url: str, **kwargs):
        return httpx.Response(429, json={"error": {"code": "429"}}, headers={"Retry-After": "0"})

    try:
        AzureCostManagementClient(
            Credential(),
            requester=requester,
            retry_sleep=lambda _: None,
        ).query_actual_costs(["sub-1", "sub-2"])
    except RuntimeError as exc:
        assert "every subscription" in str(exc)
    else:  # pragma: no cover - guard
        raise AssertionError("expected RuntimeError when all subscriptions fail")


def test_cost_management_retry_honours_vendor_ratelimit_header() -> None:
    """Cost Management publishes its budget via a vendor header, not Retry-After."""

    class Token:
        token = "connection-token"

    class Credential:
        def get_token(self, scope: str):
            return Token()

    responses = [
        httpx.Response(
            429,
            json={"error": {"code": "429"}},
            headers={
                "x-ms-ratelimit-microsoft.costmanagement-entity-retry-after": "7",
            },
        ),
        httpx.Response(200, json=_cost_body(1.0, usage_date=20260824)),
    ]
    sleeps: list[float] = []

    AzureCostManagementClient(
        Credential(),
        requester=lambda method, url, **kwargs: responses.pop(0),
        retry_sleep=sleeps.append,
    ).query_actual_costs(["sub-1"])

    assert sleeps == [7.0]


class _CostCredential:
    def get_token(self, scope: str):
        return SimpleNamespace(token="connection-token")


def _cost_body(
    *amounts: float,
    next_link: str | None = None,
    subscription: str = "sub-1",
    usage_date: int = 20260816,
) -> dict:
    """A Cost Management 2023-11-01 query response, shaped on the official schema."""
    resource_id = (
        f"/subscriptions/{subscription}/resourceGroups/rg-prod/providers/"
        "Microsoft.Compute/virtualMachines/vm-prod"
    )
    return {
        "properties": {
            "nextLink": next_link,
            "columns": [
                {"name": "PreTaxCost", "type": "Number"},
                {"name": "UsageDate", "type": "Number"},
                {"name": "ResourceId", "type": "String"},
                {"name": "ServiceName", "type": "String"},
                {"name": "Currency", "type": "String"},
            ],
            "rows": [
                [amount, usage_date, resource_id, "Virtual Machines", "AUD"]
                for amount in amounts
            ],
        }
    }


def test_ingestion_publishes_rows_from_the_real_cost_source(tmp_path) -> None:
    cost_source = discovery_source.CostActualsSource(
        AzureCostManagementClient(
            _CostCredential(),
            requester=lambda method, url, **kwargs: httpx.Response(200, json=_cost_body(42.5)),
        )
    )

    manifest = IngestionService(
        ConnectorConfig(
            output_dir=tmp_path,
            subscriptions=("sub-1",),
            cost_management_lookback_days=7,
        ),
        source=FakeSource(json.loads(FIXTURE.read_text())),
        cost_source=cost_source,
        clock=lambda: datetime(2026, 8, 17, 1, tzinfo=UTC),
    ).run()

    proof = manifest["ontologyInventory"]["cost"]
    assert proof["status"] == "complete"
    assert proof["verified_scope"] == ["sub-1"]
    assert proof["failed_scope"] == []
    rows = [
        json.loads(line)
        for line in (tmp_path / "current/entities/CostActual.jsonl").read_text().splitlines()
    ]
    assert [(row["cost"], row["usageDate"]) for row in rows] == [(42.5, "2026-08-16")]


# The documented sample nextLink differs from the request in path casing and api-version.
_NEXT_LINK = (
    "https://management.azure.com/subscriptions/sub-1/providers/Microsoft.CostManagement/Query"
    "?api-version=2021-10-01&$skiptoken=AQAAAA%3D%3D"
)


def _cost_client(requester, **kwargs) -> AzureCostManagementClient:
    return AzureCostManagementClient(
        _CostCredential(), requester=requester, retry_sleep=lambda _: None, **kwargs
    )


def _raise(error: Exception):
    raise error


def test_cost_query_groups_by_two_fields_and_reads_the_group_from_the_resource_id() -> None:
    bodies: list[dict] = []
    resource_ids = [
        "/subscriptions/sub-1/resourceGroups/RG-Prod/providers/Microsoft.Compute/virtualMachines/vm-1",
        "/subscriptions/sub-1/providers/Microsoft.Capacity/reservationOrders/resourceGroups",
        "",
    ]

    def requester(method: str, url: str, **kwargs):
        bodies.append(kwargs["json"])
        names = ("PreTaxCost", "UsageDate", "ResourceId", "ServiceName", "Currency")
        rows = [[1.0, 20260816, resource_id, "Virtual Machines", "AUD"] for resource_id in resource_ids]
        properties = {"columns": [{"name": name} for name in names], "rows": rows}
        return httpx.Response(200, json={"properties": properties})

    result = _cost_client(requester).query_actual_costs_with_status(["sub-1"])

    # The Query API documents at most two group by clauses.
    assert [group["name"] for group in bodies[0]["dataset"]["grouping"]] == ["ResourceId", "ServiceName"]
    assert result.completed_subscriptions == ("sub-1",)
    assert {row["resourceId"]: row["resourceGroup"] for row in result.rows} == dict(
        zip(resource_ids, ["rg-prod", "", ""], strict=True)
    )


def test_cost_query_follows_next_link_with_the_same_body() -> None:
    calls: list[tuple[str, str, dict]] = []

    def requester(method: str, url: str, **kwargs):
        calls.append((method, url, kwargs))
        body = (
            _cost_body(1.0, next_link=_NEXT_LINK)
            if len(calls) == 1
            else _cost_body(2.0, usage_date=20260817)
        )
        return httpx.Response(200, json=body)

    result = _cost_client(requester).query_actual_costs_with_status(["sub-1"])

    assert [row["cost"] for row in result.rows] == [1.0, 2.0]
    assert result.completed_subscriptions == result.verified_subscriptions == ("sub-1",)
    assert result.failed_subscriptions == ()
    assert [call[:2] for call in calls][1] == ("POST", _NEXT_LINK)
    assert calls[1][2]["json"] == calls[0][2]["json"]
    assert "params" not in calls[1][2]


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.example.com/subscriptions/sub-1/providers/Microsoft.CostManagement/query",
        "https://management.azure.com/subscriptions/sub-2/providers/Microsoft.CostManagement/query",
        "http://management.azure.com/subscriptions/sub-1/providers/Microsoft.CostManagement/query",
        "https://management.azure.com:8443/subscriptions/sub-1/providers/Microsoft.CostManagement/query",
        "https://management.azure.com:99999/subscriptions/sub-1/providers/Microsoft.CostManagement/query",
        "https://user@management.azure.com/subscriptions/sub-1/providers/Microsoft.CostManagement/query",
        "https://management.azure.com/subscriptions/sub-1/providers/Microsoft.CostManagement/query;p",
        "https://management.azure.com/subscriptions/sub-1/providers/Microsoft.CostManagement/query#f",
        7,
    ],
)
def test_cost_query_never_requests_an_unsafe_next_link(link, caplog) -> None:
    if isinstance(link, str):
        base, mark, fragment = link.partition("#")
        link = f"{base}?$skiptoken=cursor{mark}{fragment}"
    urls: list[str] = []

    def requester(method: str, url: str, **kwargs):
        urls.append(url)
        if "/subscriptions/sub-1/" in url:
            return httpx.Response(200, json=_cost_body(1.0, next_link=link))
        return httpx.Response(200, json=_cost_body(2.0, subscription="sub-2"))

    result = _cost_client(requester).query_actual_costs_with_status(["sub-1", "sub-2"])

    assert result.failed_subscriptions == ("sub-1",)
    assert result.completed_subscriptions == result.verified_subscriptions == ("sub-2",)
    assert [row["cost"] for row in result.rows] == [2.0]
    assert len(urls) == 2
    assert link not in urls
    assert "skiptoken" not in caplog.text


@pytest.mark.parametrize(
    "second_page",
    [
        pytest.param(
            lambda url: httpx.Response(200, json=_cost_body(2.0, next_link=url)), id="repeated-link"
        ),
        pytest.param(lambda url: httpx.Response(204), id="no-content"),
        pytest.param(lambda url: httpx.Response(500, text=url), id="server-error"),
        pytest.param(lambda url: httpx.Response(200, content=b"not json"), id="invalid-json"),
        pytest.param(lambda url: httpx.Response(200, json=[]), id="non-object-payload"),
        pytest.param(lambda url: httpx.Response(200, json={}), id="missing-properties"),
        pytest.param(
            lambda url: httpx.Response(200, json={"properties": {"columns": []}}), id="missing-rows"
        ),
        pytest.param(
            lambda url: httpx.Response(200, json={"properties": {"rows": {}}}), id="non-list-rows"
        ),
        pytest.param(
            lambda url: httpx.Response(200, json={"properties": {"rows": [{}]}}), id="non-list-row"
        ),
        pytest.param(lambda url: _raise(httpx.ConnectError(url)), id="transport-error"),
        pytest.param(lambda url: _raise(httpx.InvalidURL(url)), id="invalid-url"),
    ],
)
def test_cost_query_discards_a_scope_with_any_bad_page(second_page, caplog) -> None:
    def requester(method: str, url: str, **kwargs):
        if url == _NEXT_LINK:
            return second_page(url)
        if "/subscriptions/sub-1/" in url:
            return httpx.Response(200, json=_cost_body(1.0, next_link=_NEXT_LINK))
        return httpx.Response(200, json=_cost_body(3.0, subscription="sub-2"))

    result = _cost_client(requester).query_actual_costs_with_status(["sub-1", "sub-2"])

    assert result.failed_subscriptions == ("sub-1",)
    assert result.completed_subscriptions == result.verified_subscriptions == ("sub-2",)
    assert [row["cost"] for row in result.rows] == [3.0]
    assert "skiptoken" not in caplog.text


def _with_cell(column: str, value) -> dict:
    body = _cost_body(42.5)
    names = [item["name"] for item in body["properties"]["columns"]]
    body["properties"]["rows"][0][names.index(column)] = value
    return body


def _with_columns(change) -> dict:
    body = _cost_body(42.5)
    change(body["properties"]["columns"])
    return body


def _truncated_row() -> dict:
    body = _cost_body(42.5)
    del body["properties"]["rows"][0][2:]
    return body


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            _with_columns(lambda columns: columns[0].update(name="Other")), id="no-cost-column"
        ),
        pytest.param(
            _with_columns(lambda columns: columns[1].update(name="Other")), id="no-date-column"
        ),
        pytest.param(
            _with_columns(lambda columns: columns[2].update(name="PreTaxCost")),
            id="repeated-column",
        ),
        pytest.param(
            _with_columns(lambda columns: columns.insert(0, "PreTaxCost")), id="non-object-column"
        ),
        pytest.param(_with_columns(lambda columns: columns.clear()), id="empty-columns"),
        pytest.param({"properties": {"rows": []}}, id="missing-columns"),
        pytest.param(_truncated_row(), id="short-row"),
        pytest.param(_with_cell("PreTaxCost", "n/a"), id="text-cost"),
        pytest.param(_with_cell("PreTaxCost", None), id="null-cost"),
        pytest.param(_with_cell("PreTaxCost", float("nan")), id="nan-cost"),
        pytest.param(_with_cell("UsageDate", 20261341), id="impossible-date"),
        pytest.param(_with_cell("PreTaxCost", 10**400), id="oversized-cost"),
        *(
            pytest.param(
                _with_columns(lambda columns, at=at: columns[at].update(name="Other")),
                id=f"no-{name}-column",
            )
            for at, name in ((2, "resource"), (3, "service"), (4, "currency"))
        ),
    ],
)
def test_cost_query_fails_a_scope_with_unusable_values(body: dict) -> None:
    client = _cost_client(
        # json.dumps, unlike httpx's encoder, can express the NaN a decoder accepts.
        lambda method, url, **kwargs: httpx.Response(200, content=json.dumps(body))
    )

    result = client.query_actual_costs_with_status(["sub-1"])

    assert result.failed_subscriptions == ("sub-1",)
    assert result.completed_subscriptions == result.verified_subscriptions == ()
    assert result.rows == ()


def _two_rows(column: str, change) -> dict:
    body = _cost_body(42.5, 1.0)
    names = [item["name"] for item in body["properties"]["columns"]]
    second = body["properties"]["rows"][1]
    second[names.index(column)] = change(second[names.index(column)])
    return body


def test_ingestion_adds_rows_that_differ_only_in_resource_casing(tmp_path) -> None:
    body = _two_rows("ResourceId", str.upper)
    cost_source = discovery_source.CostActualsSource(
        _cost_client(lambda method, url, **kwargs: httpx.Response(200, json=body))
    )

    manifest = IngestionService(
        ConnectorConfig(
            output_dir=tmp_path,
            subscriptions=("sub-1",),
            cost_management_lookback_days=7,
        ),
        source=FakeSource(json.loads(FIXTURE.read_text())),
        cost_source=cost_source,
        clock=lambda: datetime(2026, 8, 17, 1, tzinfo=UTC),
    ).run()

    rows = [
        json.loads(line)
        for line in (tmp_path / "current/entities/CostActual.jsonl").read_text().splitlines()
    ]
    assert [row["cost"] for row in rows] == [43.5]
    assert rows[0]["properties"]["PreTaxCost"] == 43.5
    assert manifest["ontologyInventory"]["cost"]["row_count"] == len(rows)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_cost_body(42.5, 1.0), id="repeated-row"),
        pytest.param(
            {
                "properties": {
                    **_cost_body()["properties"],
                    "rows": [
                        _cost_body(42.5)["properties"]["rows"][0],
                        [*_two_rows("ResourceId", str.upper)["properties"]["rows"][1][:-1], "USD"],
                    ],
                }
            },
            id="mixed-currency",
        ),
    ],
)
def test_cost_query_fails_a_scope_with_rows_it_cannot_combine(body: dict) -> None:
    client = _cost_client(lambda method, url, **kwargs: httpx.Response(200, json=body))

    result = client.query_actual_costs_with_status(["sub-1"])

    assert result.failed_subscriptions == ("sub-1",)
    assert result.rows == ()


def test_cost_query_bounds_the_number_of_pages() -> None:
    urls: list[str] = []

    def requester(method: str, url: str, **kwargs):
        urls.append(url)
        link = f"{_NEXT_LINK}&page={len(urls)}"
        return httpx.Response(200, json=_cost_body(1.0, next_link=link))

    client = _cost_client(requester)
    assert client.max_pages == 1000
    client.max_pages = 3

    result = client.query_actual_costs_with_status(["sub-1"])

    assert len(urls) == 3
    assert result.failed_subscriptions == ("sub-1",)
    assert result.rows == ()


def test_cost_query_reports_retry_boundaries_when_every_scope_fails() -> None:
    def requester(method: str, url: str, **kwargs):
        if "/subscriptions/sub-1/" in url:
            headers = {
                "Retry-After": "5",
                "x-ms-ratelimit-microsoft.costmanagement-tenant-retry-after": "600",
            }
            return httpx.Response(429, headers=headers)
        return httpx.Response(503, headers={"Retry-After": "soon"})

    client = _cost_client(requester, max_retries=0)
    before = datetime.now(UTC)
    result = client.query_actual_costs_with_status(["sub-2", "sub-1"])
    after = datetime.now(UTC)

    assert result.failed_subscriptions == ("sub-1", "sub-2")
    assert result.completed_subscriptions == result.verified_subscriptions == ()
    assert result.rows == ()
    assert result.retry_not_before.utcoffset() == timedelta(0)
    assert before + timedelta(seconds=600) <= result.retry_not_before
    assert result.retry_not_before <= after + timedelta(seconds=600)
    assert result.retry_delay_invalid is True
    with pytest.raises(RuntimeError, match="every subscription"):
        client.query_actual_costs(["sub-1", "sub-2"])


def test_cost_query_keeps_other_scopes_and_the_boundary_of_the_throttled_one() -> None:
    def requester(method: str, url: str, **kwargs):
        if "/subscriptions/sub-2/" in url:
            return httpx.Response(429, headers={"Retry-After": "600"})
        return httpx.Response(200, json=_cost_body(1.0))

    before = datetime.now(UTC)
    result = _cost_client(requester, max_retries=0).query_actual_costs_with_status(
        ["sub-1", "sub-2"]
    )
    after = datetime.now(UTC)

    assert result.completed_subscriptions == ("sub-1",)
    assert result.failed_subscriptions == ("sub-2",)
    assert len(result.rows) == 1
    assert before + timedelta(seconds=600) <= result.retry_not_before
    assert result.retry_not_before <= after + timedelta(seconds=600)
    assert result.retry_delay_invalid is False


@pytest.mark.parametrize(
    "value",
    ["soon", "", "-1", "nan", "inf", "1e300", "1e12", "Wed, 21 Oct 2015 07:28:00"],
)
def test_cost_query_flags_an_unusable_retry_header(value: str) -> None:
    client = _cost_client(
        lambda method, url, **kwargs: httpx.Response(429, headers={"Retry-After": value}),
        max_retries=0,
    )

    result = client.query_actual_costs_with_status(["sub-1"])

    assert result.failed_subscriptions == ("sub-1",)
    assert result.retry_not_before is None
    assert result.retry_delay_invalid is True


def test_cost_query_reads_http_date_retry_after() -> None:
    later = (datetime.now(UTC) + timedelta(hours=1)).replace(microsecond=0)
    headers = [format_datetime(later, usegmt=True), "Wed, 21 Oct 2015 07:28:00 GMT", None]

    def requester(method: str, url: str, **kwargs):
        value = headers.pop(0)
        return httpx.Response(429, headers={} if value is None else {"Retry-After": value})

    client = _cost_client(requester, max_retries=0)

    future = client.query_actual_costs_with_status(["sub-1"])
    before = datetime.now(UTC)
    past = client.query_actual_costs_with_status(["sub-1"])
    after = datetime.now(UTC)
    absent = client.query_actual_costs_with_status(["sub-1"])

    assert (future.retry_not_before, future.retry_delay_invalid) == (later, False)
    assert before <= past.retry_not_before <= after
    assert past.retry_delay_invalid is False
    assert (absent.retry_not_before, absent.retry_delay_invalid) == (None, False)


def test_monitor_metrics_client_returns_latest_average_per_metric() -> None:
    class Token:
        token = "connection-token"

    class Credential:
        def __init__(self) -> None:
            self.scopes: list[str] = []

        def get_token(self, scope: str):
            self.scopes.append(scope)
            return Token()

    requests: list[dict] = []

    def requester(method: str, url: str, **kwargs):
        requests.append({"method": method, "url": url, **kwargs})
        return httpx.Response(
            200,
            json={
                "value": [
                    {
                        "name": {"value": "Percentage CPU"},
                        "unit": "Percent",
                        "timeseries": [
                            {
                                "data": [
                                    {"timeStamp": "2026-08-23T00:00:00Z", "average": None},
                                    {"timeStamp": "2026-08-23T00:05:00Z", "average": 42.5},
                                ]
                            }
                        ],
                    },
                    {
                        "name": {"value": "Network In Total"},
                        "unit": "Bytes",
                        "timeseries": [{"data": [{"timeStamp": "t", "average": 1024.0}]}],
                    },
                ]
            },
        )

    credential = Credential()
    resource_id = "/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-1"
    client = AzureMonitorMetricsClient(credential, requester=requester)

    metrics = client.query_resource_metrics(resource_id)

    assert metrics["Percentage CPU"]["value"] == 42.5
    assert metrics["Percentage CPU"]["unit"] == "Percent"
    assert metrics["Percentage CPU"]["series"] == [
        {"timestamp": "2026-08-23T00:05:00Z", "value": 42.5}
    ]
    assert metrics["Network In Total"]["value"] == 1024.0
    assert credential.scopes == ["https://management.azure.com/.default"]
    assert requests[0]["headers"]["Authorization"] == "Bearer connection-token"
    assert requests[0]["url"].endswith(
        "subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-1/providers/microsoft.insights/metrics"
    )
    assert "Percentage CPU" in requests[0]["params"]["metricnames"]
    # The timespan must never contain a literal "+" (UTC offset), since some
    # transports decode "+" back to a space and Azure Monitor then rejects the
    # timespan as an invalid ISO 8601 interval.
    timespan = requests[0]["params"]["timespan"]
    assert "+" not in timespan
    assert timespan.count("Z") == 2


def test_monitor_metrics_client_retries_throttled_requests() -> None:
    class Token:
        token = "connection-token"

    class Credential:
        def get_token(self, scope: str):
            return Token()

    responses = [
        httpx.Response(429, json={"error": {"code": "429"}}, headers={"Retry-After": "0"}),
        httpx.Response(
            200,
            json={
                "value": [
                    {
                        "name": {"value": "Percentage CPU"},
                        "unit": "Percent",
                        "timeseries": [{"data": [{"timeStamp": "t", "average": 10.0}]}],
                    }
                ]
            },
        ),
    ]
    sleeps: list[float] = []

    def requester(method: str, url: str, **kwargs):
        return responses.pop(0)

    metrics = AzureMonitorMetricsClient(
        Credential(),
        requester=requester,
        retry_sleep=sleeps.append,
    ).query_resource_metrics("/subscriptions/sub-1/resourceGroups/rg/providers/x/y")

    assert metrics["Percentage CPU"]["value"] == 10.0
    assert sleeps == [0.0]


def test_monitor_metrics_client_rejects_blank_resource_id() -> None:
    class Credential:
        def get_token(self, scope: str):
            raise AssertionError("should not fetch a token for an invalid request")

    client = AzureMonitorMetricsClient(Credential(), requester=lambda *a, **k: None)

    try:
        client.query_resource_metrics("   ")
    except ValueError as exc:
        assert "resource id" in str(exc)
    else:
        raise AssertionError("expected ValueError")
