"""Offline regressions for Data Agent resolution failures."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from fabric.data_agent_manager import DataAgentManager, ensure_data_agent

_WORKSPACE = "11111111-1111-4111-8111-111111111111"
_AGENT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_OTHER_AGENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_LAKEHOUSE = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_ITEM = {"id": _AGENT, "displayName": "agent", "type": "DataAgent", "workspaceId": _WORKSPACE}


class _FakeClient:
    def __init__(self, *, items: tuple[dict[str, Any], ...] = (), fail_after_items: bool = False):
        self.items = items
        self.fail_after_items = fail_after_items
        self.calls: list[tuple[str, str, object]] = []

    def request(self, method: str, path: str, **kwargs: object) -> dict[str, Any]:
        self.calls.append((method, path, kwargs))
        if method != "GET":
            pytest.fail("resolution failure must not write an agent")
        request = httpx.Request("GET", "https://fabric.example.invalid/item")
        response = httpx.Response(404, request=request)
        raise httpx.HTTPStatusError("synthetic missing item", request=request, response=response)

    def iter_items(
        self, path: str, *, params: object = None, strict_items_response: bool = False
    ) -> Iterator[dict[str, Any]]:
        assert strict_items_response
        self.calls.append(("LIST", path, params))
        yield from self.items
        if self.fail_after_items:
            raise TypeError("synthetic incomplete listing")


def _ensure(client: _FakeClient, *, item_id: str = "") -> dict[str, Any]:
    return ensure_data_agent(
        DataAgentManager(client, _WORKSPACE),
        display_name="agent",
        lakehouse_id=_LAKEHOUSE,
        lakehouse_workspace_id=_WORKSPACE,
        lakehouse_display_name="graph",
        item_id=item_id,
    )


def test_missing_configured_agent_does_not_fall_back_to_name_or_create():
    client = _FakeClient()
    with pytest.raises(httpx.HTTPStatusError):
        _ensure(client, item_id=_AGENT)
    assert client.calls == [
        ("GET", f"/workspaces/{_WORKSPACE}/items/{_AGENT}", {}),
    ]


def test_duplicate_named_agents_do_not_trigger_definition_update():
    client = _FakeClient(items=(_ITEM, {**_ITEM, "id": _OTHER_AGENT}))
    with pytest.raises(ValueError, match="Multiple Fabric data agents"):
        _ensure(client)
    assert client.calls == [
        ("LIST", f"/workspaces/{_WORKSPACE}/items", {"type": "DataAgent"}),
    ]


def test_incomplete_listing_after_match_does_not_update_or_create():
    client = _FakeClient(items=(_ITEM,), fail_after_items=True)
    with pytest.raises(TypeError, match="synthetic incomplete listing"):
        _ensure(client)
    assert client.calls == [
        ("LIST", f"/workspaces/{_WORKSPACE}/items", {"type": "DataAgent"}),
    ]
