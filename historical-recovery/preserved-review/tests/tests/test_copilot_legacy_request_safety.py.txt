"""Fail closed when legacy Copilot cannot honor request continuity."""

from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_api_copilot_investigation import HEADERS, StubAgent, _context

from api.app import create_app
from api.routers import copilot


@pytest.mark.parametrize("canonical", [False, True])
@pytest.mark.parametrize(
    "continuity",
    [
        {"request_key": "req-1800000000000-" + "a" * 32},
        {
            "request_key": "req-1800000000000-" + "a" * 32,
            "thread_id": "thr-" + "b" * 32,
            "expected_thread_revision": 1,
        },
    ],
)
def test_unavailable_continuity_is_rejected_before_provider_dispatch(
    tmp_path, monkeypatch, canonical, continuity
):
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: canonical)
    deterministic = Mock(side_effect=AssertionError("deterministic provider dispatched"))
    canonical_provider = Mock(side_effect=AssertionError("canonical provider dispatched"))
    monkeypatch.setattr(copilot, "run_investigation", deterministic)
    monkeypatch.setattr(copilot, "_investigate_via_canonical", canonical_provider)
    client = TestClient(create_app(_context(tmp_path, StubAgent())), raise_server_exceptions=False)

    for _ in range(2):
        response = client.post(
            "/api/v1/copilot/investigate",
            json={"question": "Synthetic question", **continuity},
            headers=HEADERS,
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "provider_unavailable"
        assert "no provider work was dispatched for this attempt" in response.json()["error"]["message"]
        assert "Earlier requests may have completed." in response.json()["error"]["message"]

    deterministic.assert_not_called()
    canonical_provider.assert_not_called()


@pytest.mark.parametrize(
    "continuity",
    [
        {"request_key": ""},
        {"thread_id": "thr-" + "b" * 32},
        {"expected_thread_revision": 1},
        {
            "request_key": "req-1800000000000-" + "a" * 32,
            "thread_id": "thr-" + "b" * 32,
            "expected_thread_revision": True,
        },
    ],
)
def test_invalid_continuity_is_rejected_before_provider_dispatch(
    tmp_path, monkeypatch, continuity
):
    deterministic = Mock(side_effect=AssertionError("provider dispatched"))
    monkeypatch.setattr(copilot, "run_investigation", deterministic)
    client = TestClient(create_app(_context(tmp_path, StubAgent())), raise_server_exceptions=False)
    response = client.post(
        "/api/v1/copilot/investigate",
        json={"question": "Synthetic question", **continuity},
        headers=HEADERS,
    )
    assert response.status_code in {400, 422}
    deterministic.assert_not_called()


def test_unkeyed_legacy_request_still_dispatches(tmp_path, monkeypatch):
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: False)
    agent = StubAgent()
    client = TestClient(create_app(_context(tmp_path, agent)), raise_server_exceptions=False)

    response = client.post(
        "/api/v1/copilot/investigate",
        json={"question": "Tell me about Retail Banking"},
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert len(agent.calls) == 1


def test_unkeyed_canonical_request_still_dispatches(tmp_path, monkeypatch):
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    canonical_provider = Mock(return_value={"data": {"result": "ok"}})
    monkeypatch.setattr(copilot, "_investigate_via_canonical", canonical_provider)
    client = TestClient(create_app(_context(tmp_path, StubAgent())), raise_server_exceptions=False)

    response = client.post(
        "/api/v1/copilot/investigate",
        json={"question": "Synthetic question"},
        headers=HEADERS,
    )

    assert response.status_code == 200
    canonical_provider.assert_called_once()
