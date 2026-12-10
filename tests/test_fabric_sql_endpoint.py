"""Unit tests for `fabric.sql_endpoint`.

The SQL analytics endpoint is a read accelerator for the UI: it replaces
downloading whole Delta tables (see `DeltaWriter.read`) with pushed-down
aggregation. Because it depends on an ODBC driver that is not present in every
environment, the contract that matters most is that it stays strictly
optional -- `build_sql_reader` returns None instead of raising, so callers
fall back to the Delta path unchanged.

A fake `connect` callable is injected throughout so these run without pyodbc.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import fabric.runtime as fabric_runtime
from fabric import sql_endpoint
from fabric.config import FabricRuntimeConfig
from fabric.sql_endpoint import (
    REQUIRED_EXPOSURE_SCHEMA,
    FabricSqlReader,
    FabricSqlReadinessError,
    SqlEndpoint,
    build_sql_reader,
    probe_exposure_readiness,
    require_exposure_ready,
)

ENDPOINT = SqlEndpoint(server="x.datawarehouse.fabric.microsoft.com", database="lakehouse")


class _FakeCursor:
    def __init__(self, script):
        self._script = script
        self.description = None
        self._rows = []

    def execute(self, sql, *parameters):
        self._script.executed.append((sql, parameters))
        columns, rows = self._script.result_for(sql)
        self.description = [(name,) for name in columns]
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeConnection:
    def __init__(self, script):
        self._script = script

    def cursor(self):
        return _FakeCursor(self._script)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Script:
    """Canned responses keyed by a substring of the SQL."""

    def __init__(self, responses):
        self.responses = responses
        self.executed: list[tuple[str, tuple]] = []

    def result_for(self, sql):
        for marker, result in self.responses.items():
            if marker in sql:
                if isinstance(result, Exception):
                    raise result
                return result
        return ([], [])

    def __call__(self):
        return _FakeConnection(self)


def _reader(responses):
    return FabricSqlReader(ENDPOINT, credential=None, connect=_Script(responses))


def test_query_returns_dicts():
    reader = _reader({"SELECT a": (["a", "b"], [(1, 2)])})
    assert reader.query("SELECT a, b FROM t") == [{"a": 1, "b": 2}]


def test_table_exists_binds_schema_and_name():
    script = _Script({"INFORMATION_SCHEMA.TABLES": (["c"], [(1,)])})
    reader = FabricSqlReader(ENDPOINT, credential=None, connect=script)

    assert reader.table_exists("bronze_resources") is True
    sql, parameters = script.executed[0]
    # The table name must be a bound parameter, never interpolated.
    assert "bronze_resources" not in sql
    assert parameters == ("dbo", "bronze_resources")


def test_table_exists_false_when_absent():
    assert _reader({}).table_exists("missing") is False


def test_max_timestamp_combines_columns():
    reader = _reader(
        {
            "INFORMATION_SCHEMA.COLUMNS": (["COLUMN_NAME"], [("ingested_at",), ("updated_at",)]),
            "MAX(": (["ingested_at", "updated_at"], [("2024-01-01", "2024-06-01")]),
        }
    )
    assert reader.max_timestamp("bronze_resources", ["ingested_at", "updated_at"]) == "2024-06-01"


def test_max_timestamp_ignores_columns_the_table_lacks():
    script = _Script(
        {
            "INFORMATION_SCHEMA.COLUMNS": (["COLUMN_NAME"], [("ingested_at",)]),
            "MAX(": (["ingested_at"], [("2024-01-01",)]),
        }
    )
    reader = FabricSqlReader(ENDPOINT, credential=None, connect=script)

    assert reader.max_timestamp("bronze_resources", ["ingested_at", "nope"]) == "2024-01-01"
    aggregate = next(sql for sql, _ in script.executed if "MAX(" in sql)
    assert "nope" not in aggregate


def test_max_timestamp_empty_when_no_column_matches():
    """An unpublished table must read as 'no watermark', matching the Delta
    path, rather than raising."""
    reader = _reader({"INFORMATION_SCHEMA.COLUMNS": (["COLUMN_NAME"], [])})
    assert reader.max_timestamp("bronze_resources", ["ingested_at"]) == ""


def test_read_table_projects_and_limits():
    script = _Script({"FROM": (["id"], [("a",)])})
    reader = FabricSqlReader(ENDPOINT, credential=None, connect=script)

    reader.read_table("ontology_entities", columns=["id", "kind"], limit=5)
    sql, _ = script.executed[0]
    assert "TOP (5)" in sql
    assert "[id], [kind]" in sql
    assert "[dbo].[ontology_entities]" in sql


@pytest.mark.parametrize("bad", ["a; DROP TABLE t", "a b", "", "a'b"])
def test_identifiers_are_validated(bad):
    with pytest.raises(ValueError):
        _reader({}).read_table(bad)


def test_build_sql_reader_returns_none_without_an_endpoint():
    assert build_sql_reader(None, credential=None) is None


@pytest.mark.parametrize(
    "endpoint",
    [{}, {"server": "x"}, {"database": "y"}, {"server": "", "database": "y"}],
)
def test_build_sql_reader_returns_none_for_incomplete_endpoints(endpoint):
    """Fabric provisions the SQL endpoint asynchronously, so a freshly created
    lakehouse legitimately reports one that isn't ready yet."""
    assert build_sql_reader(endpoint, credential=None) is None


def test_build_sql_reader_builds_from_mapping():
    reader = build_sql_reader(
        {"server": "x", "database": "y"}, credential=None, connect=_Script({})
    )
    assert isinstance(reader, FabricSqlReader)
    assert reader.endpoint.schema == "dbo"


def test_exposure_reader_uses_configured_endpoint_when_item_metadata_is_missing(
    monkeypatch,
):
    config = SimpleNamespace(
        sql_endpoint_enabled=True,
        sql_endpoint=SimpleNamespace(
            server="configured.datawarehouse.fabric.microsoft.com",
            database="configured-database",
            schema="dbo",
        ),
        table_schema="",
        exposure=SimpleNamespace(enabled=True, rollback_mode=False),
    )
    captured = {}

    def fake_require(endpoint, credential):
        captured["endpoint"] = endpoint
        captured["credential"] = credential
        return "reader"

    monkeypatch.setattr(fabric_runtime, "require_exposure_ready", fake_require)

    assert (
        fabric_runtime._build_lakehouse_sql_reader(
            {"properties": {}},
            "credential",
            config,
        )
        == "reader"
    )
    assert captured == {
        "endpoint": {
            "server": "configured.datawarehouse.fabric.microsoft.com",
            "database": "configured-database",
            "schema": "dbo",
        },
        "credential": "credential",
    }


def test_exposure_reader_prefers_live_item_endpoint_metadata(monkeypatch):
    config = SimpleNamespace(
        sql_endpoint_enabled=True,
        sql_endpoint=SimpleNamespace(
            server="configured.datawarehouse.fabric.microsoft.com",
            database="configured-database",
            schema="dbo",
        ),
        table_schema="",
        exposure=SimpleNamespace(enabled=True, rollback_mode=False),
    )
    captured = {}
    monkeypatch.setattr(
        fabric_runtime,
        "require_exposure_ready",
        lambda endpoint, credential: captured.update(endpoint=endpoint) or "reader",
    )

    fabric_runtime._build_lakehouse_sql_reader(
        {
            "displayName": "lakehouse",
            "properties": {
                "sqlEndpointProperties": {
                    "connectionString": "live.datawarehouse.fabric.microsoft.com",
                    "id": "live-database",
                }
            },
        },
        None,
        config,
    )

    assert captured["endpoint"] == {
        "server": "live.datawarehouse.fabric.microsoft.com",
        "database": "live-database",
        "schema": "dbo",
    }


class _Credential:
    def __init__(self, *, available: bool = True):
        self.available = available

    def get_token(self, _scope):
        if not self.available:
            raise RuntimeError("credential details must remain sanitized")
        return SimpleNamespace(token="test-token-never-reported")


class _Pyodbc:
    @staticmethod
    def drivers():
        return ["ODBC Driver 18 for SQL Server"]


def _ready_responses():
    columns = sorted(set().union(*REQUIRED_EXPOSURE_SCHEMA.values()))
    return {
        "SELECT 1 AS probe": (["probe"], [(1,)]),
        "INFORMATION_SCHEMA.TABLES": (["present"], [(1,)]),
        "INFORMATION_SCHEMA.COLUMNS": (
            ["COLUMN_NAME"],
            [(column,) for column in columns],
        ),
        "COUNT_BIG": (["total_count"], [(0,)]),
        "SELECT TOP (1)": (["exposure_id", "priority_score"], []),
    }


def _module_loader(_name):
    return _Pyodbc()


def _missing_module(_name):
    raise ImportError("pyodbc unavailable")


def test_exposure_readiness_reports_every_missing_prerequisite():
    result = probe_exposure_readiness(
        None,
        credential=None,
        module_loader=_missing_module,
    )

    assert result.adapter_id == "fabric_sql"
    assert result.ready is False
    assert result.reason_codes == (
        "fabric_sql_endpoint_metadata_missing_or_invalid",
        "pyodbc_not_importable",
        "odbc_driver_18_not_registered",
        "entra_token_check_blocked_by_local_prerequisite",
        "fabric_sql_connectivity_blocked_by_local_prerequisite",
        "gold_schema_check_blocked_by_connectivity",
        "bound_query_check_blocked_by_schema",
    )
    assert result.to_dict()["sanitized"] is True


@pytest.mark.parametrize(
    ("responses", "credential", "reason_code"),
    [
        (
            {"SELECT 1 AS probe": RuntimeError("provider detail")},
            _Credential(),
            "fabric_sql_connectivity_failed",
        ),
        (
            {
                "SELECT 1 AS probe": (["probe"], [(1,)]),
                "INFORMATION_SCHEMA.TABLES": (["present"], []),
            },
            _Credential(),
            "required_gold_schema_missing",
        ),
        (
            {
                "SELECT 1 AS probe": (["probe"], [(1,)]),
                "INFORMATION_SCHEMA.TABLES": (["present"], [(1,)]),
                "INFORMATION_SCHEMA.COLUMNS": (["COLUMN_NAME"], [("exposure_id",)]),
            },
            _Credential(),
            "required_gold_schema_missing",
        ),
        (
            {
                **_ready_responses(),
                "COUNT_BIG": RuntimeError("provider detail"),
            },
            _Credential(),
            "bound_count_or_page_query_failed",
        ),
    ],
)
def test_exposure_readiness_uses_stable_sanitized_failure_codes(
    responses, credential, reason_code
):
    result = probe_exposure_readiness(
        ENDPOINT,
        credential,
        module_loader=_module_loader,
        connect=_Script(responses),
    )

    assert result.ready is False
    assert reason_code in result.reason_codes
    rendered = str(result.to_dict())
    assert "provider detail" not in rendered
    assert "test-token-never-reported" not in rendered


@pytest.mark.parametrize(
    ("failure", "reason_code", "sensitive_fragment"),
    [
        (
            RuntimeError("Fabric capacity is inactive for this workspace"),
            "fabric_capacity_inactive",
            "inactive for this workspace",
        ),
        (
            RuntimeError("Login failed for user private-principal"),
            "fabric_sql_login_denied",
            "private-principal",
        ),
    ],
)
def test_exposure_readiness_classifies_sql_connectivity_failures_safely(
    failure, reason_code, sensitive_fragment
):
    result = probe_exposure_readiness(
        ENDPOINT,
        _Credential(),
        module_loader=_module_loader,
        connect=_Script({"SELECT 1 AS probe": failure}),
    )

    rendered = str(result.to_dict())
    assert reason_code in result.reason_codes
    assert sensitive_fragment not in rendered
    assert "private-principal" not in rendered


def test_exposure_readiness_classifies_missing_openssl_runtime_safely():
    def missing_openssl(_name):
        raise ImportError("dlopen failed: libssl.3.dylib image not found")

    result = probe_exposure_readiness(
        ENDPOINT,
        _Credential(),
        module_loader=missing_openssl,
    )

    rendered = str(result.to_dict())
    assert "openssl_runtime_library_missing" in result.reason_codes
    assert "libssl.3.dylib" not in rendered


def test_exposure_readiness_reports_token_failure_without_connecting():
    script = _Script(_ready_responses())

    result = probe_exposure_readiness(
        ENDPOINT,
        _Credential(available=False),
        module_loader=_module_loader,
        connect=script,
    )

    assert result.ready is False
    assert "entra_token_unavailable" in result.reason_codes
    assert script.executed == []


def test_successful_exposure_readiness_runs_connectivity_and_bound_probes():
    script = _Script(_ready_responses())

    result = probe_exposure_readiness(
        ENDPOINT,
        _Credential(),
        module_loader=_module_loader,
        connect=script,
    )

    assert result.ready is True
    assert result.adapter_id == "fabric_sql"
    assert result.reason_codes == ()
    assert any(sql == "SELECT 1 AS probe" for sql, _ in script.executed)
    count_sql, count_parameters = next(
        item for item in script.executed if "COUNT_BIG" in item[0]
    )
    page_sql, page_parameters = next(
        item for item in script.executed if "SELECT TOP (1)" in item[0]
    )
    assert "?" in count_sql and len(count_parameters) == 2
    assert "?" in page_sql and len(page_parameters) == 5


def test_require_exposure_ready_returns_reader_or_raises_typed_error():
    reader = require_exposure_ready(
        ENDPOINT,
        _Credential(),
        module_loader=_module_loader,
        connect=_Script(_ready_responses()),
    )
    assert isinstance(reader, FabricSqlReader)

    with pytest.raises(FabricSqlReadinessError) as captured:
        require_exposure_ready(
            None,
            credential=None,
            module_loader=_missing_module,
        )
    assert captured.value.result.adapter_id == "fabric_sql"
    assert "fabric_sql_endpoint_metadata_missing_or_invalid" in str(captured.value)


def _write_fabric_config(path: Path, exposure: str = "") -> FabricRuntimeConfig:
    path.write_text(
        f"""
fabric:
  workspace_name: workspace
  lakehouse_name: lakehouse
{exposure}
"""
    )
    return FabricRuntimeConfig.load(path)


def test_exposure_config_is_default_off_and_strict(tmp_path):
    config = _write_fabric_config(tmp_path / "fabric.yaml")
    assert config.exposure.enabled is False
    assert config.exposure.adapter == "fabric_sql"
    assert config.exposure.rollback_mode is False

    with pytest.raises(TypeError, match="fabric.exposure.enabled must be boolean"):
        _write_fabric_config(
            tmp_path / "invalid.yaml",
            """
  exposure:
    enabled: "true"
""",
        )


def test_deployed_config_requires_fabric_sql_without_delta_rollback():
    config = FabricRuntimeConfig.load(
        Path(__file__).parents[1] / "fabric.config.deploy.yaml"
    )
    assert config.exposure.enabled is True
    assert config.exposure.adapter == "fabric_sql"
    assert config.exposure.rollback_mode is False
    assert config.sql_endpoint.server.endswith(
        ".datawarehouse.fabric.microsoft.com"
    )
    assert config.sql_endpoint.database == "b4089445-1001-45a6-a0ea-2b4a0851eace"
    assert config.sql_endpoint.schema == "dbo"


def test_runtime_requires_readiness_only_for_enabled_nonrollback_exposure(
    monkeypatch, tmp_path
):
    lakehouse = {
        "displayName": "lakehouse",
        "properties": {
            "sqlEndpointProperties": {
                "connectionString": "server",
                "id": "database",
            }
        },
    }
    optional_reader = object()
    required_reader = object()
    monkeypatch.setattr(
        fabric_runtime, "build_sql_reader", lambda *_args, **_kwargs: optional_reader
    )
    monkeypatch.setattr(
        fabric_runtime,
        "require_exposure_ready",
        lambda *_args, **_kwargs: required_reader,
    )

    default_config = _write_fabric_config(tmp_path / "default.yaml")
    assert (
        fabric_runtime._build_lakehouse_sql_reader(
            lakehouse, object(), default_config
        )
        is optional_reader
    )

    enabled_config = _write_fabric_config(
        tmp_path / "enabled.yaml",
        """
  exposure:
    enabled: true
    adapter: fabric_sql
    rollback_mode: false
""",
    )
    assert (
        fabric_runtime._build_lakehouse_sql_reader(
            lakehouse, object(), enabled_config
        )
        is required_reader
    )
    assert (
        fabric_runtime._build_lakehouse_sql_reader(
            lakehouse,
            object(),
            enabled_config,
            mode=fabric_runtime.FabricRuntimeMode.PUBLISH,
        )
        is None
    )

    rollback_config = _write_fabric_config(
        tmp_path / "rollback.yaml",
        """
  exposure:
    enabled: true
    adapter: fabric_sql
    rollback_mode: true
""",
    )
    assert (
        fabric_runtime._build_lakehouse_sql_reader(
            lakehouse, object(), rollback_config
        )
        is None
    )


def test_runtime_default_exposure_reader_blocks_when_readiness_is_incomplete(
    monkeypatch, tmp_path
):
    lakehouse = {
        "displayName": "lakehouse",
        "properties": {
            "sqlEndpointProperties": {
                "connectionString": "server",
                "id": "database",
            }
        },
    }
    config = _write_fabric_config(
        tmp_path / "enabled.yaml",
        """
  exposure:
    enabled: true
    adapter: fabric_sql
    rollback_mode: false
""",
    )
    calls: list[tuple[object, object]] = []

    def block_incomplete_readiness(endpoint, credential):
        calls.append((endpoint, credential))
        raise RuntimeError("readiness incomplete")

    monkeypatch.setattr(
        fabric_runtime,
        "require_exposure_ready",
        block_incomplete_readiness,
    )
    credential = object()

    with pytest.raises(RuntimeError, match="readiness incomplete"):
        fabric_runtime._build_lakehouse_sql_reader(
            lakehouse,
            credential,
            config,
        )

    assert calls == [
        (
            {
                "server": "server",
                "database": "database",
                "schema": "dbo",
            },
            credential,
        )
    ]


# --- connection pool -------------------------------------------------------


class _ConnectionLost(Exception):
    """Stands in for pyodbc.OperationalError (a connection-level failure)."""

    __module__ = "pyodbc"

    def __init__(self, state="08S01"):
        super().__init__(state, "communication link failure")


_ConnectionLost.__name__ = "OperationalError"


class _SyntaxFailure(Exception):
    __module__ = "pyodbc"

    def __init__(self):
        super().__init__("42000", "syntax error")


_SyntaxFailure.__name__ = "ProgrammingError"


class _PoolConnection:
    def __init__(self, factory):
        self.factory = factory
        self.closed = False
        self.active = 0
        self.max_active = 0
        self.fail_with = None

    def cursor(self):
        return self

    @property
    def description(self):
        return [("v",)]

    def execute(self, sql, *parameters):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.factory.on_execute(self)
        try:
            if self.fail_with is not None:
                raise self.fail_with
        finally:
            self.active -= 1

    def fetchall(self):
        return [(1,)]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        self.closed = True


class _Factory:
    def __init__(self):
        self.connections: list[_PoolConnection] = []
        self.on_execute = lambda connection: None

    def __call__(self):
        connection = _PoolConnection(self)
        self.connections.append(connection)
        return connection


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _pooled(factory, **kwargs):
    return FabricSqlReader(
        ENDPOINT, credential=None, connect=factory, clock=kwargs.pop("clock", _Clock()), **kwargs
    )


def test_sequential_queries_reuse_one_connection():
    factory = _Factory()
    reader = _pooled(factory)

    for _ in range(3):
        assert reader.query("SELECT 1") == [{"v": 1}]

    assert len(factory.connections) == 1


def test_pool_size_zero_and_fresh_open_a_new_connection_each_time():
    factory = _Factory()
    _pooled(factory, pool_size=0).query("SELECT 1")
    _pooled(factory, pool_size=0).query("SELECT 1")
    assert len(factory.connections) == 2 and all(c.closed for c in factory.connections)

    factory = _Factory()
    reader = _pooled(factory)
    reader.query("SELECT 1")
    reader.query("SELECT 1", fresh=True)
    reader.query("SELECT 1")
    assert len(factory.connections) == 2
    assert factory.connections[1].closed and not factory.connections[0].closed


def test_pool_size_env_override(monkeypatch):
    monkeypatch.setenv("AIOPS_FABRIC_SQL_POOL_SIZE", "0")
    factory = _Factory()
    _pooled(factory).query("SELECT 1")
    assert factory.connections[0].closed

    monkeypatch.setenv("AIOPS_FABRIC_SQL_POOL_SIZE", "junk")
    assert _pooled(_Factory())._pool_size == 4


def test_concurrent_queries_never_share_a_connection_and_pool_is_bounded():
    import threading

    factory = _Factory()
    barrier = threading.Barrier(6)

    def on_execute(connection):
        barrier.wait(timeout=5)

    factory.on_execute = on_execute
    reader = _pooled(factory, pool_size=2)
    threads = [threading.Thread(target=reader.query, args=("SELECT 1",)) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(factory.connections) == 6
    assert all(connection.max_active == 1 for connection in factory.connections)
    assert sum(not connection.closed for connection in factory.connections) == 2
    assert len(reader._idle) == 2


def test_connections_are_retired_by_age_idle_and_token_expiry():
    clock = _Clock()
    factory = _Factory()
    reader = _pooled(factory, clock=clock)
    reader.query("SELECT 1")
    clock.now += 601  # beyond max age
    reader.query("SELECT 1")
    assert len(factory.connections) == 2 and factory.connections[0].closed

    clock.now += 121  # beyond idle timeout
    reader.query("SELECT 1")
    assert len(factory.connections) == 3 and factory.connections[1].closed

    reader._idle[0].token_deadline = clock.now + 5  # token about to expire
    clock.now += 10
    reader.query("SELECT 1")
    assert len(factory.connections) == 4 and factory.connections[2].closed


def test_token_expiry_margin_sets_connection_deadline(monkeypatch):
    import sys
    import time

    opened = []

    class _Pyodbc:
        @staticmethod
        def connect(connection_string, **kwargs):
            opened.append((connection_string, kwargs))
            return _Factory()()

    monkeypatch.setitem(sys.modules, "pyodbc", _Pyodbc)
    clock = _Clock()
    expires_on = time.time() + 3600
    credential = SimpleNamespace(
        get_token=lambda scope: SimpleNamespace(token="tok", expires_on=expires_on)
    )
    reader = FabricSqlReader(ENDPOINT, credential, clock=clock, timeout_seconds=7)
    pooled = reader._open()

    assert 3290 < pooled.token_deadline - clock.now < 3300  # 3600s minus 300s margin
    connection_string, kwargs = opened[0]
    assert "Encrypt=Yes;TrustServerCertificate=No;" in connection_string
    assert kwargs["timeout"] == 7 and 1256 in kwargs["attrs_before"]


def test_broken_reused_connection_is_discarded_and_retried_once():
    factory = _Factory()
    reader = _pooled(factory)
    reader.query("SELECT 1")
    factory.connections[0].fail_with = _ConnectionLost()

    assert reader.query("SELECT 1") == [{"v": 1}]
    assert len(factory.connections) == 2
    assert factory.connections[0].closed and not factory.connections[1].closed
    assert reader._idle[0].connection is factory.connections[1]


class _Sleeps:
    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, seconds):
        self.calls.append(seconds)


class _FailingExitConnection(_PoolConnection):
    """Rolling back a dead link raises from ``__exit__``, as pyodbc does."""

    exit_error = None

    def __exit__(self, *exc):
        if exc[0] is not None and self.exit_error is not None:
            raise self.exit_error
        return False


class _FailingExitFactory(_Factory):
    def __init__(self, exit_error, first_error):
        super().__init__()
        self.exit_error = exit_error
        self.first_error = first_error

    def __call__(self):
        connection = _FailingExitConnection(self)
        connection.exit_error = self.exit_error
        if not self.connections:
            connection.fail_with = self.first_error
        self.connections.append(connection)
        return connection


def _retrying(factory, **kwargs):
    sleeps = _Sleeps()
    return _pooled(factory, sleep=sleeps, **kwargs), sleeps


@pytest.fixture(autouse=True)
def _fresh_retry_log_throttle(monkeypatch):
    monkeypatch.setattr(sql_endpoint, "_RETRY_LOG_THROTTLE", sql_endpoint._RetryLogThrottle())


def test_cold_connection_link_failure_is_retried_once_with_backoff(caplog):
    factory = _Factory()
    reader, sleeps = _retrying(factory)
    original_open = reader._open
    opened = []

    def open_first_failing():
        pooled = original_open()
        if not opened:
            pooled.connection.fail_with = _ConnectionLost("08S01")
        opened.append(pooled)
        return pooled

    reader._open = open_first_failing
    with caplog.at_level("INFO", logger="fabric.sql_endpoint"):
        assert reader.query("SELECT 1") == [{"v": 1}]

    assert len(factory.connections) == 2
    assert factory.connections[0].closed and not factory.connections[1].closed
    assert sleeps.calls == [0.25]
    assert reader._idle[0].connection is factory.connections[1]
    lines = [r.getMessage() for r in caplog.records if "fabric_sql_connection_retry" in r.getMessage()]
    assert lines == ["fabric_sql_connection_retry reused=false sqlstate=08S01 cause=OperationalError"]


def test_retry_diagnostic_is_throttled_and_carries_no_message(caplog):
    factory = _Factory()
    reader, _ = _retrying(factory)
    with caplog.at_level("INFO", logger="fabric.sql_endpoint"):
        for _ in range(3):
            reader.query("SELECT 1")
            factory.connections[-1].fail_with = _ConnectionLost("08S01")
    lines = [r.getMessage() for r in caplog.records if "fabric_sql_connection_retry" in r.getMessage()]
    assert len(lines) == 1
    assert "communication link failure" not in lines[0] and "SELECT" not in lines[0]


def test_second_connection_failure_is_raised_without_a_further_retry():
    factory = _Factory()
    reader, sleeps = _retrying(factory)
    original_open = reader._open

    def failing_open():
        pooled = original_open()
        pooled.connection.fail_with = _ConnectionLost()
        return pooled

    reader._open = failing_open
    with pytest.raises(_ConnectionLost):
        reader.query("SELECT 1")
    assert len(factory.connections) == 2 and all(c.closed for c in factory.connections)
    assert reader._idle == [] and sleeps.calls == [0.25]


def test_reused_connection_failure_drops_idle_siblings_and_retries():
    factory = _Factory()
    reader, sleeps = _retrying(factory)
    first = reader._checkout()[0]
    second = reader._checkout()[0]
    third = reader._checkout()[0]
    for pooled in (first, second, third):
        reader._checkin(pooled)
    assert len(reader._idle) == 3
    third.connection.fail_with = _ConnectionLost("08S01")  # last idle is reused first

    assert reader.query("SELECT 1") == [{"v": 1}]
    assert len(factory.connections) == 4
    assert all(c.closed for c in factory.connections[:3])
    assert [p.connection for p in reader._idle] == [factory.connections[3]]
    assert sleeps.calls == [0.25]


def test_fresh_and_unpooled_queries_are_not_retried():
    for kwargs, query_kwargs in (({}, {"fresh": True}), ({"pool_size": 0}, {})):
        factory = _Factory()
        reader, sleeps = _retrying(factory, **kwargs)
        original_open = reader._open

        def failing_open(original_open=original_open):
            pooled = original_open()
            pooled.connection.fail_with = _ConnectionLost()
            return pooled

        reader._open = failing_open
        with pytest.raises(_ConnectionLost):
            reader.query("SELECT 1", **query_kwargs)
        assert len(factory.connections) == 1 and factory.connections[0].closed
        assert sleeps.calls == []


def test_failing_rollback_cannot_turn_a_timeout_into_a_retry():
    timeout = _ConnectionLost("HYT00")
    factory = _FailingExitFactory(_ConnectionLost("08S01"), timeout)
    reader, sleeps = _retrying(factory)

    with pytest.raises(_ConnectionLost) as raised:
        reader.query("SELECT 1")
    assert raised.value is timeout
    assert len(factory.connections) == 1 and sleeps.calls == []


def test_failing_rollback_does_not_mask_the_original_connection_error():
    link_lost = _ConnectionLost("08S01")
    factory = _FailingExitFactory(RuntimeError("rollback exploded"), link_lost)
    reader, sleeps = _retrying(factory)

    assert reader.query("SELECT 1") == [{"v": 1}]
    assert len(factory.connections) == 2 and sleeps.calls == [0.25]

    # A non-connection query error still surfaces as itself, not the rollback's.
    syntax = _SyntaxFailure()
    factory = _FailingExitFactory(_ConnectionLost("08S01"), syntax)
    reader, _ = _retrying(factory)
    with pytest.raises(_SyntaxFailure) as raised:
        reader.query("SELECT 1")
    assert raised.value is syntax


@pytest.mark.parametrize("error", [_SyntaxFailure(), _ConnectionLost("HYT00"), RuntimeError("x")])
def test_non_connection_errors_are_not_retried_but_discard_the_connection(error):
    factory = _Factory()
    reader = _pooled(factory)
    reader.query("SELECT 1")
    factory.connections[0].fail_with = error

    with pytest.raises(type(error)):
        reader.query("SELECT 1")
    assert len(factory.connections) == 1
    assert factory.connections[0].closed and reader._idle == []


def test_close_closes_all_and_context_manager_closes():
    factory = _Factory()
    with _pooled(factory) as reader:
        reader.query("SELECT 1")
        reader.query("SELECT 1", fresh=True)
    assert all(connection.closed for connection in factory.connections)
    assert reader._idle == []

    reader.query("SELECT 1")  # still works, unpooled
    assert factory.connections[-1].closed
