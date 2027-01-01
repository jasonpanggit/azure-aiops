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
from storage.onelake_documents import OneLakeDocumentStore


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    monkeypatch.delenv("AIOPS_INVENTORY_PUBLICATION_MODE", raising=False)
    monkeypatch.delenv("AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", raising=False)


def test_inventory_job_requires_explicit_roots(monkeypatch):
    for name in ("AIOPS_CONFIG_PATH", "AIOPS_FABRIC_CONFIG", "AIOPS_CONNECTION_HOME"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="Missing inventory publication configuration"):
        publication_cli.main()


@pytest.mark.parametrize(
    ("status", "publication_status", "exit_code"),
    [("completed", "completed", 0), ("partial", "completed", 1), ("failed", None, 1)],
)
def test_inventory_job_reports_publication_result(
    monkeypatch, capsys, tmp_path, status, publication_status, exit_code
):
    monkeypatch.setenv("AIOPS_CONFIG_PATH", "/app/config.yaml")
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", "/app/fabric.yaml")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", "abfss://workspace/root")
    monkeypatch.setattr(
        publication_cli.ConnectorConfig,
        "load",
        lambda _path: publication_cli.ConnectorConfig(output_dir=tmp_path),
    )
    monkeypatch.setattr(
        publication_cli,
        "run_domain_refresh_locked",
        lambda *_a, **_k: {"status": "completed"},
    )

    def refresh(path, **kwargs):
        from api.inventory_orchestration import run_inventory_refresh_all_connections

        assert path == "/app/config.yaml"
        assert kwargs["registry_root"] == "abfss://workspace/root"
        assert kwargs["fabric_config_path"] == "/app/fabric.yaml"
        assert kwargs["require_all_connections"] is True
        kwargs["assert_lock_held"]()
        with pytest.raises(RuntimeError, match="already running"):
            run_inventory_refresh_all_connections(path)
        return {
            **_product_result(),
            "status": status,
            "connections": {"test": {"status": status, "error": "private-provider-detail"}},
            "fabric_publication": {
                **_product_result()["fabric_publication"],
                "status": publication_status,
            },
        }

    monkeypatch.setattr(publication_cli, "run_inventory_refresh_all_connections", refresh)
    assert publication_cli.main() == exit_code
    assert "private-provider-detail" not in capsys.readouterr().out
    with publication_cli.RunLock(tmp_path):
        pass


def _chain_setup(monkeypatch, tmp_path):
    monkeypatch.setenv("AIOPS_CONFIG_PATH", "/app/config.yaml")
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", "/app/fabric.yaml")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", "abfss://workspace/root")
    monkeypatch.setattr(
        publication_cli.ConnectorConfig, "load",
        lambda _path: publication_cli.ConnectorConfig(output_dir=tmp_path),
    )


def test_graph_refresher_env_is_all_or_nothing(monkeypatch):
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", raising=False)
    assert publication_cli._graph_refresher("abfss://w/r") is None
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", "2c1fea36-104d-4c26-86db-12e09e432b41")
    with pytest.raises(ValueError):
        publication_cli._graph_refresher("abfss://w/r")


def test_unresolved_refresh_blocks_before_acquisition_or_publication(monkeypatch, capsys, tmp_path):
    import json

    _chain_setup(monkeypatch, tmp_path)
    root = tmp_path / "state"
    store = OneLakeDocumentStore(root)
    intent = {
        "phase": "requested", "revision": 1, "owner": "previous-run",
        "jobInstanceId": "7b0f4d58-1111-4222-8333-444455556666",
        "sourceRunId": "activation-previous",
    }
    store.write("graph-refresh/state.json", intent, expected_revision=0)
    before = (root / "graph-refresh/state.json").read_bytes()

    def unexpected(*_args, **_kwargs):
        pytest.fail("Unresolved graph refresh must block before producer writes")

    def factory(_root, guard):
        return GraphRefresher(
            SimpleNamespace(get_token=unexpected),
            workspace_id="2c1fea36-104d-4c26-86db-12e09e432b41",
            graph_model_id="e4aa8669-82d3-4ef4-9241-47252fca23fd",
            state_store=store,
            http_client=httpx.Client(transport=httpx.MockTransport(unexpected)),
            guard=guard,
        )

    monkeypatch.setattr(publication_cli, "_graph_refresher", factory)
    monkeypatch.setattr(publication_cli, "run_inventory_refresh_all_connections", unexpected)
    assert publication_cli.main() == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary == {
        "status": "blocked",
        "connections": {},
        "source_generation": None,
        "publication_status": "not_started",
        "tables": [],
        "graph_refresh": {
            "status": "ambiguous",
            "reason": "graph_refresh_unresolved_intent",
            "operator_review_required": True,
        },
        "outcome": "blocked",
        "generation": None,
        "probe": None,
    }
    assert (root / "graph-refresh/state.json").read_bytes() == before
    with publication_cli.RunLock(tmp_path):
        pass


def test_preflight_storage_failure_stops_before_acquisition_and_is_not_hidden(
    monkeypatch, capsys, tmp_path,
):
    _chain_setup(monkeypatch, tmp_path)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Producer must not run after a failed readiness read")

    def read(_name):
        raise OSError("state unavailable")

    instance = GraphRefresher(
        SimpleNamespace(get_token=unexpected),
        workspace_id="2c1fea36-104d-4c26-86db-12e09e432b41",
        graph_model_id="e4aa8669-82d3-4ef4-9241-47252fca23fd",
        state_store=SimpleNamespace(read=read, write=unexpected),
        http_client=httpx.Client(transport=httpx.MockTransport(unexpected)),
    )
    monkeypatch.setattr(publication_cli, "_graph_refresher", lambda *_: instance)
    with pytest.raises(OSError, match="state unavailable"):
        publication_cli.main()
    assert capsys.readouterr().out == ""
    with publication_cli.RunLock(tmp_path):
        pass


def test_unresolved_additional_graph_blocks_before_acquisition(monkeypatch, capsys, tmp_path):
    target = "e4aa8669-82d3-4ef4-9241-47252fca23fd"
    queried = "9a1c7c1e-2222-4333-8444-555566667777"
    _chain_setup(monkeypatch, tmp_path)
    root = tmp_path / "state"
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", str(root))
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", "2c1fea36-104d-4c26-86db-12e09e432b41")
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", target)
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_ADDITIONAL_GRAPH_MODEL_IDS", queried)
    OneLakeDocumentStore(root).write(
        f"graph-refresh/{queried}/state.json",
        {"phase": "requested", "revision": 1, "owner": "previous-run"},
        expected_revision=0,
    )

    def unexpected(*_args, **_kwargs):
        pytest.fail("Unresolved graph refresh must block before producer writes")

    monkeypatch.setattr(publication_cli, "run_inventory_refresh_all_connections", unexpected)
    assert publication_cli.main() == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["outcome"] == "blocked"
    assert summary["graph_refresh"]["operator_review_required"] is True
    assert summary["graph_refresh"]["graphs"] == [
        {"graphModelId": queried, "status": "ambiguous",
         "reason": "graph_refresh_unresolved_intent"},
        {"graphModelId": target, "status": "ready"},
    ]


@pytest.mark.parametrize(
    ("error", "status", "review"),
    [(GraphRefreshError, "failed", False), (GraphRefreshAmbiguousError, "ambiguous", True)],
)
def test_failed_graph_refresh_reports_each_graph_and_fails_the_job(
    monkeypatch, capsys, tmp_path, error, status, review,
):
    _product_environment(monkeypatch, tmp_path)
    outcomes = [
        {"graphModelId": "9a1c7c1e-2222-4333-8444-555566667777", "status": status,
         "reason": "graph_refresh_failed"},
        {"graphModelId": "e4aa8669-82d3-4ef4-9241-47252fca23fd", "status": "Completed"},
    ]

    def refresh_domain(*_args, **_kwargs):
        raise error("graph_refresh_incomplete", outcomes=outcomes)

    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections", lambda *_a, **_k: _product_result()
    )
    monkeypatch.setattr(publication_cli, "run_domain_refresh_locked", refresh_domain)
    with pytest.raises(error):
        publication_cli.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["outcome"] == "downstream_failure"
    assert summary["graph_refresh"] == {
        "status": status, "operator_review_required": review, "graphs": outcomes,
    }


def test_partial_graph_configuration_stops_before_acquisition(monkeypatch, tmp_path):
    _chain_setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", "2c1fea36-104d-4c26-86db-12e09e432b41")
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", raising=False)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Invalid refresh configuration must stop before acquisition")

    with pytest.raises(ValueError, match="requires both"):
        publication_cli.main()


def _product_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("AIOPS_CONFIG_PATH", "/app/config.yaml")
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", "/app/fabric.yaml")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", "abfss://workspace/root")
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", raising=False)
    monkeypatch.setattr(
        publication_cli.ConnectorConfig,
        "load",
        lambda _path: publication_cli.ConnectorConfig(
            output_dir=tmp_path, identity_source="inventory"
        ),
    )


def _product_result(run_id="activation-1"):
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )

    return {
        "status": "completed",
        "connections": {"test": {"status": "completed"}},
        "combined_manifest": {"runId": run_id},
        "fabric_publication": {
            "status": "completed",
            "sourceRunId": run_id,
            "fabricTables": [item.physical_name for item in inventory_product_table_contracts()],
            "inventoryProduct": {"status": "completed", "generationId": run_id},
        },
    }


def test_job_publishes_product_then_refreshes_domain(monkeypatch, capsys, tmp_path):
    _product_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", "activation-history_1")
    events = []

    def refresh(path, **kwargs):
        events.append("publication")
        return _product_result()

    def refresh_domain(config, **kwargs):
        assert kwargs["fabric_config_path"] == "/app/fabric.yaml"
        assert kwargs["registry_root"] == "abfss://workspace/root"
        assert kwargs["combined_bootstrap_generation"] == "activation-history_1"
        kwargs["assert_lock_held"]()
        events.append("domain_refresh")
        return {"status": "completed", "source_generation": "domain-1"}

    monkeypatch.setattr(publication_cli, "run_inventory_refresh_all_connections", refresh)
    monkeypatch.setattr(publication_cli, "run_domain_refresh_locked", refresh_domain)

    assert publication_cli.main() == 0
    summary = json.loads(capsys.readouterr().out)
    assert events == ["publication", "domain_refresh"]
    assert summary["source_generation"] == "activation-1"
    assert summary["domain_refresh"]["source_generation"] == "domain-1"


def test_product_job_fails_when_domain_refresh_fails(monkeypatch, tmp_path):
    _product_environment(monkeypatch, tmp_path)
    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections", lambda *_a, **_k: _product_result()
    )
    monkeypatch.setattr(
        publication_cli, "run_domain_refresh_locked", lambda *_a, **_k: {"status": "failed"}
    )
    assert publication_cli.main() == 1


def test_product_job_rejects_an_incomplete_receipt(monkeypatch, tmp_path):
    _product_environment(monkeypatch, tmp_path)
    result = _product_result()
    result["fabric_publication"]["fabricTables"] = ["inventory"]
    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections", lambda *_a, **_k: result
    )
    monkeypatch.setattr(
        publication_cli,
        "run_domain_refresh_locked",
        lambda *_a, **_k: pytest.fail("domain refresh must follow a verified receipt"),
    )
    with pytest.raises(RuntimeError, match="invalid receipt"):
        publication_cli.main()


def test_product_bootstrap_rejects_arg_identity_before_publication(monkeypatch, tmp_path):
    _product_environment(monkeypatch, tmp_path)
    monkeypatch.setattr(
        publication_cli.ConnectorConfig,
        "load",
        lambda _path: publication_cli.ConnectorConfig(output_dir=tmp_path),
    )
    monkeypatch.setenv("AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", "activation-history_1")
    monkeypatch.setattr(
        publication_cli,
        "run_inventory_refresh_all_connections",
        lambda *_a, **_k: pytest.fail("unexpected publication"),
    )
    with pytest.raises(ValueError, match="set AIOPS_IDENTITY_SOURCE=inventory"):
        publication_cli.main()


def test_stale_publication_mode_env_is_ignored(monkeypatch, capsys, tmp_path):
    _product_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("AIOPS_INVENTORY_PUBLICATION_MODE", "legacy_full_sync_rollback")
    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections", lambda *_a, **_k: _product_result()
    )
    monkeypatch.setattr(
        publication_cli, "run_domain_refresh_locked", lambda *_a, **_k: {"status": "completed"}
    )
    assert publication_cli.main() == 0


def _publication_raises(monkeypatch, error):
    def refresh(*_a, **_k):
        raise error

    monkeypatch.setattr(publication_cli, "run_inventory_refresh_all_connections", refresh)
    monkeypatch.setattr(
        publication_cli, "run_domain_refresh_locked",
        lambda *_a, **_k: pytest.fail("no domain refresh without a promotion"),
    )


def _only_summary(capsys):
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    return json.loads(lines[0])


def test_a_pre_cas_rejection_emits_one_sanitized_summary_and_fails(
    monkeypatch, capsys, caplog, tmp_path
):
    import logging

    from fabric.product_publisher import PreCasRejectionError

    _product_environment(monkeypatch, tmp_path)
    _publication_raises(monkeypatch, PreCasRejectionError(
        "gate failed: private-row-text", probe="admission.budget", generation="activation-9",
    ))
    with caplog.at_level(logging.INFO):
        assert publication_cli.main() == 1
    summary = _only_summary(capsys)
    assert summary["outcome"] == "pre_cas_rejection" and summary["status"] == "failed"
    assert summary["probe"] == "admission.budget" and summary["generation"] == "activation-9"
    assert "private-row-text" not in json.dumps(summary)
    assert any(
        record.getMessage()
        == "inventory_publication_outcome outcome=pre_cas_rejection generation=activation-9 "
        "probe=admission.budget"
        for record in caplog.records
    )
    with publication_cli.RunLock(tmp_path):
        pass


def test_an_uncertain_promotion_is_distinguished_from_a_rejection(monkeypatch, capsys, tmp_path):
    from fabric.product_publisher import ProductPublicationUncertainError

    _product_environment(monkeypatch, tmp_path)
    _publication_raises(monkeypatch, ProductPublicationUncertainError("outcome is uncertain"))
    assert publication_cli.main() == 1
    summary = _only_summary(capsys)
    assert summary["outcome"] == "uncertain_promotion" and summary["probe"] is None


def test_an_unsafe_probe_identifier_is_never_echoed(monkeypatch, capsys, tmp_path):
    from fabric.product_publisher import PreCasRejectionError

    _product_environment(monkeypatch, tmp_path)
    _publication_raises(monkeypatch, PreCasRejectionError(
        "x", probe="row text with spaces", generation="/subscriptions/secret",
    ))
    assert publication_cli.main() == 1
    summary = _only_summary(capsys)
    assert summary["probe"] is None and summary["generation"] is None


def test_a_domain_refresh_crash_after_promotion_is_a_downstream_failure(
    monkeypatch, capsys, tmp_path
):
    _product_environment(monkeypatch, tmp_path)
    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections", lambda *_a, **_k: _product_result()
    )

    def crash(*_a, **_k):
        raise OSError("table read failed")

    monkeypatch.setattr(publication_cli, "run_domain_refresh_locked", crash)
    with pytest.raises(OSError, match="table read failed"):
        publication_cli.main()
    summary = _only_summary(capsys)
    assert summary["outcome"] == "downstream_failure" and summary["generation"] == "activation-1"


def test_failed_domain_refresh_and_success_carry_their_outcomes(monkeypatch, capsys, tmp_path):
    _product_environment(monkeypatch, tmp_path)
    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections", lambda *_a, **_k: _product_result()
    )
    monkeypatch.setattr(
        publication_cli, "run_domain_refresh_locked", lambda *_a, **_k: {"status": "failed"}
    )
    assert publication_cli.main() == 1
    assert _only_summary(capsys)["outcome"] == "downstream_failure"
    monkeypatch.setattr(
        publication_cli, "run_domain_refresh_locked", lambda *_a, **_k: {"status": "completed"}
    )
    assert publication_cli.main() == 0
    summary = _only_summary(capsys)
    assert summary["outcome"] == "success" and summary["generation"] == "activation-1"


def test_incomplete_acquisition_is_reported_as_such(monkeypatch, capsys, tmp_path):
    _product_environment(monkeypatch, tmp_path)
    monkeypatch.setattr(
        publication_cli, "run_inventory_refresh_all_connections",
        lambda *_a, **_k: {**_product_result(), "status": "partial"},
    )
    assert publication_cli.main() == 1
    assert _only_summary(capsys)["outcome"] == "acquisition_incomplete"
