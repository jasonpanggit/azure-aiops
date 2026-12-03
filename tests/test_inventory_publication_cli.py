from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from fabric.graph_refresh import (
    GraphRefreshAmbiguousError,
    GraphRefresher,
    GraphRefreshError,
)
from intelligence.inventory import publication_cli
from storage.locking import RunLock
from storage.onelake_documents import OneLakeDocumentStore

WORKSPACE = "2c1fea36-104d-4c26-86db-12e09e432b41"
GRAPH = "e4aa8669-82d3-4ef4-9241-47252fca23fd"
JOB = "7b0f4d58-1111-4222-8333-444455556666"
LOCATION = (
    f"https://api.fabric.microsoft.com/v1/workspaces/{WORKSPACE}/items/{GRAPH}"
    f"/jobs/instances/{JOB}"
)


def _configure(monkeypatch, tmp_path):
    monkeypatch.setenv("AIOPS_CONFIG_PATH", "/app/config.yaml")
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", "/app/fabric.yaml")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", "abfss://workspace/registry")
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", raising=False)
    monkeypatch.delenv("AIOPS_INVENTORY_PUBLICATION_MODE", raising=False)
    monkeypatch.delenv("AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", raising=False)
    monkeypatch.setattr(
        publication_cli.ConnectorConfig,
        "load",
        lambda _path: publication_cli.ConnectorConfig(output_dir=tmp_path),
    )


def _result(status="completed", publication_status="completed", source="activation-1"):
    return {
        "status": status,
        "connections": {
            "test": {"status": status, "error": "private-provider-detail"},
        },
        "fabric_publication": {
            "status": publication_status,
            "sourceRunId": source,
            "fabricTables": ["inventory"],
        },
    }


def _terminal_intent(phase):
    state = {
        "phase": phase,
        "revision": 2 if phase == "rejected" else 3,
        "owner": "previous-run",
        "sourceRunId": "activation-1",
        "workspaceId": WORKSPACE,
        "graphModelId": GRAPH,
    }
    if phase == "rejected":
        state["httpStatus"] = 429
    else:
        state["status"] = "Completed" if phase == "completed" else "Failed"
        state["jobInstanceId"] = JOB
    return state


class _Refresher:
    def __init__(self, events, outcome=None):
        self.events = events
        self.outcome = outcome

    def assert_ready(self):
        self.events.append(("preflight",))

    def refresh(self, *, source_run_id):
        self.events.append(("refresh", source_run_id))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome or {"status": "Completed"}


def test_job_requires_explicit_publication_roots(monkeypatch):
    for name in ("AIOPS_CONFIG_PATH", "AIOPS_FABRIC_CONFIG", "AIOPS_CONNECTION_HOME"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="Missing inventory publication configuration"):
        publication_cli.main()


def test_job_uses_one_lease_and_refreshes_only_published_generation(
    monkeypatch, capsys, tmp_path
):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv(
        "AIOPS_INVENTORY_PUBLICATION_MODE", "legacy_full_sync_rollback"
    )
    events = []
    refresher = _Refresher(events)

    def factory(root, guard):
        assert root == "abfss://workspace/registry"
        guard()
        return refresher

    def refresh(config, **kwargs):
        assert config.output_dir == tmp_path
        assert kwargs["fabric_config_path"] == "/app/fabric.yaml"
        assert kwargs["registry_root"] == "abfss://workspace/registry"
        assert kwargs["connection_id"] == ""
        assert kwargs["discovery_mode"] == "scheduled"
        kwargs["assert_lock_held"]()
        with pytest.raises(RuntimeError, match="already running"), RunLock(tmp_path):
            pass
        events.append(("publication",))
        return _result()

    monkeypatch.setattr(publication_cli, "_graph_refresher", factory)
    monkeypatch.setattr(publication_cli, "_run_inventory_refresh_locked", refresh)
    assert publication_cli.main() == 0
    output = capsys.readouterr().out
    summary = json.loads(output)
    assert events == [
        ("preflight",), ("publication",), ("refresh", "activation-1"),
    ]
    assert summary["source_generation"] == "activation-1"
    assert summary["connections"] == {"test": "completed"}
    assert summary["graph_refresh"]["status"] == "Completed"
    assert "private-provider-detail" not in output
    with RunLock(tmp_path):
        pass


def test_product_job_defaults_to_product_then_refreshes_domain_and_graph(
    monkeypatch, capsys, tmp_path
):
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )

    load_config = publication_cli.ConnectorConfig.load
    _configure(monkeypatch, tmp_path)
    events = []
    refresher = _Refresher(events)
    monkeypatch.setenv(
        "AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", "activation-history_1"
    )
    config_path = tmp_path / "connector.yaml"
    config_path.write_text("azure:\n  identity_source: arg\n")
    monkeypatch.setenv("AIOPS_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("AIOPS_CONNECTOR_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("AIOPS_IDENTITY_SOURCE", "inventory")
    monkeypatch.setattr(publication_cli.ConnectorConfig, "load", load_config)
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", WORKSPACE)
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", GRAPH)
    monkeypatch.setattr(
        publication_cli, "_graph_refresher", lambda *_args: refresher
    )

    def refresh(config, **kwargs):
        assert config.identity_source == "inventory"
        assert kwargs["publication_mode"] == "product"
        events.append(("publication",))
        result = _result()
        result["combined_manifest"] = {"runId": "activation-1"}
        result["fabric_publication"]["fabricTables"] = [
            item.physical_name for item in inventory_product_table_contracts()
        ]
        result["fabric_publication"]["inventoryProduct"] = {
            "status": "completed", "generationId": "activation-1"
        }
        return result

    def refresh_domain(config, **kwargs):
        assert config.output_dir == tmp_path
        assert config.identity_source == "inventory"
        assert kwargs["fabric_config_path"] == "/app/fabric.yaml"
        assert kwargs["registry_root"] == "abfss://workspace/registry"
        assert kwargs["graph_refresher"] is refresher
        assert kwargs["combined_bootstrap_generation"] == "activation-history_1"
        kwargs["assert_lock_held"]()
        events.append(("domain_refresh",))
        return {
            "status": "completed",
            "inventory_source_run": "activation-1",
            "source_generation": "domain-1",
            "fabric_tables": ["domain_table"],
            "graph_refresh": {"status": "Completed"},
        }

    monkeypatch.setattr(publication_cli, "_run_inventory_refresh_locked", refresh)
    monkeypatch.setattr(publication_cli, "run_domain_refresh_locked", refresh_domain)
    assert publication_cli.main() == 0
    summary = json.loads(capsys.readouterr().out)
    assert events == [("preflight",), ("publication",), ("domain_refresh",)]
    assert summary["publication_status"] == "completed"
    assert summary["source_generation"] == "activation-1"
    assert summary["domain_refresh"]["source_generation"] == "domain-1"
    assert summary["graph_refresh"]["status"] == "Completed"


def test_product_bootstrap_rejects_arg_identity_before_publication(monkeypatch, tmp_path):
    load_config = publication_cli.ConnectorConfig.load
    _configure(monkeypatch, tmp_path)
    config_path = tmp_path / "connector.yaml"
    config_path.write_text("azure:\n  identity_source: arg\n")
    monkeypatch.setenv("AIOPS_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("AIOPS_IDENTITY_SOURCE", "arg")
    monkeypatch.setattr(publication_cli.ConnectorConfig, "load", load_config)
    monkeypatch.setenv("AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", "activation-history_1")
    monkeypatch.setattr(
        publication_cli,
        "_run_inventory_refresh_locked",
        lambda *_args, **_kwargs: pytest.fail("unexpected publication"),
    )
    with pytest.raises(ValueError, match="set AIOPS_IDENTITY_SOURCE=inventory"):
        publication_cli.main()


def test_product_job_rejects_an_incomplete_receipt(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("AIOPS_INVENTORY_PUBLICATION_MODE", "product")
    monkeypatch.setattr(
        publication_cli, "_run_inventory_refresh_locked", lambda *_args, **_kwargs: _result()
    )
    with pytest.raises(RuntimeError, match="invalid receipt"):
        publication_cli.main()


def test_invalid_publication_mode_fails_before_acquisition(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("AIOPS_INVENTORY_PUBLICATION_MODE", "invalid")
    monkeypatch.setattr(
        publication_cli,
        "_run_inventory_refresh_locked",
        lambda *_args, **_kwargs: pytest.fail("unexpected acquisition"),
    )
    with pytest.raises(ValueError, match="Unknown inventory publication mode"):
        publication_cli.main()


@pytest.mark.parametrize(
    ("status", "publication_status", "source"),
    [
        ("partial", "completed", "activation-1"),
        ("completed", "incomplete_source", "activation-1"),
        ("failed", None, None),
        ("completed", "completed", None),
        ("completed", "completed", " "),
    ],
)
def test_job_does_not_refresh_after_unverified_publication(
    monkeypatch, capsys, tmp_path, status, publication_status, source
):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv(
        "AIOPS_INVENTORY_PUBLICATION_MODE", "legacy_full_sync_rollback"
    )
    events = []
    monkeypatch.setattr(
        publication_cli, "_graph_refresher", lambda *_args: _Refresher(events)
    )
    monkeypatch.setattr(
        publication_cli,
        "_run_inventory_refresh_locked",
        lambda *_args, **_kwargs: _result(status, publication_status, source),
    )
    assert publication_cli.main() == 1
    assert events == [("preflight",)]
    summary = json.loads(capsys.readouterr().out)
    if status == publication_status == "completed":
        assert summary["graph_refresh"]["reason"] == "graph_refresh_missing_source_run"


@pytest.mark.parametrize(
    ("error", "status", "review"),
    [
        (GraphRefreshError("graph_refresh_failed"), "failed", False),
        (GraphRefreshAmbiguousError("graph_refresh_poll_failure"), "ambiguous", True),
    ],
)
def test_graph_failure_fails_the_job_without_hiding_publication(
    monkeypatch, capsys, tmp_path, error, status, review
):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv(
        "AIOPS_INVENTORY_PUBLICATION_MODE", "legacy_full_sync_rollback"
    )
    events = []
    monkeypatch.setattr(
        publication_cli, "_graph_refresher", lambda *_args: _Refresher(events, error)
    )
    monkeypatch.setattr(
        publication_cli, "_run_inventory_refresh_locked", lambda *_args, **_kwargs: _result()
    )
    assert publication_cli.main() == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["publication_status"] == "completed"
    assert summary["graph_refresh"] == {
        "status": status,
        "operator_review_required": review,
        "reason": str(error),
    }


def test_unresolved_intent_blocks_before_acquisition(monkeypatch, capsys, tmp_path):
    _configure(monkeypatch, tmp_path)

    class Blocked:
        def assert_ready(self):
            raise GraphRefreshAmbiguousError("graph_refresh_unresolved_intent")

    def unexpected(*_args, **_kwargs):
        pytest.fail("Acquisition must not start with an unresolved graph refresh")

    monkeypatch.setattr(publication_cli, "_graph_refresher", lambda *_args: Blocked())
    monkeypatch.setattr(publication_cli, "_run_inventory_refresh_locked", unexpected)
    assert publication_cli.main() == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "blocked"
    assert summary["publication_status"] == "not_started"
    assert summary["graph_refresh"]["operator_review_required"] is True
    with RunLock(tmp_path):
        pass


def test_partial_graph_configuration_stops_before_acquisition(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", WORKSPACE)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Acquisition must not start with incomplete graph settings")

    monkeypatch.setattr(publication_cli, "_run_inventory_refresh_locked", unexpected)
    with pytest.raises(ValueError, match="requires both"):
        publication_cli.main()


@pytest.mark.parametrize("contents", ["{invalid json", "[]"])
def test_unreadable_graph_intent_stops_before_acquisition(
    monkeypatch, tmp_path, contents
):
    _configure(monkeypatch, tmp_path)
    root = tmp_path / "registry"
    state = root / "graph-refresh" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(contents, encoding="utf-8")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", str(root))
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", WORKSPACE)
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", GRAPH)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Unreadable graph intent must stop acquisition")

    monkeypatch.setattr(publication_cli, "_run_inventory_refresh_locked", unexpected)
    with pytest.raises((ValueError, TypeError)):
        publication_cli.main()
    assert state.read_text(encoding="utf-8") == contents
    with RunLock(tmp_path):
        pass


@pytest.mark.parametrize(
    "state",
    [
        {},
        {"revision": 1},
        {"phase": None, "revision": 1},
        {"phase": [], "revision": 1},
        {"phase": "unknown", "revision": 1},
        {"phase": "completed"},
        {"phase": "completed", "revision": 0},
        {"phase": "completed", "revision": True},
        {"phase": "completed", "revision": 1},
        {**_terminal_intent("completed"), "jobInstanceId": "invalid"},
        {**_terminal_intent("completed"), "sourceRunId": ""},
        {**_terminal_intent("completed"), "workspaceId": "invalid"},
        {**_terminal_intent("failed"), "status": "Completed"},
        {**_terminal_intent("rejected"), "httpStatus": 202},
    ],
)
def test_invalid_graph_intent_blocks_before_acquisition(monkeypatch, capsys, tmp_path, state):
    _configure(monkeypatch, tmp_path)
    root = tmp_path / "registry"
    path = root / "graph-refresh" / "state.json"
    path.parent.mkdir(parents=True)
    original = json.dumps(state)
    path.write_text(original, encoding="utf-8")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", str(root))
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", WORKSPACE)
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", GRAPH)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Invalid graph intent must stop acquisition")

    monkeypatch.setattr(publication_cli, "_run_inventory_refresh_locked", unexpected)
    assert publication_cli.main() == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["publication_status"] == "not_started"
    assert summary["graph_refresh"] == {
        "status": "ambiguous",
        "operator_review_required": True,
        "reason": "graph_refresh_invalid_intent",
    }
    assert path.read_text(encoding="utf-8") == original
    with RunLock(tmp_path):
        pass


@pytest.mark.parametrize("phase", [None, "completed", "failed", "rejected"])
def test_graph_preflight_allows_absent_or_terminal_intent(tmp_path, phase):
    store = OneLakeDocumentStore(tmp_path)
    if phase is not None:
        store.write(
            "graph-refresh/state.json", _terminal_intent(phase), expected_revision=0
        )
    refresher = GraphRefresher(
        SimpleNamespace(get_token=lambda *_: pytest.fail("Preflight must not acquire a token")),
        workspace_id=WORKSPACE,
        graph_model_id=GRAPH,
        state_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(
            lambda _request: pytest.fail("Preflight must not call Fabric")
        )),
    )
    refresher.assert_ready()


def test_unavailable_graph_state_stops_before_acquisition(monkeypatch, tmp_path):
    from azure.core.exceptions import ResourceNotFoundError

    _configure(monkeypatch, tmp_path)
    error = ResourceNotFoundError("unavailable")
    error.status_code = 404
    error.error_code = "CapacityNotActive"

    def unavailable():
        raise error

    store = OneLakeDocumentStore(tmp_path / "registry")
    store.is_remote = True
    store._base = "registry"
    store._file_system_client = SimpleNamespace(
        get_file_client=lambda _path: SimpleNamespace(get_file_properties=unavailable)
    )

    def refresher(_root, guard):
        return GraphRefresher(
            SimpleNamespace(get_token=lambda *_: pytest.fail("No token expected")),
            workspace_id=WORKSPACE,
            graph_model_id=GRAPH,
            state_store=store,
            http_client=httpx.Client(),
            guard=guard,
        )

    monkeypatch.setattr(publication_cli, "_graph_refresher", refresher)
    monkeypatch.setattr(
        publication_cli,
        "_run_inventory_refresh_locked",
        lambda *_args, **_kwargs: pytest.fail("Unavailable state must stop acquisition"),
    )
    with pytest.raises(ResourceNotFoundError) as raised:
        publication_cli.main()
    assert raised.value is error
    with RunLock(tmp_path):
        pass


@pytest.mark.parametrize("post_status", [202, 429])
def test_recorded_failure_or_rejection_allows_later_preflight(tmp_path, post_status):
    store = OneLakeDocumentStore(tmp_path)

    def handler(request):
        if request.method == "POST":
            return httpx.Response(
                post_status, headers={"Location": LOCATION, "Retry-After": "1"}
            )
        return httpx.Response(200, json={"id": JOB, "status": "Failed"})

    refresher = GraphRefresher(
        SimpleNamespace(get_token=lambda *_: SimpleNamespace(token="private-token")),
        workspace_id=WORKSPACE,
        graph_model_id=GRAPH,
        state_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _: None,
    )
    with pytest.raises(GraphRefreshError):
        refresher.refresh(source_run_id="activation-1")
    refresher.assert_ready()


def test_lease_loss_after_graph_refresh_is_not_success(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv(
        "AIOPS_INVENTORY_PUBLICATION_MODE", "legacy_full_sync_rollback"
    )
    events = []
    monkeypatch.setattr(
        publication_cli, "_graph_refresher", lambda *_args: _Refresher(events)
    )
    monkeypatch.setattr(
        publication_cli, "_run_inventory_refresh_locked", lambda *_args, **_kwargs: _result()
    )
    original = RunLock.assert_held

    def assert_held(lock):
        if ("refresh", "activation-1") in events:
            raise RuntimeError("lease lost")
        original(lock)

    monkeypatch.setattr(RunLock, "assert_held", assert_held)
    with pytest.raises(RuntimeError, match="lease lost"):
        publication_cli.main()


def test_lease_loss_during_terminal_commit_preserves_requested_intent(
    monkeypatch, tmp_path
):
    import storage.onelake_documents as documents

    store = OneLakeDocumentStore(tmp_path)
    original_publish = documents._publish_local_bytes_atomic
    lost = False

    def guard():
        if lost:
            raise RuntimeError("lease lost")

    def publish(path, body, *, create_only, name, before_commit=None):
        if json.loads(body)["phase"] == "completed":
            guard_commit = before_commit

            def lose_before_commit():
                nonlocal lost
                lost = True
                if guard_commit is not None:
                    guard_commit()

            before_commit = lose_before_commit
        return original_publish(
            path, body, create_only=create_only, name=name, before_commit=before_commit
        )

    def handler(request):
        if request.method == "POST":
            return httpx.Response(202, headers={"Location": LOCATION, "Retry-After": "1"})
        return httpx.Response(200, json={"id": JOB, "status": "Completed"})

    monkeypatch.setattr(documents, "_publish_local_bytes_atomic", publish)
    refresher = GraphRefresher(
        SimpleNamespace(get_token=lambda *_: SimpleNamespace(token="private-token")),
        workspace_id=WORKSPACE,
        graph_model_id=GRAPH,
        state_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        guard=guard,
        sleep=lambda _: None,
    )
    with pytest.raises(RuntimeError, match="lease lost"):
        refresher.refresh(source_run_id="activation-1")

    state = store.read_snapshot("graph-refresh/state.json").payload
    assert state["phase"] == "requested"
    assert state["revision"] == 2
    assert state["jobInstanceId"] == JOB


@pytest.mark.parametrize("poll_result", ["completed", "timeout", "wrong_job"])
def test_accepted_graph_job_is_recorded_before_poll_and_ambiguity_blocks_replay(
    tmp_path, poll_result
):
    store = OneLakeDocumentStore(tmp_path)
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(202, headers={"Location": LOCATION, "Retry-After": "1"})
        persisted = store.read("graph-refresh/state.json")
        assert persisted["phase"] == "requested"
        assert persisted["jobInstanceId"] == JOB
        assert persisted["sourceRunId"] == "activation-1"
        if poll_result == "timeout":
            raise httpx.ReadTimeout("private-provider-detail")
        job = JOB if poll_result == "completed" else "wrong-job"
        return httpx.Response(200, json={"id": job, "status": "Completed"})

    refresher = GraphRefresher(
        SimpleNamespace(get_token=lambda *_: SimpleNamespace(token="private-token")),
        workspace_id=WORKSPACE,
        graph_model_id=GRAPH,
        state_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _: None,
    )
    if poll_result == "completed":
        outcome = refresher.refresh(source_run_id="activation-1")
        assert outcome["status"] == "Completed"
        assert store.read("graph-refresh/state.json")["phase"] == "completed"
        refresher.assert_ready()
    else:
        with pytest.raises(GraphRefreshAmbiguousError):
            refresher.refresh(source_run_id="activation-1")
        with pytest.raises(GraphRefreshAmbiguousError, match="unresolved_intent"):
            refresher.assert_ready()
        assert store.read("graph-refresh/state.json")["phase"] == "requested"
    assert calls == ["POST", "GET"]
