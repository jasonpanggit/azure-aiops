from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
)

from storage.document_errors import DocumentConflictError
from storage.locking import LEASE_DURATION_SECONDS, LeaseLostError
from storage.onelake_documents import OneLakeDocumentStore
from storage.onelake_writer import LAKEHOUSE_FOLDERS, OneLakeWriter


def test_local_onelake_writer_creates_standard_structure(tmp_path: Path) -> None:
    writer = OneLakeWriter(
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_root=tmp_path,
    )

    writer.ensure_standard_structure()

    for folder in LAKEHOUSE_FOLDERS:
        assert (tmp_path / "Files" / folder).is_dir()


def test_standard_structure_stops_after_lease_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    created: list[str] = []
    original = writer.ensure_directory

    def ensure_directory(folder: str) -> None:
        original(folder)
        created.append(folder)

    def assert_held() -> None:
        if created:
            raise LeaseLostError("test lease expired")

    monkeypatch.setattr(writer, "ensure_directory", ensure_directory)
    with pytest.raises(LeaseLostError, match="test lease expired"):
        writer.ensure_standard_structure(assert_lock_held=assert_held)

    assert created == [LAKEHOUSE_FOLDERS[0]]
    assert not (tmp_path / "Tables").exists()


def test_local_onelake_writer_uploads_catalog_metadata(tmp_path: Path) -> None:
    writer = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)

    writer.write_json("ontology/metadata/catalog.json", {"tables": ["bronze_resources"]})

    payload = json.loads((tmp_path / "Files/ontology/metadata/catalog.json").read_text())
    assert payload["tables"] == ["bronze_resources"]


@pytest.mark.parametrize("existing", [False, True])
def test_guarded_json_rejects_delayed_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool,
) -> None:
    writer = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    name = "ontology/metadata/catalog.json"
    if existing:
        writer.write_json(name, {"value": "same"}, before_commit=lambda: None)
    original_read = OneLakeDocumentStore.read_snapshot
    interleaved = False

    def read_snapshot(store, document, **kwargs):
        nonlocal interleaved
        snapshot = original_read(store, document, **kwargs)
        if not interleaved:
            interleaved = True
            writer.write_json(name, {"value": "same"}, before_commit=lambda: None)
        return snapshot

    monkeypatch.setattr(OneLakeDocumentStore, "read_snapshot", read_snapshot)
    with pytest.raises(DocumentConflictError):
        writer.write_json(name, {"value": "stale"}, before_commit=lambda: None)

    payload = json.loads((tmp_path / "Files" / name).read_text())
    assert payload["value"] == "same"
    assert payload["revision"] == (2 if existing else 1)


def test_guarded_json_rejects_unversioned_concurrent_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    name = "ontology/metadata/catalog.json"
    writer.write_json(name, {"value": "original"})
    original_read = OneLakeDocumentStore.read_snapshot

    def read_snapshot(store, document, **kwargs):
        snapshot = original_read(store, document, **kwargs)
        writer.write_json(name, {"value": "newer"})
        return snapshot

    monkeypatch.setattr(OneLakeDocumentStore, "read_snapshot", read_snapshot)
    with pytest.raises(DocumentConflictError):
        writer.write_json(name, {"value": "stale"}, before_commit=lambda: None)

    assert json.loads((tmp_path / "Files" / name).read_text()) == {"value": "newer"}


def test_guarded_json_uses_writer_filesystem_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    filesystem = object()
    captured: dict[str, object] = {}

    class Service:
        def get_file_system_client(self, name):
            assert name == "workspace"
            return filesystem

    class Store:
        def __init__(self, root, *, file_system_client):
            captured.update(root=root, filesystem=file_system_client)

        def read_snapshot(self, name):
            assert name == "ontology/metadata/catalog.json"
            return SimpleNamespace(payload={}, etag=None)

        def create_only(self, name, payload, *, before_commit):
            before_commit()
            captured.update(name=name, payload=payload)

    monkeypatch.setattr("storage.onelake_writer.OneLakeDocumentStore", Store)
    OneLakeWriter("workspace", "lakehouse", service_client=Service()).write_json(
        "ontology/metadata/catalog.json", {"tables": []}, before_commit=lambda: None,
    )

    assert captured == {
        "root": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files",
        "filesystem": filesystem,
        "name": "ontology/metadata/catalog.json",
        "payload": {"tables": [], "revision": 1},
    }


def test_guarded_json_does_not_replace_after_lease_loss(tmp_path: Path) -> None:
    writer = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    name = "ontology/metadata/catalog.json"
    writer.write_json(name, {"value": "current"}, before_commit=lambda: None)

    def assert_held() -> None:
        raise LeaseLostError("test lease expired")

    with pytest.raises(LeaseLostError, match="test lease expired"):
        writer.write_json(name, {"value": "stale"}, before_commit=assert_held)

    assert json.loads((tmp_path / "Files" / name).read_text()) == {
        "revision": 1,
        "value": "current",
    }


def test_injected_filesystem_rejects_non_onelake_root() -> None:
    with pytest.raises(ValueError, match="valid OneLake root"):
        OneLakeDocumentStore(
            "abfss://workspace@invalid.example/lakehouse/Files",
            file_system_client=object(),
        )


def test_table_uri_uses_queryable_tables_area(tmp_path: Path) -> None:
    class Credential:
        def get_token(self, *_scopes):
            return type("Token", (), {"token": "token", "expires_on": 4_102_444_800})()

    local = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    cloud = OneLakeWriter(
        "workspace-id",
        "lakehouse-id",
        workspace_name="Operations Workspace",
        lakehouse_name="Inventory",
        table_schema="dbo",
        credential=Credential(),
    )

    assert local.table_uri("bronze", "resources") == str(tmp_path / "Tables/bronze_resources")
    assert cloud.table_uri("silver", "vm_inventory") == (
        "abfss://workspace-id@onelake.dfs.fabric.microsoft.com/"
        "lakehouse-id/Tables/dbo/silver_vm_inventory"
    )


def test_cloud_writer_uses_workspace_filesystem_and_lakehouse_prefix() -> None:
    calls = []

    class Directory:
        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"
            calls.append("created")

    class File:
        def upload_data(self, content, overwrite):
            calls.append((content, overwrite))

    class FileSystem:
        def get_directory_client(self, path):
            calls.append(path)
            return Directory()

        def get_file_client(self, path):
            calls.append(path)
            return File()

    class Service:
        def get_file_system_client(self, name):
            calls.append(name)
            return FileSystem()

    writer = OneLakeWriter("workspace", "lakehouse", service_client=Service())

    writer.ensure_directory("bronze/resources")
    writer.write_json("ontology/metadata/catalog.json", {"ok": True})

    assert "workspace" in calls
    assert "lakehouse/Files/bronze/resources" in calls
    assert "lakehouse/Files/ontology/metadata/catalog.json" in calls


def test_cloud_directory_creation_is_idempotent() -> None:
    class Directory:
        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"
            error = ResourceModifiedError("already exists")
            error.status_code = 412
            error.error_code = "ConditionNotMet"
            raise error

    class FileSystem:
        def get_directory_client(self, _path):
            return Directory()

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    OneLakeWriter("workspace", "lakehouse", service_client=Service()).ensure_directory(
        "bronze/resources"
    )


@pytest.mark.parametrize("operation", ["directory", "sync_lock"])
@pytest.mark.parametrize(
    ("status", "code", "error_type"),
    [
        (409, "PathConflict", ResourceExistsError),
        (403, "AuthorizationPermissionMismatch", HttpResponseError),
    ],
)
def test_cloud_directory_creation_surfaces_unrelated_failures(
    operation: str, status: int, code: str, error_type: type[HttpResponseError],
) -> None:
    error = error_type(code)
    error.status_code = status
    error.error_code = code

    class FileSystem:
        def get_directory_client(self, _path):
            return self

        def create_directory(self, **_kwargs):
            raise error

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    writer = OneLakeWriter("workspace", "lakehouse", service_client=Service())
    with pytest.raises(error_type) as raised:
        if operation == "directory":
            writer.ensure_directory("bronze/resources")
        else:
            with writer.sync_lock():
                pytest.fail("directory creation failed")
    assert raised.value is error


def test_cloud_sync_lock_preserves_existing_metadata_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import storage.onelake_writer as module

    directory = {"unchanged": True}

    class FileSystem:
        def get_directory_client(self, _path):
            return self

        def get_file_client(self, _path):
            return self

        def create_directory(self, **kwargs):
            if kwargs.get("if_none_match") != "*":
                directory["unchanged"] = False
                return
            error = ResourceModifiedError("already exists")
            error.status_code = 412
            error.error_code = "ConditionNotMet"
            raise error

        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    class Lease:
        def __init__(self, _file_client):
            pass

        def acquire(self, *, lease_duration):
            pass

        def renew(self):
            pass

        def release(self):
            pass

    monkeypatch.setattr(module, "DataLakeLeaseClient", Lease)
    with OneLakeWriter("workspace", "lakehouse", service_client=Service()).sync_lock():
        pass

    assert directory["unchanged"]


def _lease_error(code: str) -> HttpResponseError:
    error = HttpResponseError(message=code)
    error.error_code = code
    error.status_code = 409 if code == "LeaseAlreadyPresent" else 412
    return error


def test_cloud_sync_lock_refuses_active_lease_without_breaking() -> None:
    events: list[str] = []

    class Directory:
        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"
            events.append("create_directory")

    class File:
        def create_file(self, *, if_none_match):
            assert if_none_match == "*"
            events.append("create_file")

    class FileSystem:
        def get_directory_client(self, _path):
            return Directory()

        def get_file_client(self, _path):
            return File()

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    class Lease:
        def __init__(self, _file_client):
            pass

        def acquire(self, *, lease_duration):
            events.append(f"acquire:{lease_duration}")
            raise _lease_error("LeaseAlreadyPresent")

        def break_lease(self, *, lease_break_period):
            raise AssertionError("an active lease must never be broken")

        def release(self):
            events.append("release")

    import storage.onelake_writer as module

    original = module.DataLakeLeaseClient
    module.DataLakeLeaseClient = Lease
    try:
        with pytest.raises(
            RuntimeError,
            match="Fabric synchronization is already running",
        ), OneLakeWriter(
            "workspace",
            "lakehouse",
            service_client=Service(),
        ).sync_lock():
            events.append("inside")
    finally:
        module.DataLakeLeaseClient = original

    assert events == [
        "create_directory",
        "create_file",
        f"acquire:{LEASE_DURATION_SECONDS}",
    ]


@pytest.mark.parametrize("conflict", ["exists", "condition", "lease"])
def test_cloud_sync_lock_creation_preserves_incumbent_lease(
    monkeypatch: pytest.MonkeyPatch, conflict: str,
) -> None:
    import storage.onelake_writer as module

    incumbent = object()
    holder = {"lease": incumbent}

    class FileSystem:
        def get_directory_client(self, _path):
            return self

        def get_file_client(self, _path):
            return self

        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"

        def create_file(self, **kwargs):
            if kwargs.get("if_none_match") == "*":
                if conflict == "exists":
                    error = ResourceExistsError("already exists")
                    error.status_code = 409
                    error.error_code = "PathAlreadyExists"
                elif conflict == "condition":
                    error = ResourceModifiedError("condition not met")
                    error.status_code = 412
                    error.error_code = "ConditionNotMet"
                else:
                    error = _lease_error("LeaseIdMissing")
                    error.status_code = 412
                raise error
            holder["lease"] = None

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    class Lease:
        def __init__(self, _file_client):
            pass

        def acquire(self, *, lease_duration):
            if holder["lease"] is not None:
                raise _lease_error("LeaseAlreadyPresent")
            holder["lease"] = self

        def renew(self):
            pass

        def release(self):
            holder["lease"] = None

    monkeypatch.setattr(module, "DataLakeLeaseClient", Lease)
    with (
        pytest.raises(RuntimeError, match="synchronization is already running"),
        OneLakeWriter("workspace", "lakehouse", service_client=Service()).sync_lock(),
    ):
        pytest.fail("the existing lease was broken")

    assert holder["lease"] is incumbent


def test_cloud_sync_lock_tolerates_lease_id_mismatch_on_release() -> None:
    """A concurrent sync may break and re-acquire our lease before we exit.

    ``release()`` then fails with LeaseIdMismatchWithLeaseOperation because
    the lease ID we hold is stale. That must not fail the sync: the publish
    work inside the ``with`` block already completed successfully.
    """

    class Directory:
        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"

    class File:
        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

    class FileSystem:
        def get_directory_client(self, _path):
            return Directory()

        def get_file_client(self, _path):
            return File()

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    class Lease:
        def __init__(self, _file_client):
            pass

        def acquire(self, *, lease_duration):
            pass

        def renew(self):
            pass

        def release(self):
            raise _lease_error("LeaseIdMismatchWithLeaseOperation")

    import storage.onelake_writer as module

    original = module.DataLakeLeaseClient
    module.DataLakeLeaseClient = Lease
    completed = False
    try:
        with OneLakeWriter("workspace", "lakehouse", service_client=Service()).sync_lock():
            completed = True
    finally:
        module.DataLakeLeaseClient = original

    assert completed


def test_cloud_sync_lock_renews_finite_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renewed = threading.Event()
    durations: list[int] = []

    class Directory:
        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"

    class File:
        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

    class FileSystem:
        def get_directory_client(self, _path):
            return Directory()

        def get_file_client(self, _path):
            return File()

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    class Lease:
        def __init__(self, _file_client):
            pass

        def acquire(self, *, lease_duration):
            durations.append(lease_duration)

        def renew(self):
            renewed.set()

        def release(self):
            pass

    import storage.onelake_writer as module

    monkeypatch.setattr(module, "DataLakeLeaseClient", Lease)
    monkeypatch.setattr(
        module,
        "_SYNC_LEASE_RENEW_INTERVAL_SECONDS",
        0.001,
    )

    with OneLakeWriter(
        "workspace",
        "lakehouse",
        service_client=Service(),
    ).sync_lock() as lock:
        assert renewed.wait(timeout=1)
        lock.assert_held()

    assert durations == [LEASE_DURATION_SECONDS]


def test_cloud_sync_lock_fails_closed_after_renewal_loss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renewal_attempted = threading.Event()

    class Directory:
        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"

    class File:
        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

    class FileSystem:
        def get_directory_client(self, _path):
            return Directory()

        def get_file_client(self, _path):
            return File()

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    class Lease:
        def __init__(self, _file_client):
            pass

        def acquire(self, *, lease_duration):
            pass

        def renew(self):
            renewal_attempted.set()
            raise _lease_error("LeaseLost")

        def release(self):
            raise AssertionError("a lost lease must not release a peer")

    import storage.onelake_writer as module

    monkeypatch.setattr(module, "DataLakeLeaseClient", Lease)
    monkeypatch.setattr(
        module,
        "_SYNC_LEASE_RENEW_INTERVAL_SECONDS",
        0.001,
    )

    with pytest.raises(LeaseLostError), OneLakeWriter(
        "workspace",
        "lakehouse",
        service_client=Service(),
    ).sync_lock():
        assert renewal_attempted.wait(timeout=1)


def _cloud_writer_with_lease(monkeypatch: pytest.MonkeyPatch, lease: object) -> OneLakeWriter:
    import storage.onelake_writer as module

    class FileSystem:
        def get_directory_client(self, _path):
            return self

        def get_file_client(self, _path):
            return self

        def create_directory(self, *, if_none_match):
            assert if_none_match == "*"

        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

    class Service:
        def get_file_system_client(self, _name):
            return FileSystem()

    monkeypatch.setattr(module, "DataLakeLeaseClient", lambda _file: lease)
    return OneLakeWriter("workspace", "lakehouse", service_client=Service())


@pytest.mark.parametrize("renewal_fails", [False, True])
def test_cloud_sync_lock_expires_during_stalled_renewal(
    monkeypatch: pytest.MonkeyPatch, renewal_fails: bool,
) -> None:
    import storage.onelake_writer as module
    from storage import renewing_run

    clock = {"now": 0.0}
    renewal_started = threading.Event()
    finish_renewal = threading.Event()
    released = threading.Event()

    class Lease:
        def acquire(self, *, lease_duration):
            assert lease_duration == LEASE_DURATION_SECONDS

        def renew(self):
            renewal_started.set()
            assert finish_renewal.wait(2)
            if renewal_fails:
                raise _lease_error("LeaseLost")

        def release(self):
            released.set()

    monkeypatch.setattr(module, "monotonic", lambda: clock["now"], raising=False)
    monkeypatch.setattr(renewing_run, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(module, "_SYNC_LEASE_RENEW_INTERVAL_SECONDS", 0.001)
    writer = _cloud_writer_with_lease(monkeypatch, Lease())
    guard = None
    try:
        with pytest.raises(LeaseLostError, match="validity expired"), writer.sync_lock() as guard:
            assert renewal_started.wait(1)
            clock["now"] = LEASE_DURATION_SECONDS + 1
            try:
                with pytest.raises(LeaseLostError, match="validity expired"):
                    guard.assert_held()
            finally:
                finish_renewal.set()
    finally:
        finish_renewal.set()
    assert guard is not None
    with pytest.raises(LeaseLostError, match="validity expired"):
        guard.assert_held()
    assert not released.is_set()


def test_cloud_sync_lock_rejects_expired_acquisition(monkeypatch: pytest.MonkeyPatch) -> None:
    import storage.onelake_writer as module
    from storage import renewing_run

    clock = {"now": 0.0}

    class Lease:
        def acquire(self, *, lease_duration):
            clock["now"] = lease_duration + 1

        def renew(self):
            pytest.fail("expired acquisition started renewal")

        def release(self):
            pass

    monkeypatch.setattr(module, "monotonic", lambda: clock["now"], raising=False)
    monkeypatch.setattr(renewing_run, "monotonic", lambda: clock["now"])
    writer = _cloud_writer_with_lease(monkeypatch, Lease())
    with pytest.raises(LeaseLostError, match="validity expired"), writer.sync_lock():
        pytest.fail("expired acquisition admitted work")


def test_cloud_sync_lock_reports_renewal_failure_during_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import storage.onelake_writer as module

    renewal_started = threading.Event()
    finish_renewal = threading.Event()
    stop_requested = threading.Event()
    released = threading.Event()

    class ObservedStop:
        def __init__(self):
            self.event = threading.Event()

        def wait(self, timeout):
            return self.event.wait(timeout)

        def set(self):
            stop_requested.set()
            self.event.set()

    class Lease:
        def acquire(self, *, lease_duration):
            pass

        def renew(self):
            renewal_started.set()
            assert finish_renewal.wait(2)
            raise _lease_error("LeaseLost")

        def release(self):
            released.set()

    monkeypatch.setattr(
        module,
        "threading",
        SimpleNamespace(Event=ObservedStop, Lock=threading.Lock, Thread=threading.Thread),
    )
    monkeypatch.setattr(module, "_SYNC_LEASE_RENEW_INTERVAL_SECONDS", 0.001)
    writer = _cloud_writer_with_lease(monkeypatch, Lease())

    def finish_after_stop():
        if stop_requested.wait(2):
            finish_renewal.set()

    helper = threading.Thread(target=finish_after_stop)
    helper.start()
    try:
        with (
            pytest.raises(LeaseLostError, match="Fabric synchronization lease was lost"),
            writer.sync_lock(),
        ):
            assert renewal_started.wait(1)
    finally:
        finish_renewal.set()
        helper.join(2)
    assert stop_requested.is_set()
    assert not helper.is_alive()
    assert not released.is_set()
