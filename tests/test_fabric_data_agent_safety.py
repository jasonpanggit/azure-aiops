from __future__ import annotations

from dataclasses import dataclass

import httpx
import pytest

from fabric.data_agent_manager import DataAgentManager, ensure_data_agent
from fabric.fabric_client import FabricClient

_WORKSPACE = "11111111-1111-4111-8111-111111111111"
_OTHER_WORKSPACE = "22222222-2222-4222-8222-222222222222"
_AGENT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_OTHER_AGENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_LAKEHOUSE = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_OPERATION = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


@dataclass
class _Token:
    token: str = "test-token"


class _Credential:
    def get_token(self, *scopes: str) -> _Token:
        return _Token()


def _client(handler) -> FabricClient:
    return FabricClient(
        _Credential(),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _delay: None,
    )


def _ensure(manager: DataAgentManager, **kwargs):
    arguments = {
        "display_name": "agent",
        "lakehouse_id": _LAKEHOUSE,
        "lakehouse_workspace_id": _WORKSPACE,
        "lakehouse_display_name": "graph",
        **kwargs,
    }
    return ensure_data_agent(manager, **arguments)


def _item(**changes):
    return {
        "id": _AGENT,
        "displayName": "agent",
        "type": "DataAgent",
        "workspaceId": _WORKSPACE,
        **changes,
    }


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"value": None},
        {"value": None, "data": []},
        {"data": []},
        {"value": "not-an-array"},
        {"value": {}},
        {"data": False},
        {"value": [None]},
        {"value": [_item(), "not-an-object"]},
    ],
)
def test_incomplete_agent_listing_does_not_create_or_update(payload) -> None:
    writes = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            writes.append(request.method)
        return httpx.Response(200, request=request, json=payload)

    manager = DataAgentManager(_client(handler), _WORKSPACE)

    with pytest.raises(TypeError, match="Fabric list response"):
        _ensure(manager)
    assert writes == []


def test_malformed_later_page_does_not_create_an_agent() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "GET" and not request.url.params.get("continuationToken"):
            return httpx.Response(
                200,
                request=request,
                json={
                    "value": [_item(displayName="another agent")],
                    "continuationToken": "next",
                },
            )
        return httpx.Response(200, request=request, json={"value": None})

    with pytest.raises(TypeError, match="Fabric list response"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET", "GET"]


@pytest.mark.parametrize(
    "continuation",
    [
        {"continuationToken": 123},
        {"continuationToken": []},
        {"continuationUri": {}},
    ],
)
def test_invalid_continuation_does_not_trigger_creation(continuation) -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, request=request, json={"value": [], **continuation})

    with pytest.raises(TypeError, match="invalid continuation"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET"]


def test_cross_workspace_continuation_does_not_trigger_creation() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(
            200,
            request=request,
            json={
                "value": [],
                "continuationUri": (
                    "https://api.fabric.microsoft.com/v1/workspaces/"
                    f"{_OTHER_WORKSPACE}/items?continuationToken=next"
                ),
            },
        )

    with pytest.raises(ValueError, match="continuation.*collection"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET"]


def test_active_agent_continuation_cannot_change_the_type_filter() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "POST":
            return httpx.Response(201, request=request, json=_item())
        if request.url.params.get("continuationToken"):
            return httpx.Response(200, request=request, json={"value": []})
        return httpx.Response(
            200,
            request=request,
            json={
                "value": [],
                "continuationUri": (
                    f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                    "/items?continuationToken=next&type=Lakehouse"
                ),
            },
        )

    with pytest.raises(ValueError, match="continuation.*filter"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET"]


@pytest.mark.parametrize("include_type_filter", [True, False])
def test_same_workspace_continuation_can_find_existing_agent(include_type_filter) -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if not request.url.params.get("continuationToken"):
            return httpx.Response(
                200,
                request=request,
                json={
                    "value": [],
                    "continuationUri": (
                        f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                        "/items?continuationToken=next"
                        f"{'&type=DataAgent' if include_type_filter else ''}"
                    ),
                },
            )
        return httpx.Response(200, request=request, json={"value": [_item()]})

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert result["action"] == "resolved"
    assert methods == ["GET", "GET"]


def test_token_continuation_preserves_the_agent_type_filter() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if not request.url.params.get("continuationToken"):
            return httpx.Response(
                200,
                request=request,
                json={"value": [], "continuationToken": "next"},
            )
        matching = request.url.params.get("type") == "DataAgent"
        return httpx.Response(200, request=request, json={"value": [_item()] if matching else []})

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert result["action"] == "resolved"
    assert methods == ["GET", "GET"]


def test_encoded_token_continuation_is_not_double_encoded() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                200, request=request, json={"value": [], "continuationToken": "next%3D"}
            )
        assert request.url.params.get("continuationToken") == "next="
        assert request.url.params.get("type") == "DataAgent"
        return httpx.Response(200, request=request, json={"value": [_item()]})

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert result["action"] == "resolved"
    assert [request.method for request in requests] == ["GET", "GET"]


@pytest.mark.parametrize("token", ["%20", "%09", "%0A", "%FF"])
@pytest.mark.parametrize("continuation_kind", ["token", "uri"])
def test_invalid_encoded_continuation_token_blocks_creation(token, continuation_kind) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        continuation = (
            {"continuationToken": token}
            if continuation_kind == "token"
            else {
                "continuationUri": (
                    f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                    f"/items?continuationToken={token}"
                )
            }
        )
        return httpx.Response(
            200, request=request, json={"value": [], **continuation}
        )

    with pytest.raises(ValueError, match="continuation.*(empty|UTF-8)"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.parametrize("collection", ["items", "recoverableItems"])
def test_conflicting_continuation_cursors_block_creation(collection) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path.endswith(f"/{collection}")
        return httpx.Response(
            200,
            request=request,
            json={
                "value": [],
                "continuationToken": "first",
                "continuationUri": (
                    f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                    f"/{collection}?continuationToken=second"
                ),
            },
        )

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(ValueError, match="continuation.*token"):
        if collection == "items":
            _ensure(manager)
        else:
            manager.create(
                "agent",
                lakehouse_id=_LAKEHOUSE,
                lakehouse_workspace_id=_WORKSPACE,
                lakehouse_display_name="graph",
            )
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.parametrize(
    ("token", "uri_token", "expected"),
    [
        ("next%3D", "next%3D", "next="),
        ("next/part+end=", "next%2Fpart%2Bend%3D", "next/part+end="),
        ("next%253D", "next%253D", "next%3D"),
    ],
)
def test_matching_encoded_continuation_fields_are_accepted(
    token, uri_token, expected
) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                200,
                request=request,
                json={
                    "value": [],
                    "continuationToken": token,
                    "continuationUri": (
                        f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                        f"/items?continuationToken={uri_token}"
                    ),
                },
            )
        assert request.url.params.get("continuationToken") == expected
        return httpx.Response(200, request=request, json={"value": [_item()]})

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert result["action"] == "resolved"
    assert [request.method for request in requests] == ["GET", "GET"]


@pytest.mark.parametrize("collection", ["items", "recoverableItems"])
def test_changed_continuation_origin_blocks_creation(collection) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path.endswith(f"/{collection}")
        return httpx.Response(
            200,
            request=request,
            json={
                "value": [],
                "continuationUri": (
                    "https://wabi-west-us3-a-primary-redirect.analysis.windows.net"
                    f"/v1/workspaces/{_WORKSPACE}/{collection}?continuationToken=next"
                ),
            },
        )

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(ValueError, match="continuation.*origin"):
        if collection == "items":
            _ensure(manager)
        else:
            manager.create(
                "agent",
                lakehouse_id=_LAKEHOUSE,
                lakehouse_workspace_id=_WORKSPACE,
                lakehouse_display_name="graph",
            )
    assert [request.method for request in requests] == ["GET"]


def test_continuation_on_the_original_regional_origin_is_allowed() -> None:
    requests = []
    origin = "https://wabi-west-us3-a-primary-redirect.analysis.windows.net"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                200,
                request=request,
                json={
                    "value": [],
                    "continuationUri": (
                        f"{origin}/v1/workspaces/{_WORKSPACE}/items?continuationToken=next"
                    ),
                },
            )
        return httpx.Response(200, request=request, json={"value": [_item()]})

    client = FabricClient(
        _Credential(),
        base_url=f"{origin}/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _delay: None,
    )
    result = _ensure(DataAgentManager(client, _WORKSPACE))
    assert result["action"] == "resolved"
    assert [request.method for request in requests] == ["GET", "GET"]


def test_repeated_cursor_is_rejected_when_representation_changes() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        continuation = (
            {
                "continuationToken": "same%3D",
                "continuationUri": (
                    f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                    "/items?continuationToken=same%3D"
                ),
            }
            if len(requests) == 1
            else {"continuationToken": "same%3D"}
        )
        return httpx.Response(200, request=request, json={"value": [], **continuation})

    with pytest.raises(RuntimeError, match="continuation repeated"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert [request.method for request in requests] == ["GET", "GET"]


@pytest.mark.parametrize("continuation_kind", ["token", "uri"])
def test_repeated_continuation_stops_discovery_before_any_write(continuation_kind) -> None:
    methods = []
    continuation = (
        {"continuationToken": "same"}
        if continuation_kind == "token"
        else {
            "continuationUri": (
                f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                "/items?continuationToken=same"
            )
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if len(methods) > 3:
            raise AssertionError("pagination did not terminate")
        return httpx.Response(200, request=request, json={"value": [], **continuation})

    with pytest.raises(RuntimeError, match="repeated"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET", "GET"]


@pytest.mark.parametrize(
    "item",
    [
        _item(id=_OTHER_AGENT),
        _item(id=""),
        _item(id=None),
        _item(id="../other"),
        _item(displayName=""),
        _item(type="Report"),
        _item(type=None),
        _item(workspaceId=_OTHER_WORKSPACE),
        _item(workspaceId=None),
    ],
)
def test_configured_item_identity_is_checked_before_update(item) -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, request=request, json=item)

    with pytest.raises(ValueError, match="Data Agent"):
        _ensure(
            DataAgentManager(_client(handler), _WORKSPACE),
            item_id=_AGENT,
            replace_existing_definition=True,
        )
    assert methods == ["GET"]


def test_malformed_listed_agent_identity_does_not_trigger_creation() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, request=request, json={"value": [_item(displayName=None)]})

    with pytest.raises(ValueError, match="Data Agent"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET"]


def test_name_resolution_reuses_case_equivalent_agent() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, request=request, json={"value": [_item(displayName="AGENT")]})

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE))

    assert result["action"] == "resolved"
    assert result["id"] == _AGENT
    assert methods == ["GET"]


def test_case_equivalent_duplicate_agents_are_not_updated() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(
            200,
            request=request,
            json={"value": [_item(), _item(id=_OTHER_AGENT, displayName="AGENT")]},
        )

    with pytest.raises(ValueError, match="Multiple Fabric data agents"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET"]


def test_missing_configured_agent_is_not_recreated_by_name() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(404, request=request, json={"errorCode": "ItemNotFound"})

    with pytest.raises(httpx.HTTPStatusError):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE), item_id=_AGENT)
    assert methods == ["GET"]


@pytest.mark.parametrize(
    "item_id",
    ["../other", "not-a-uuid", "00000000-0000-0000-0000-000000000000"],
)
def test_invalid_configured_agent_id_is_rejected_before_network(item_id) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, request=request, json=_item())

    with pytest.raises(ValueError, match="Data Agent"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE), item_id=item_id)
    assert requests == []


@pytest.mark.parametrize("item_id", [None, 0, False])
def test_non_string_agent_id_does_not_trigger_name_discovery(item_id) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, request=request, json={"value": []})

    with pytest.raises(TypeError, match="Data Agent"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE), item_id=item_id)
    assert requests == []


def test_agent_id_is_canonicalized_before_lookup() -> None:
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, request=request, json=_item(id=_AGENT.upper()))

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE), item_id=_AGENT.upper())

    assert result["id"] == _AGENT
    assert paths == [f"/v1/workspaces/{_WORKSPACE}/items/{_AGENT}"]


@pytest.mark.parametrize("operation", ["update", "publish"])
def test_invalid_agent_id_cannot_be_used_for_direct_mutations(operation) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, request=request, json={})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(ValueError, match="Data Agent"):
        if operation == "update":
            manager.update_definition("../other", {"parts": []})
        else:
            manager.publish("../other")
    assert requests == []


@pytest.mark.parametrize("flag", ["false", 1, None])
def test_non_boolean_replacement_flag_is_rejected_before_discovery(flag) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, request=request, json=_item())

    with pytest.raises(TypeError, match="replace_existing_definition"):
        _ensure(
            DataAgentManager(_client(handler), _WORKSPACE),
            item_id=_AGENT,
            replace_existing_definition=flag,
        )
    assert requests == []


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("lakehouse_id", "../other"),
        ("lakehouse_workspace_id", "00000000-0000-0000-0000-000000000000"),
    ],
)
def test_invalid_source_ids_do_not_replace_existing_agent(name, value) -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, request=request, json=_item())

    with pytest.raises(ValueError, match="Lakehouse"):
        _ensure(
            DataAgentManager(_client(handler), _WORKSPACE),
            item_id=_AGENT,
            replace_existing_definition=True,
            **{name: value},
        )
    assert methods == ["GET"]


@pytest.mark.parametrize("name", ["lakehouse_id", "lakehouse_workspace_id"])
def test_invalid_source_ids_cannot_be_used_for_direct_creation(name) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, request=request, json=_item())

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    arguments = {
        "lakehouse_id": _LAKEHOUSE,
        "lakehouse_workspace_id": _WORKSPACE,
        "lakehouse_display_name": "graph",
        name: "../other",
    }
    with pytest.raises(ValueError, match="Lakehouse"):
        manager.create("agent", **arguments)
    assert requests == []


def test_existing_agent_is_resolved_without_replacing_its_definition() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, request=request, json=_item())

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE), item_id=_AGENT)

    assert result["action"] == "resolved"
    assert methods == ["GET"]


def test_existing_agent_definition_update_requires_explicit_opt_in() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, request=request, json=_item())

    result = _ensure(
        DataAgentManager(_client(handler), _WORKSPACE),
        item_id=_AGENT,
        replace_existing_definition=True,
    )

    assert result["action"] == "updated"
    assert methods == ["GET", "POST"]


def test_new_agent_is_created_after_a_complete_empty_listing() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        payload = {"value": []} if request.method == "GET" else _item()
        return httpx.Response(200, request=request, json=payload)

    result = _ensure(DataAgentManager(_client(handler), _WORKSPACE))

    assert result["id"] == _AGENT
    assert result["action"] == "created"
    assert methods == ["GET", "GET", "POST"]


def test_recoverable_agent_blocks_automatic_creation() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/recoverableItems"):
            return httpx.Response(
                200, request=request, json={"value": [_item(displayName="AGENT")]}
            )
        if request.method == "GET":
            return httpx.Response(200, request=request, json={"value": []})
        return httpx.Response(201, request=request, json=_item())

    with pytest.raises(ValueError, match="recoverable"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))

    assert requests == [
        ("GET", f"/v1/workspaces/{_WORKSPACE}/items"),
        ("GET", f"/v1/workspaces/{_WORKSPACE}/recoverableItems"),
    ]


def test_recoverable_item_of_another_type_blocks_creation_with_same_name() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert "type" not in request.url.params
        if request.method == "POST":
            return httpx.Response(201, request=request, json=_item())
        return httpx.Response(200, request=request, json={"value": [_item(type="Lakehouse")]})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(ValueError, match="recoverable.*Lakehouse"):
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.parametrize("continuation_kind", ["token", "uri"])
def test_recoverable_agent_on_later_page_blocks_direct_creation(continuation_kind) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert "type" not in request.url.params
        if not request.url.params.get("continuationToken"):
            continuation = (
                {"continuationToken": "next"}
                if continuation_kind == "token"
                else {
                    "continuationUri": (
                        f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                        "/recoverableItems?continuationToken=next"
                    )
                }
            )
            return httpx.Response(
                200,
                request=request,
                json={
                    "value": [_item(displayName="unrelated")],
                    **continuation,
                },
            )
        return httpx.Response(200, request=request, json={"value": [_item(displayName="AgEnT")]})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(ValueError, match=f"recoverable.*{_AGENT}"):
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert len(requests) == 2
    assert all(
        request.url.path == f"/v1/workspaces/{_WORKSPACE}/recoverableItems"
        for request in requests
    )


def test_unrelated_recoverable_agents_across_pages_allow_creation() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(201, request=request, json=_item())
        assert "type" not in request.url.params
        if not request.url.params.get("continuationToken"):
            return httpx.Response(
                200,
                request=request,
                json={
                    "value": [_item(displayName="unrelated", type="Lakehouse")],
                    "continuationToken": "next",
                },
            )
        return httpx.Response(
            200, request=request, json={"value": [_item(id=_OTHER_AGENT, displayName="other")]}
        )

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    result = manager.create(
        "agent",
        lakehouse_id=_LAKEHOUSE,
        lakehouse_workspace_id=_WORKSPACE,
        lakehouse_display_name="graph",
    )
    assert result["id"] == _AGENT
    assert [request.method for request in requests] == ["GET", "GET", "POST"]
    assert requests[1].url.params["continuationToken"] == "next"


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({}, TypeError),
        ({"data": []}, TypeError),
        ({"value": None}, TypeError),
        ({"value": [None]}, TypeError),
        ({"value": [_item(id="invalid")]}, ValueError),
        ({"value": [_item(workspaceId=_OTHER_WORKSPACE)]}, ValueError),
        ({"value": [_item(type=None)]}, ValueError),
        ({"value": [], "continuationToken": 123}, TypeError),
        ({"value": [], "continuationToken": ""}, ValueError),
        ({"value": [], "continuationUri": " "}, ValueError),
        (
            {
                "value": [],
                "continuationUri": (
                    "https://api.fabric.microsoft.com/v1/workspaces/"
                    f"{_OTHER_WORKSPACE}/recoverableItems?continuationToken=next"
                ),
            },
            ValueError,
        ),
    ],
)
def test_incomplete_recoverable_listing_blocks_creation(payload, error) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, request=request, json=payload)

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(error):
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert [request.method for request in requests] == ["GET"]


def test_malformed_later_recoverable_page_blocks_creation() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if not request.url.params.get("continuationToken"):
            return httpx.Response(
                200,
                request=request,
                json={"value": [], "continuationToken": "next"},
            )
        return httpx.Response(200, request=request, json={"value": None})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(TypeError, match="Fabric list response"):
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert [request.method for request in requests] == ["GET", "GET"]


@pytest.mark.parametrize(
    "query",
    [
        "continuationToken=next&type=Lakehouse",
        "continuationToken=next&recoverableByMe=true",
        "continuationToken=next&continuationToken=other",
        "type=Lakehouse",
    ],
)
def test_recoverable_continuation_cannot_narrow_or_ambiguate_the_listing(query) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(201, request=request, json=_item())
        if request.url.params.get("continuationToken"):
            return httpx.Response(200, request=request, json={"value": []})
        return httpx.Response(
            200,
            request=request,
            json={
                "value": [],
                "continuationUri": (
                    f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
                    f"/recoverableItems?{query}"
                ),
            },
        )

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(ValueError, match="continuation"):
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert [request.method for request in requests] == ["GET"]


def test_repeated_recoverable_continuation_blocks_creation() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, request=request, json={"value": [], "continuationToken": "next"}
        )

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(RuntimeError, match="continuation repeated"):
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert [request.method for request in requests] == ["GET", "GET"]


def test_recoverable_listing_permission_failure_blocks_creation() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(403, request=request, json={"errorCode": "InsufficientWorkspaceRole"})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises(httpx.HTTPStatusError) as error:
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert error.value.response.status_code == 403
    assert [request.method for request in requests] == ["GET"]


def test_created_agent_name_must_match_requested_name() -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, request=request, json={"value": []})
        return httpx.Response(201, request=request, json=_item(displayName="different"))

    with pytest.raises(ValueError, match="name"):
        _ensure(DataAgentManager(_client(handler), _WORKSPACE))
    assert methods == ["GET", "GET", "POST"]


@pytest.mark.parametrize("operation", ["create", "update", "publish"])
@pytest.mark.parametrize("failure", ["timeout", "server_error"])
def test_agent_mutations_are_not_retried_after_uncertain_failures(operation, failure) -> None:
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "GET" and request.url.path.endswith("/recoverableItems"):
            return httpx.Response(200, request=request, json={"value": []})
        if failure == "timeout":
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(503, request=request, json={"error": "unavailable"})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises((httpx.ReadTimeout, httpx.HTTPStatusError)):
        if operation == "create":
            manager.create(
                "agent",
                lakehouse_id=_LAKEHOUSE,
                lakehouse_workspace_id=_WORKSPACE,
                lakehouse_display_name="graph",
            )
        elif operation == "update":
            manager.update_definition(_AGENT, {"parts": []})
        else:
            manager.publish(_AGENT)
    assert methods == (["GET", "POST"] if operation == "create" else ["POST"])


@pytest.mark.parametrize("include_location", [True, False])
def test_agent_creation_reads_operation_result_using_the_initial_operation_id(
    include_location,
) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/recoverableItems"):
            return httpx.Response(200, request=request, json={"value": []})
        if request.method == "POST":
            headers = {"x-ms-operation-id": _OPERATION, "Retry-After": "0"}
            if include_location:
                headers["Location"] = f"https://api.fabric.microsoft.com/v1/operations/{_OPERATION}"
            return httpx.Response(
                202,
                request=request,
                headers=headers,
            )
        if request.url.path.endswith("/result"):
            return httpx.Response(200, request=request, json=_item())
        return httpx.Response(200, request=request, json={"status": "Succeeded"})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    result = manager.create(
        "agent",
        lakehouse_id=_LAKEHOUSE,
        lakehouse_workspace_id=_WORKSPACE,
        lakehouse_display_name="graph",
    )
    assert result["id"] == _AGENT
    assert requests == [
        ("GET", f"/v1/workspaces/{_WORKSPACE}/recoverableItems"),
        ("POST", f"/v1/workspaces/{_WORKSPACE}/items"),
        ("GET", f"/v1/operations/{_OPERATION}"),
        ("GET", f"/v1/operations/{_OPERATION}/result"),
    ]


@pytest.mark.parametrize("operation_id", [None, "invalid", "00000000-0000-0000-0000-000000000000"])
def test_agent_creation_fails_closed_when_operation_result_is_unavailable(operation_id) -> None:
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/recoverableItems"):
            return httpx.Response(200, request=request, json={"value": []})
        if request.method == "POST":
            headers = {
                "Location": f"https://api.fabric.microsoft.com/v1/operations/{_OPERATION}",
                "Retry-After": "0",
            }
            if operation_id is not None:
                headers["x-ms-operation-id"] = operation_id
            return httpx.Response(202, request=request, headers=headers)
        return httpx.Response(200, request=request, json={"status": "Succeeded"})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    with pytest.raises((ValueError, RuntimeError), match="result|operation ID"):
        manager.create(
            "agent",
            lakehouse_id=_LAKEHOUSE,
            lakehouse_workspace_id=_WORKSPACE,
            lakehouse_display_name="graph",
        )
    assert paths == [
        f"/v1/workspaces/{_WORKSPACE}/recoverableItems",
        f"/v1/workspaces/{_WORKSPACE}/items",
        f"/v1/operations/{_OPERATION}",
    ]


def test_definition_update_accepts_a_succeeded_operation_without_a_result() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(
                202,
                request=request,
                headers={
                    "Location": f"https://api.fabric.microsoft.com/v1/operations/{_OPERATION}",
                    "x-ms-operation-id": _OPERATION,
                    "Retry-After": "0",
                },
            )
        return httpx.Response(200, request=request, json={"status": "Succeeded"})

    manager = DataAgentManager(_client(handler), _WORKSPACE)
    assert manager.update_definition(_AGENT, {"parts": []}) == {"status": "Succeeded"}
    assert requests == [
        ("POST", f"/v1/workspaces/{_WORKSPACE}/items/{_AGENT}/updateDefinition"),
        ("GET", f"/v1/operations/{_OPERATION}"),
    ]
