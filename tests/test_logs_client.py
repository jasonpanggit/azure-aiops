from __future__ import annotations

import httpx
import pytest

from onboarding.monitor_logs import (
    CONFIGURATION_DATA_QUERY,
    GUEST_PERFORMANCE_QUERY,
    LOGS_QUERY_SCOPE,
    NSG_FLOW_LOG_QUERY,
    AzureMonitorLogsClient,
    LogsQueryLimits,
    parse_logs_tables,
)


class Credential:
    def __init__(self) -> None:
        self.scopes: list[str] = []

    def get_token(self, scope: str):
        self.scopes.append(scope)
        return type("Token", (), {"token": "logs-token"})()


_INVENTORY_COLUMNS = {
    "query_configuration_data": (
        "ConfigDataType", "TimeGenerated", "Computer", "SourceComputerId",
        "_ResourceId", "_SubscriptionId", "SoftwareName", "CurrentVersion",
        "Publisher", "SoftwareType",
    ),
    "query_kube_pod_inventory": (
        "TimeGenerated", "ClusterId", "Namespace", "ControllerKind",
        "ControllerName", "Name", "PodUid", "ContainerID", "ContainerName",
        "_SubscriptionId",
    ),
    "query_container_inventory": (
        "TimeGenerated", "ContainerID", "Image", "ImageID", "Repository",
        "Name", "_SubscriptionId",
    ),
    "query_container_image_inventory": (
        "TimeGenerated", "ImageID", "Repository", "Tag", "_SubscriptionId",
    ),
}


def test_configuration_data_client_uses_logs_query_api_and_fixed_kql() -> None:
    requests: list[dict] = []
    record = {
        "ConfigDataType": "Software",
        "TimeGenerated": "2026-09-02T00:00:00Z",
        "Computer": "host",
        "SourceComputerId": "source",
        "_ResourceId": "/subscriptions/sub1/resources/vm",
        "_SubscriptionId": "sub1",
        "SoftwareName": "7-Zip",
        "CurrentVersion": "1.0",
        "Publisher": "Example",
        "SoftwareType": "Application",
    }

    def requester(method: str, url: str, **kwargs):
        requests.append({"method": method, "url": url, **kwargs})
        return httpx.Response(
            200,
            json={
                "tables": [
                    {
                        "name": "PrimaryResult",
                        "columns": [{"name": name, "type": "string"} for name in record],
                        "rows": [list(record.values())],
                    }
                ]
            },
        )

    credential = Credential()
    rows = AzureMonitorLogsClient(credential, requester=requester).query("workspace-1")

    assert rows == [record]
    assert LOGS_QUERY_SCOPE == "https://api.loganalytics.io/.default"
    assert credential.scopes == [LOGS_QUERY_SCOPE]
    assert requests[0]["method"] == "POST"
    assert requests[0]["url"].endswith("/v1/workspaces/workspace-1/query")
    assert requests[0]["json"] == {"query": CONFIGURATION_DATA_QUERY}
    assert CONFIGURATION_DATA_QUERY.startswith("union isfuzzy=true")
    assert "datatable(" in CONFIGURATION_DATA_QUERY
    assert "ConfigurationData," in CONFIGURATION_DATA_QUERY
    assert requests[0]["headers"]["Authorization"] == "Bearer logs-token"


def test_successful_zero_rows_is_valid() -> None:
    payload = {
        "tables": [
            {
                "columns": [{"name": "SoftwareName", "type": "string"}],
                "rows": [],
            }
        ]
    }
    assert parse_logs_tables(payload) == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"tables": []},
        {"tables": [{"columns": [{"name": "Name"}], "rows": [["a", "extra"]]}]},
        {"tables": [{"columns": [{"name": "Name"}, {"name": "Name"}], "rows": []}]},
    ],
)
def test_logs_parser_rejects_missing_or_malformed_schema(payload: dict) -> None:
    with pytest.raises((ValueError, TypeError)):
        parse_logs_tables(payload)


@pytest.mark.parametrize("method", list(_INVENTORY_COLUMNS))
def test_fixed_inventory_queries_reject_incomplete_result_columns(method: str) -> None:
    for missing in _INVENTORY_COLUMNS[method]:
        columns = [name for name in _INVENTORY_COLUMNS[method] if name != missing]

        def requester(_method: str, _url: str, *, columns=columns, **kwargs):
            return httpx.Response(
                200,
                json={
                    "tables": [{
                        "columns": [{"name": name} for name in columns],
                        "rows": [],
                    }]
                },
            )

        with pytest.raises(ValueError, match="required columns"):
            getattr(AzureMonitorLogsClient(Credential(), requester=requester), method)(
                "workspace-1"
            )


@pytest.mark.parametrize("method", list(_INVENTORY_COLUMNS))
def test_fixed_inventory_queries_accept_a_complete_empty_result(method: str) -> None:
    def requester(_method: str, _url: str, **kwargs):
        return httpx.Response(
            200,
            json={
                "tables": [{
                    "columns": [{"name": name} for name in _INVENTORY_COLUMNS[method]],
                    "rows": [],
                }]
            },
        )

    assert getattr(AzureMonitorLogsClient(Credential(), requester=requester), method)(
        "workspace-1"
    ) == []


def test_logs_client_rejects_http_failure_and_response_limits() -> None:
    def failed_requester(method: str, url: str, **kwargs):
        return httpx.Response(503, text="workspace unavailable")

    with pytest.raises(RuntimeError, match="ConfigurationData.*HTTP 503"):
        AzureMonitorLogsClient(Credential(), requester=failed_requester).query("workspace-1")

    def oversized_requester(method: str, url: str, **kwargs):
        return httpx.Response(200, content=b"{}")

    with pytest.raises(RuntimeError, match="byte limit"):
        AzureMonitorLogsClient(
            Credential(),
            requester=oversized_requester,
            limits=LogsQueryLimits(max_response_bytes=1),
        ).query("workspace-1")


@pytest.mark.parametrize(
    ("status", "error"),
    [(200, {"code": "PartialError", "details": ["private detail"]}), (202, None), (206, None)],
)
def test_configuration_data_query_rejects_partial_responses(status: int, error: object) -> None:
    payload = {
        "tables": [
            {
                "columns": [{"name": "SoftwareName", "type": "string"}],
                "rows": [["7-Zip"]],
            }
        ]
    }
    if error is not None:
        payload["error"] = error

    def requester(method: str, url: str, **kwargs):
        return httpx.Response(status, json=payload)

    with pytest.raises(RuntimeError, match="ConfigurationData.*incomplete") as failure:
        AzureMonitorLogsClient(Credential(), requester=requester).query_configuration_data(
            "workspace-1"
        )
    assert "private detail" not in str(failure.value)


@pytest.mark.parametrize("error", [{"code": "PartialError", "details": ["private detail"]}, {}, None])
def test_app_dependency_query_rejects_partial_results(error: object) -> None:
    def requester(method: str, url: str, **kwargs):
        return httpx.Response(
            200,
            json={
                "error": error,
                "tables": [
                    {
                        "columns": [{"name": "Target", "type": "string"}],
                        "rows": [["backend"]],
                    }
                ],
            },
        )

    with pytest.raises(RuntimeError, match="AppDependencies.*incomplete") as failure:
        AzureMonitorLogsClient(Credential(), requester=requester).query_application_dependencies(
            "workspace-1"
        )
    assert "private detail" not in str(failure.value)


@pytest.mark.parametrize("status", [202, 206])
def test_app_dependency_query_rejects_nonterminal_success_status(status: int) -> None:
    def requester(method: str, url: str, **kwargs):
        return httpx.Response(
            status,
            json={"tables": [{"columns": [{"name": "Target"}], "rows": []}]},
        )

    with pytest.raises(RuntimeError, match="AppDependencies.*incomplete"):
        AzureMonitorLogsClient(Credential(), requester=requester).query_application_dependencies(
            "workspace-1"
        )


@pytest.mark.parametrize(
    "method",
    [
        "query_kube_pod_inventory",
        "query_container_inventory",
        "query_container_image_inventory",
    ],
)
@pytest.mark.parametrize(
    ("status", "error"),
    [(200, {"code": "PartialError", "details": ["private detail"]}), (202, None), (206, None)],
)
def test_container_insights_rejects_partial_responses(
    method: str, status: int, error: object
) -> None:
    payload = {"tables": [{"columns": [{"name": "Name"}], "rows": [["partial"]]}]}
    if error is not None:
        payload["error"] = error

    def requester(method: str, url: str, **kwargs):
        return httpx.Response(status, json=payload)

    with pytest.raises(RuntimeError, match="incomplete") as failure:
        getattr(AzureMonitorLogsClient(Credential(), requester=requester), method)(
            "workspace-1"
        )
    assert "private detail" not in str(failure.value)


@pytest.mark.parametrize(
    "method",
    [
        "query_kube_pod_inventory",
        "query_container_inventory",
        "query_container_image_inventory",
    ],
)
def test_container_insights_rejects_a_potentially_truncated_result(method: str) -> None:
    from onboarding.monitor_logs import (
        CONTAINER_INSIGHTS_RESULT_COLUMNS,
        CONTAINER_INSIGHTS_ROW_CAP,
    )

    columns = CONTAINER_INSIGHTS_RESULT_COLUMNS[method.removeprefix("query_")]

    def requester(method: str, url: str, **kwargs):
        return httpx.Response(
            200,
            json={
                "tables": [
                    {
                        "columns": [{"name": name} for name in columns],
                        "rows": [[None] * len(columns)] * CONTAINER_INSIGHTS_ROW_CAP,
                    }
                ]
            },
        )

    with pytest.raises(RuntimeError, match="incomplete.*result cap"):
        getattr(AzureMonitorLogsClient(Credential(), requester=requester), method)(
            "workspace-1"
        )


def test_logs_client_rejects_invalid_workspace_and_row_limit() -> None:
    with pytest.raises(ValueError, match="workspace ID"):
        AzureMonitorLogsClient(Credential()).query("../workspace")

    payload = {
        "tables": [
            {
                "columns": [{"name": "Name", "type": "string"}],
                "rows": [["a"], ["b"]],
            }
        ]
    }
    with pytest.raises(ValueError, match="row limit"):
        parse_logs_tables(payload, max_rows=1)


def test_logs_client_preserves_timeout_and_malformed_json_failures() -> None:
    def timeout_requester(method: str, url: str, **kwargs):
        raise httpx.ReadTimeout("workspace query timed out")

    with pytest.raises(httpx.ReadTimeout, match="timed out"):
        AzureMonitorLogsClient(Credential(), requester=timeout_requester).query(
            "workspace-1"
        )

    def malformed_requester(method: str, url: str, **kwargs):
        return httpx.Response(200, content=b"not-json")

    with pytest.raises(RuntimeError, match="valid JSON"):
        AzureMonitorLogsClient(Credential(), requester=malformed_requester).query(
            "workspace-1"
        )


def test_query_nsg_flow_logs_uses_logs_query_api_and_fixed_kql() -> None:
    requests: list[dict] = []

    def requester(method: str, url: str, **kwargs):
        requests.append({"method": method, "url": url, **kwargs})
        return httpx.Response(
            200,
            json={
                "tables": [
                    {
                        "columns": [
                            {"name": "SrcIp", "type": "string"},
                            {"name": "DestIp", "type": "string"},
                        ],
                        "rows": [["10.10.0.5", "10.10.1.4"]],
                    }
                ]
            },
        )

    credential = Credential()
    rows = AzureMonitorLogsClient(credential, requester=requester).query_nsg_flow_logs(
        "workspace-1"
    )

    assert rows == [{"SrcIp": "10.10.0.5", "DestIp": "10.10.1.4"}]
    assert requests[0]["json"] == {"query": NSG_FLOW_LOG_QUERY}


def test_guest_performance_query_normalizes_windows_and_linux_counters() -> None:
    def requester(method: str, url: str, **kwargs):
        assert kwargs["json"] == {"query": GUEST_PERFORMANCE_QUERY}
        return httpx.Response(
            200,
            json={
                "tables": [
                    {
                        "columns": [
                            {"name": "_ResourceId", "type": "string"},
                            {"name": "CounterName", "type": "string"},
                            {"name": "CounterValue", "type": "real"},
                        ],
                        "rows": [
                            ["/subscriptions/s/vm-windows", "% Committed Bytes In Use", 42.5],
                            ["/subscriptions/s/vm-windows", "% Free Space", 15.0],
                            ["/subscriptions/s/vm-linux", "% Used Memory", 61.2],
                            ["/subscriptions/s/vm-linux", "% Free Space", 8.3],
                        ],
                    }
                ]
            },
        )

    client = AzureMonitorLogsClient(Credential(), requester=requester)
    result = client.query_guest_performance("workspace-1")

    assert result == {
        "/subscriptions/s/vm-windows": {"memory_percent": 42.5, "disk_free_percent": 15.0},
        "/subscriptions/s/vm-linux": {"memory_percent": 61.2, "disk_free_percent": 8.3},
    }


def test_guest_performance_query_matches_resource_id_case_insensitively() -> None:
    def requester(method: str, url: str, **kwargs):
        return httpx.Response(
            200,
            json={
                "tables": [
                    {
                        "columns": [
                            {"name": "_ResourceId", "type": "string"},
                            {"name": "CounterName", "type": "string"},
                            {"name": "CounterValue", "type": "real"},
                        ],
                        "rows": [["/Subscriptions/S/VM-Windows", "% Used Memory", 50.0]],
                    }
                ]
            },
        )

    client = AzureMonitorLogsClient(Credential(), requester=requester)
    result = client.query_guest_performance("workspace-1")

    assert result == {"/subscriptions/s/vm-windows": {"memory_percent": 50.0}}


def test_guest_performance_query_ignores_rows_with_missing_resource_id_or_non_numeric_value() -> (
    None
):
    def requester(method: str, url: str, **kwargs):
        return httpx.Response(
            200,
            json={
                "tables": [
                    {
                        "columns": [
                            {"name": "_ResourceId", "type": "string"},
                            {"name": "CounterName", "type": "string"},
                            {"name": "CounterValue", "type": "dynamic"},
                        ],
                        "rows": [
                            ["", "% Used Memory", 50.0],
                            ["/subscriptions/s/vm", "% Used Memory", None],
                            ["/subscriptions/s/vm", "% Used Memory", "not-a-number"],
                        ],
                    }
                ]
            },
        )

    client = AzureMonitorLogsClient(Credential(), requester=requester)
    result = client.query_guest_performance("workspace-1")

    assert result == {}
