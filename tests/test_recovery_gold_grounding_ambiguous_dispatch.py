from __future__ import annotations

import httpx
import pytest

from fabric.gold_grounding_client import GoldGroundingUnavailable, query_gold_grounding


@pytest.mark.parametrize("failure", ["read-timeout", "gateway-timeout"])
def test_ambiguous_query_failure_does_not_dispatch_again(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    calls = []

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        calls.append((url, kwargs))
        request = httpx.Request("POST", url)
        if len(calls) > 1:
            return httpx.Response(200, request=request, json={"result": {"content": []}})
        if failure == "read-timeout":
            raise httpx.ReadTimeout("response not received", request=request)
        return httpx.Response(504, request=request)

    sleeps = []
    monkeypatch.setattr("fabric.gold_grounding_client.httpx.post", fake_post)
    monkeypatch.setattr("fabric.gold_grounding_client.time.sleep", sleeps.append)

    with pytest.raises(GoldGroundingUnavailable):
        query_gold_grounding(
            workspace_id="workspace",
            data_agent_id="agent",
            tool_name="gold_tool",
            question="question",
            token="synthetic-token",
        )

    assert len(calls) == 1
    assert sleeps == []
