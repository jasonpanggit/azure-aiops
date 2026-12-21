"""Synthetic, in-memory tests for Fabric's workspace item-list contract."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from fabric.data_agent_manager import DataAgentManager, ensure_data_agent
from fabric.fabric_client import FabricClient

_WORKSPACE = "11111111-1111-4111-8111-111111111111"
_AGENT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_LAKEHOUSE = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_ITEM = {"id": _AGENT, "displayName": "agent", "type": "DataAgent", "workspaceId": _WORKSPACE}


class _MemoryClient(FabricClient):
    def __init__(self, pages: list[dict[str, Any]]):
        self.pages = iter(pages)
        self.calls: list[tuple[str, str, object]] = []
        self.base_url = "https://api.fabric.microsoft.com/v1"
        self._base = httpx.URL(self.base_url)
        self._origin = self._url_origin(self._base)

    def request(self, method: str, path: str, **kwargs: object) -> dict[str, Any]:
        self.calls.append((method, path, kwargs))
        if method == "GET":
            return next(self.pages)
        if path.endswith("/getDefinition"):
            return {"definition": {"parts": []}}
        return _ITEM


def _ensure(client: _MemoryClient) -> dict[str, Any]:
    return ensure_data_agent(
        DataAgentManager(client, _WORKSPACE),
        display_name="agent",
        lakehouse_id=_LAKEHOUSE,
        lakehouse_workspace_id=_WORKSPACE,
        lakehouse_display_name="graph",
    )


@pytest.mark.parametrize(
    "page",
    [
        {},
        {"value": None},
        {"value": None, "data": []},
        {"data": []},
        {"value": "invalid"},
        {"value": {}},
        {"value": [None]},
        {"value": [_ITEM, "invalid"]},
        {"value": [{"id": _AGENT}]},
        {"value": [{**_ITEM, "displayName": None}]},
        {"value": [{**_ITEM, "displayName": ""}]},
        {"value": [{**_ITEM, "displayName": "  "}]},
        {"value": [{**_ITEM, "displayName": 123}]},
        {"value": [{"displayName": "other", "type": "DataAgent", "workspaceId": _WORKSPACE}]},
        {"value": [{**_ITEM, "id": "not-a-uuid", "displayName": "other"}]},
        {"value": [{**_ITEM, "id": "00000000-0000-0000-0000-000000000000"}]},
        {"value": [{key: value for key, value in _ITEM.items() if key != "type"}]},
        {"value": [{**_ITEM, "type": "Notebook"}]},
        {"value": [{key: value for key, value in _ITEM.items() if key != "workspaceId"}]},
        {"value": [{**_ITEM, "workspaceId": "22222222-2222-4222-8222-222222222222"}]},
        {"value": [], "continuationToken": 0},
        {"value": [], "continuationUri": []},
    ],
)
def test_invalid_item_page_fails_before_creation_or_update(page):
    client = _MemoryClient([page])
    with pytest.raises(TypeError, match="Fabric item list"):
        _ensure(client)
    assert [call[0] for call in client.calls] == ["GET"]


@pytest.mark.parametrize("first_items", [[], [_ITEM]])
def test_invalid_later_page_fails_before_creation_or_update(first_items):
    client = _MemoryClient([
        {"value": first_items, "continuationToken": "synthetic-next"},
        {"value": None},
    ])
    with pytest.raises(TypeError, match="Fabric item list"):
        _ensure(client)
    assert [call[0] for call in client.calls] == ["GET", "GET"]


@pytest.mark.parametrize(
    "continuation",
    [{}, {"continuationToken": None, "continuationUri": None}, {"continuationToken": ""}],
)
def test_valid_empty_items_still_allow_existing_create_behavior(continuation):
    client = _MemoryClient([{"value": [], **continuation}])
    assert _ensure(client)["action"] == "created"
    assert [call[0] for call in client.calls] == ["GET", "POST"]


def test_valid_paginated_match_still_updates_existing_definition():
    client = _MemoryClient([
        {"value": [], "continuationToken": "synthetic-next"},
        {"value": [_ITEM]},
    ])
    assert _ensure(client)["action"] == "resolved"
    assert [call[0] for call in client.calls] == ["GET", "GET", "POST", "POST"]
    assert client.calls[1][2] == {
        "params": {"type": "DataAgent", "continuationToken": "synthetic-next"}
    }
    assert client.calls[-2][1].endswith("/getDefinition")
    assert client.calls[-1][1].endswith("/updateDefinition")


def test_uri_only_continuation_retains_filter_without_double_encoding():
    uri = (
        f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
        "?continuationToken=LDEsMTAwMDAwLDA%3D"
    )
    client = _MemoryClient([
        {"value": [], "continuationUri": uri},
        {"value": [_ITEM]},
    ])
    assert _ensure(client)["action"] == "resolved"
    assert client.calls[1] == (
        "GET",
        f"/workspaces/{_WORKSPACE}/items",
        {"params": {"type": "DataAgent", "continuationToken": "LDEsMTAwMDAwLDA="}},
    )


@pytest.mark.parametrize(
    "uri,token",
    [
        ("https://attacker.invalid/items?continuationToken=next", None),
        (
            (
                "https://api.fabric.microsoft.com/v1/workspaces/"
                "22222222-2222-4222-8222-222222222222/items?continuationToken=next"
            ),
            None,
        ),
        (
            (
                f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
                "?continuationToken=next&type=Notebook"
            ),
            None,
        ),
        (
            (
                f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
                "?continuationToken=next&continuationToken=other"
            ),
            None,
        ),
        (
            (f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
             "?continuationToken=next"),
            "other",
        ),
        (
            (f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
             "?continuationToken=next"),
            "",
        ),
        (
            (f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
             "?continuationToken=next&unexpected=value"),
            None,
        ),
        (
            (f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
             "?continuationToken=%FF"),
            None,
        ),
        (
            (f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
             "?continuationToken=%zz"),
            None,
        ),
    ],
)
def test_invalid_continuation_does_not_query_other_collection_or_mutate(uri, token):
    client = _MemoryClient([
        {"value": [], "continuationToken": token, "continuationUri": uri},
        {"value": []},
    ])
    with pytest.raises(ValueError, match="continuation"):
        _ensure(client)
    assert [call[0] for call in client.calls] == ["GET"]


def test_repeated_token_can_advance_and_keeps_filter_until_complete():
    client = _MemoryClient([
        {"value": [], "continuationToken": "next"},
        {"value": [_ITEM], "continuationToken": "next"},
        {"value": []},
    ])
    assert _ensure(client)["action"] == "resolved"
    assert [call[0] for call in client.calls] == ["GET", "GET", "GET", "POST", "POST"]
    for call in client.calls[1:3]:
        assert call[2] == {"params": {"type": "DataAgent", "continuationToken": "next"}}


@pytest.mark.parametrize("token", ["%FF", "%zz"])
def test_invalid_encoded_token_does_not_mutate(token):
    client = _MemoryClient([{"value": [], "continuationToken": token}, {"value": []}])
    with pytest.raises(ValueError, match="continuation"):
        _ensure(client)
    assert [call[0] for call in client.calls] == ["GET"]


@pytest.mark.parametrize("first_items", [[], [_ITEM]])
def test_notebook_on_later_page_prevents_create_or_update(first_items):
    client = _MemoryClient([
        {"value": first_items, "continuationToken": "next"},
        {"value": [{**_ITEM, "type": "Notebook"}]},
    ])
    with pytest.raises(TypeError, match="Fabric item list"):
        _ensure(client)
    assert [call[0] for call in client.calls] == ["GET", "GET"]


def test_encoded_token_is_not_double_encoded_and_keeps_filter():
    client = _MemoryClient([
        {"value": [], "continuationToken": "LDEsMTAwMDAwLDA%3D"},
        {"value": [_ITEM]},
    ])
    assert _ensure(client)["action"] == "resolved"
    params = client.calls[1][2]["params"]
    assert params == {"type": "DataAgent", "continuationToken": "LDEsMTAwMDAwLDA="}
    assert "continuationToken=LDEsMTAwMDAwLDA%3D" in str(httpx.QueryParams(params))


def test_encoded_uri_and_token_agree_and_keep_filter():
    uri = (
        f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
        "?continuationToken=LDEsMTAwMDAwLDA%3D"
    )
    client = _MemoryClient([
        {"value": [], "continuationToken": "LDEsMTAwMDAwLDA%3D", "continuationUri": uri},
        {"value": [_ITEM]},
    ])
    assert _ensure(client)["action"] == "resolved"
    assert client.calls[1] == (
        "GET",
        f"/workspaces/{_WORKSPACE}/items",
        {"params": {"type": "DataAgent", "continuationToken": "LDEsMTAwMDAwLDA="}},
    )


def test_token_after_uri_uses_original_collection_and_filter():
    uri = (
        f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}/items"
        "?continuationToken=first"
    )
    client = _MemoryClient([
        {"value": [], "continuationUri": uri},
        {"value": [], "continuationToken": "second"},
        {"value": [_ITEM]},
    ])
    assert _ensure(client)["action"] == "resolved"
    assert client.calls[2] == (
        "GET",
        f"/workspaces/{_WORKSPACE}/items",
        {"params": {"type": "DataAgent", "continuationToken": "second"}},
    )


def test_direct_item_lookup_accepts_matching_metadata():
    client = _MemoryClient([_ITEM])
    assert DataAgentManager(client, _WORKSPACE).resolve(item_id=_AGENT) == _ITEM
    assert [call[0] for call in client.calls] == ["GET"]


def test_direct_item_lookup_rejects_invalid_id_before_request():
    client = _MemoryClient([])
    with pytest.raises(ValueError, match="Fabric item ID"):
        DataAgentManager(client, _WORKSPACE).resolve(item_id="../other")
    assert client.calls == []


@pytest.mark.parametrize("item", [
    {**_ITEM, "id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"},
    {**_ITEM, "type": "Notebook"},
    {**_ITEM, "workspaceId": "22222222-2222-4222-8222-222222222222"},
])
def test_direct_item_lookup_rejects_mismatched_metadata(item):
    client = _MemoryClient([item])
    with pytest.raises((TypeError, ValueError), match="Fabric.*item"):
        DataAgentManager(client, _WORKSPACE).resolve(item_id=_AGENT)
    assert [call[0] for call in client.calls] == ["GET"]
