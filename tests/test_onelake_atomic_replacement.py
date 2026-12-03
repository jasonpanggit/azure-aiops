import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import (
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.core.pipeline.transport import HttpResponse, HttpTransport
from azure.storage.filedatalake import DataLakeFileClient

from onboarding.registry import ConnectionRegistry, RegistryConflictError
from onboarding.store import OneLakeRegistryStore
from ontology.subscription_connection import SubscriptionConnection
from ontology_discovery.runtime import ValidationFixtureLifecycle
from ontology_discovery.store import OntologyRunStore, RunClaimConflict
from storage.locking import LeaseLostError
from storage.onelake_documents import (
    DocumentConflictError,
    OneLakeDocumentStore,
    _create_remote_bytes,
    _replace_remote_bytes_atomic,
)


class Interrupted(BaseException):
    pass


class Filesystem:
    file_system_name = "workspace"

    def __init__(self):
        self.files = {"lake/state.json": (b'{"revision":1}', '"original"')}
        self.expected_destination = self.files["lake/state.json"]
        self.before_rename = None
        self.after_rename = None
        self.interrupt_flush = False
        self.cleanup_error = None

    def get_file_client(self, path):
        fs = self

        class File:
            def get_file_properties(self):
                if path not in fs.files:
                    error = ResourceNotFoundError("missing")
                    error.status_code = 404
                    error.error_code = "PathNotFound"
                    raise error
                return SimpleNamespace(etag=fs.files[path][1])

            def download_file(self, *, etag, match_condition):
                assert match_condition is MatchConditions.IfNotModified
                assert fs.files[path][1] == etag
                return SimpleNamespace(readall=lambda: fs.files[path][0])

            def create_file(self, *, if_none_match):
                assert if_none_match == "*"
                if path in fs.files:
                    raise ResourceExistsError("already exists")
                fs.files[path] = (b"", '"created"')
                return {"etag": '"created"'}

            def append_data(self, body, *, offset, length):
                assert offset == 0 and length == len(body)
                assert fs.files.get("lake/state.json") == fs.expected_destination
                fs.files[path] = (body, '"appended"')

            def flush_data(self, offset):
                assert offset == len(fs.files[path][0])
                if fs.interrupt_flush:
                    raise Interrupted()
                fs.files[path] = (fs.files[path][0], '"flushed"')
                return {"etag": '"flushed"'}

            def delete_file(self, *, etag, match_condition):
                if fs.cleanup_error is not None:
                    raise fs.cleanup_error
                if path not in fs.files:
                    error = ResourceNotFoundError("missing")
                    error.status_code = 404
                    error.error_code = "PathNotFound"
                    raise error
                assert match_condition is MatchConditions.IfNotModified
                if fs.files[path][1] != etag:
                    raise ResourceModifiedError("staging changed")
                del fs.files[path]

            def rename_file(self, destination, **kwargs):
                assert destination == "workspace/lake/state.json"
                assert kwargs["source_match_condition"] is MatchConditions.IfNotModified
                if fs.before_rename:
                    fs.before_rename(path)
                if fs.files[path][1] != kwargs["source_etag"]:
                    raise ResourceModifiedError("condition not met")
                if kwargs["match_condition"] is MatchConditions.IfMissing:
                    assert "etag" not in kwargs
                    if "lake/state.json" in fs.files:
                        raise ResourceExistsError("destination exists")
                else:
                    assert kwargs["match_condition"] is MatchConditions.IfNotModified
                    if fs.files["lake/state.json"][1] != kwargs["etag"]:
                        raise ResourceModifiedError("condition not met")
                fs.files["lake/state.json"] = (fs.files.pop(path)[0], '"committed"')
                if fs.after_rename:
                    fs.after_rename()
                kwargs["raw_response_hook"](SimpleNamespace(
                    http_response=SimpleNamespace(status_code=201, headers={"etag": '"committed"'}),
                ))

        return File()


def test_staging_never_truncates_live_file_and_commit_is_etag_guarded():
    fs = Filesystem()
    body = b'{"revision":2}'
    etag = _replace_remote_bytes_atomic(
        fs, "lake/state.json", body, expected_etag='"original"', name="state.json",
    )
    assert etag == '"committed"'
    assert fs.files == {"lake/state.json": (body, etag)}


def test_interrupted_upload_leaves_last_committed_document_unchanged():
    fs = Filesystem()
    fs.interrupt_flush = True
    with pytest.raises(Interrupted):
        _replace_remote_bytes_atomic(
            fs, "lake/state.json", b'{"revision":2}',
            expected_etag='"original"', name="state.json",
        )
    assert fs.files["lake/state.json"] == (b'{"revision":1}', '"original"')
    assert any(path.endswith(".tmp") for path in fs.files)


def test_concurrent_destination_commit_cannot_be_overwritten():
    fs = Filesystem()

    def competitor(_path):
        fs.files["lake/state.json"] = (b'{"revision":2,"competitor":true}', '"competitor"')

    fs.before_rename = competitor
    with pytest.raises(DocumentConflictError):
        _replace_remote_bytes_atomic(
            fs, "lake/state.json", b'{"revision":2,"stale":true}',
            expected_etag='"original"', name="state.json",
        )
    assert fs.files == {
        "lake/state.json": (b'{"revision":2,"competitor":true}', '"competitor"'),
    }


@pytest.mark.parametrize("concurrent", [False, True])
def test_run_store_commits_against_the_validated_remote_snapshot(tmp_path, concurrent):
    fs = Filesystem()
    documents = OneLakeDocumentStore(tmp_path)
    documents.is_remote = True
    documents._base = "lake"
    documents._file_system_client = fs
    store = OntologyRunStore(
        tmp_path / "unused.json", document_store=documents, document_name="state.json"
    )
    state = store._read_state()
    assert state["revision"] == 1
    state["revision"] += 1
    competing = b'{"revision":1,"fixture_retirements":{"fixture-id":{}}}'

    if concurrent:
        def competitor(_path):
            fs.files["lake/state.json"] = (competing, '"competitor"')

        fs.before_rename = competitor
        with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
            store._write_state(state, expected_revision=1)
        assert fs.files == {"lake/state.json": (competing, '"competitor"')}
    else:
        store._write_state(state, expected_revision=1)
        payload = json.loads(fs.files["lake/state.json"][0])
        assert payload["revision"] == 2
        assert payload["schema_version"] == store.SCHEMA_VERSION
        assert len(fs.files) == 1


@pytest.mark.parametrize("concurrent", [False, True])
def test_fixture_control_binds_remote_write_to_initial_snapshot(
    tmp_path, monkeypatch, concurrent
):
    fs = Filesystem()
    initial = b'{"revision":1,"last_fence":0,"drills":[]}'
    fs.files["lake/state.json"] = (initial, '"original"')
    fs.expected_destination = fs.files["lake/state.json"]
    documents = OneLakeDocumentStore(tmp_path)
    documents.is_remote = True
    documents._base = "lake"
    documents._file_system_client = fs
    monkeypatch.setattr(documents, "_path", lambda _name: "lake/state.json")
    lifecycle = ValidationFixtureLifecycle(
        connection_home=str(tmp_path / "connections"),
        source_connection_home=str(tmp_path / "source"),
        fixture_home=str(tmp_path / "fixture"),
        state_home=str(tmp_path / "state"),
        environment="validation",
        owner_id="fixture-owner",
        tenant_id="fixture-tenant",
        subscription_id="fixture-subscription",
    )
    lifecycle.documents = documents
    control = lifecycle._read_control()

    if concurrent:
        competing = b'{"revision":1,"last_fence":0,"drills":[{"status":"cleaning"}]}'
        fs.files["lake/state.json"] = (competing, '"competitor"')
        fs.expected_destination = fs.files["lake/state.json"]
        with pytest.raises(RuntimeError, match="fixture control changed"):
            lifecycle._write_control(control)
        assert fs.files == {"lake/state.json": (competing, '"competitor"')}
    else:
        lifecycle._write_control(control)
        assert json.loads(fs.files["lake/state.json"][0])["revision"] == 2
        assert len(fs.files) == 1


@pytest.mark.parametrize("when", ["before_write", "before_rename"])
def test_registry_binds_remote_write_to_initial_snapshot(tmp_path, monkeypatch, when):
    fs = Filesystem()
    initial = b'{"version":1,"revision":1,"connections":[]}'
    competing = b'{"version":1,"revision":1,"connections":[],"unknown":"preserve"}'
    fs.files["lake/state.json"] = (initial, '"original"')
    fs.expected_destination = fs.files["lake/state.json"]
    documents = OneLakeDocumentStore(tmp_path)
    documents.is_remote = True
    documents._base = "lake"
    documents._file_system_client = fs
    monkeypatch.setattr(documents, "_path", lambda _name: "lake/state.json")
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/registry"
    store = OneLakeRegistryStore(root)
    store.documents = documents
    registry = ConnectionRegistry(root, store=store)
    original_write = store.write

    def replace_before_write(payload, *, expected_revision, **kwargs):
        if when == "before_write":
            fs.files["lake/state.json"] = (competing, '"competitor"')
            fs.expected_destination = fs.files["lake/state.json"]
        original_write(payload, expected_revision=expected_revision, **kwargs)

    def replace_before_rename(_path):
        fs.files["lake/state.json"] = (competing, '"competitor"')

    monkeypatch.setattr(store, "write", replace_before_write)
    if when == "before_rename":
        fs.before_rename = replace_before_rename
    connection = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="subscription",
    )

    with pytest.raises(RegistryConflictError):
        registry.add(connection)

    assert fs.files == {"lake/state.json": (competing, '"competitor"')}


@pytest.mark.parametrize("concurrent", [False, True])
def test_registry_revision_barrier_uses_remote_snapshot(tmp_path, monkeypatch, concurrent):
    fs = Filesystem()
    initial = {
        "version": 1,
        "revision": 1,
        "connections": [{
            "connection_id": "unrelated",
            "tenant_id": "tenant",
            "subscription_id": "subscription",
            "legacy_field": {"retained": True},
        }],
    }
    initial_bytes = json.dumps(initial).encode()
    fs.files["lake/state.json"] = (initial_bytes, '"original"')
    fs.expected_destination = fs.files["lake/state.json"]
    documents = OneLakeDocumentStore(tmp_path)
    documents.is_remote = True
    documents._base = "lake"
    documents._file_system_client = fs
    monkeypatch.setattr(documents, "_path", lambda _name: "lake/state.json")
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/registry"
    store = OneLakeRegistryStore(root)
    store.documents = documents
    registry = ConnectionRegistry(root, store=store)
    _, revision, snapshot = registry.list_with_snapshot()
    competing = b'{"version":1,"revision":1,"connections":[]}'
    if concurrent:
        def competitor(_path):
            fs.files["lake/state.json"] = (competing, '"competitor"')

        fs.before_rename = competitor
        with pytest.raises(RegistryConflictError):
            registry.advance_revision(expected_revision=revision, expected_snapshot=snapshot)
        assert fs.files == {"lake/state.json": (competing, '"competitor"')}
    else:
        registry.advance_revision(expected_revision=revision, expected_snapshot=snapshot)
        payload = json.loads(fs.files["lake/state.json"][0])
        assert payload["revision"] == 2
        assert payload["connections"] == initial["connections"]


def test_registry_remote_create_rejects_concurrent_same_revision_creation(
    tmp_path, monkeypatch
):
    fs = Filesystem()
    del fs.files["lake/state.json"]
    documents = OneLakeDocumentStore(tmp_path)
    documents.is_remote = True
    documents._base = "lake"
    documents._file_system_client = fs
    monkeypatch.setattr(documents, "_path", lambda _name: "lake/state.json")
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/registry"
    store = OneLakeRegistryStore(root)
    store.documents = documents
    registry = ConnectionRegistry(root, store=store)
    original_write = store.write
    competing = b'{"version":1,"revision":0,"connections":[]}'

    def create_before_write(payload, *, expected_revision, **kwargs):
        fs.files["lake/state.json"] = (competing, '"competitor"')
        fs.expected_destination = fs.files["lake/state.json"]
        original_write(payload, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(store, "write", create_before_write)
    connection = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="subscription",
    )

    with pytest.raises(RegistryConflictError):
        registry.add(connection)

    assert fs.files == {"lake/state.json": (competing, '"competitor"')}


def test_registry_remote_lost_acknowledgment_rejects_stale_retry(tmp_path, monkeypatch):
    fs = Filesystem()
    initial = b'{"version":1,"revision":1,"connections":[]}'
    fs.files["lake/state.json"] = (initial, '"original"')
    fs.expected_destination = fs.files["lake/state.json"]
    documents = OneLakeDocumentStore(tmp_path)
    documents.is_remote = True
    documents._base = "lake"
    documents._file_system_client = fs
    monkeypatch.setattr(documents, "_path", lambda _name: "lake/state.json")
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/registry"
    store = OneLakeRegistryStore(root)
    store.documents = documents
    registry = ConnectionRegistry(root, store=store)
    _, revision, snapshot = registry.list_with_snapshot()
    original_replace = documents.replace_if_match

    def commit_without_ack(*args, **kwargs):
        original_replace(*args, **kwargs)
        raise OSError("synthetic acknowledgment loss")

    monkeypatch.setattr(documents, "replace_if_match", commit_without_ack)
    connection = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="subscription",
    )

    with pytest.raises(OSError, match="acknowledgment loss"):
        registry.add_many(
            [connection], expected_revision=revision, expected_snapshot=snapshot
        )
    committed = fs.files["lake/state.json"]
    with pytest.raises(RegistryConflictError):
        registry.add_many(
            [connection], expected_revision=revision, expected_snapshot=snapshot
        )

    assert fs.files == {"lake/state.json": committed}
    assert [row.connection_id for row in registry.list_with_snapshot()[0]] == ["new"]


def test_remote_initial_write_lost_ack_never_deletes_competing_document(tmp_path):
    from azure.core.exceptions import ResourceModifiedError

    destination = "lake/state.json"
    competing = (b'{"revision":2,"writer":"competitor"}', '"competitor"')

    class RacingFilesystem:
        file_system_name = "workspace"

        def __init__(self):
            self.files = {}

        def get_file_client(self, path):
            fs = self

            class File:
                def create_file(self, *, if_none_match):
                    assert if_none_match == "*"
                    if path in fs.files:
                        raise ResourceExistsError("already exists")
                    fs.files[path] = (b"", '"created"')
                    return {"etag": '"created"'}

                def append_data(self, body, *, offset, length):
                    assert offset == 0 and length == len(body)
                    fs.files[path] = (body, '"appended"')

                def flush_data(self, _offset):
                    fs.files[path] = (fs.files[path][0], '"flushed"')
                    fs.files[destination] = competing
                    raise OSError("synthetic lost flush acknowledgment")

                def delete_file(self, *, etag=None, match_condition=None):
                    if etag is not None and fs.files[path][1] != etag:
                        raise ResourceModifiedError("file changed")
                    fs.files.pop(path)

            return File()

    fs = RacingFilesystem()
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs

    with pytest.raises(OSError, match="lost flush acknowledgment"):
        store.create_only("state.json", {"revision": 1})

    assert fs.files[destination] == competing
    assert any(path.endswith(".tmp") for path in fs.files)


@pytest.mark.parametrize("operation", ["create_only", "create_text_only", "write"])
def test_remote_initial_publish_exposes_only_complete_destination(tmp_path, operation):
    fs = Filesystem()
    del fs.files["lake/state.json"]
    fs.expected_destination = None
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs
    expected_body = b"text" if operation == "create_text_only" else (
        b'{\n  "revision": 1\n}\n'
    )

    def before_rename(staging_path):
        assert "lake/state.json" not in fs.files
        assert fs.files[staging_path][0] == expected_body

    fs.before_rename = before_rename
    if operation == "create_text_only":
        store.create_text_only("state.json", "text")
    elif operation == "create_only":
        store.create_only("state.json", {"revision": 1})
    else:
        store.write("state.json", {"revision": 1}, expected_revision=0)

    assert fs.files == {"lake/state.json": (expected_body, '"committed"')}


@pytest.mark.parametrize("existing", [False, True])
def test_remote_revision_write_rechecks_lease_after_staging(tmp_path, existing):
    fs = Filesystem()
    if not existing:
        del fs.files["lake/state.json"]
        fs.expected_destination = None
    before = dict(fs.files)
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs

    def assert_held():
        if any(path.endswith(".tmp") for path in fs.files):
            raise LeaseLostError("test lease expired during staging")

    with pytest.raises(LeaseLostError, match="expired during staging"):
        store.write(
            "state.json",
            {"revision": 2},
            expected_revision=int(existing),
            before_commit=assert_held,
        )

    assert fs.files == before


def test_remote_initial_publish_interrupted_staging_leaves_destination_absent(tmp_path):
    fs = Filesystem()
    del fs.files["lake/state.json"]
    fs.expected_destination = None
    fs.interrupt_flush = True
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs

    with pytest.raises(Interrupted):
        store.create_only("state.json", {"revision": 1})
    assert "lake/state.json" not in fs.files
    assert any(path.endswith(".tmp") for path in fs.files)


@pytest.mark.parametrize("operation", ["create_only", "create_text_only", "write"])
def test_remote_initial_publish_rejects_competing_create(tmp_path, operation):
    fs = Filesystem()
    del fs.files["lake/state.json"]
    fs.expected_destination = None
    competing = (b'{"revision":1,"writer":"competitor"}', '"competitor"')
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs

    def create_competitor(_staging_path):
        fs.files["lake/state.json"] = competing

    fs.before_rename = create_competitor
    with pytest.raises(DocumentConflictError):
        if operation == "create_text_only":
            store.create_text_only("state.json", "text")
        elif operation == "create_only":
            store.create_only("state.json", {"revision": 1})
        else:
            store.write("state.json", {"revision": 1}, expected_revision=0)
    assert fs.files == {"lake/state.json": competing}


def test_remote_initial_publish_lost_rename_ack_preserves_newer_document(tmp_path):
    fs = Filesystem()
    del fs.files["lake/state.json"]
    fs.expected_destination = None
    competing = (b'{"revision":2,"writer":"competitor"}', '"competitor"')
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs

    def lose_ack_after_competing_update():
        fs.files["lake/state.json"] = competing
        raise OSError("synthetic lost rename acknowledgment")

    fs.after_rename = lose_ack_after_competing_update
    with pytest.raises(OSError, match="lost rename acknowledgment"):
        store.create_only("state.json", {"revision": 1})
    assert fs.files == {"lake/state.json": competing}

    fs.expected_destination = competing
    fs.after_rename = None
    with pytest.raises(DocumentConflictError):
        store.create_only("state.json", {"revision": 1})
    assert fs.files == {"lake/state.json": competing}


def test_registry_first_create_lost_ack_rejects_retry_of_absent_snapshot(
    tmp_path, monkeypatch
):
    fs = Filesystem()
    del fs.files["lake/state.json"]
    fs.expected_destination = None
    documents = OneLakeDocumentStore(tmp_path)
    documents.is_remote = True
    documents._base = "lake"
    documents._file_system_client = fs
    monkeypatch.setattr(documents, "_path", lambda _name: "lake/state.json")
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/registry"
    store = OneLakeRegistryStore(root)
    store.documents = documents
    registry = ConnectionRegistry(root, store=store)
    _, revision, snapshot = registry.list_with_snapshot()
    connection = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="subscription",
    )

    def lose_ack():
        raise OSError("synthetic lost rename acknowledgment")

    fs.after_rename = lose_ack
    with pytest.raises(OSError, match="lost rename acknowledgment"):
        registry.add_many(
            [connection], expected_revision=revision, expected_snapshot=snapshot
        )
    committed = fs.files["lake/state.json"]
    fs.after_rename = None
    with pytest.raises(RegistryConflictError):
        registry.add_many(
            [connection], expected_revision=revision, expected_snapshot=snapshot
        )
    assert fs.files == {"lake/state.json": committed}
    assert [row.connection_id for row in registry.list_with_snapshot()[0]] == ["new"]


def test_remote_initial_publish_preserves_changed_staging_source(tmp_path):
    fs = Filesystem()
    del fs.files["lake/state.json"]
    fs.expected_destination = None
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs

    def change_staging(path):
        fs.files[path] = (b"foreign content", '"foreign"')

    fs.before_rename = change_staging
    with pytest.raises(DocumentConflictError):
        store.create_only("state.json", {"revision": 1})
    assert "lake/state.json" not in fs.files
    assert any(body == b"foreign content" for body, _ in fs.files.values())


@pytest.mark.parametrize(
    "case", ["same", "changed", "conflict", "missing", "outage", "no_etag"]
)
def test_remote_staging_without_flush_etag_requires_matching_content(case):
    class File:
        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

        def append_data(self, body, *, offset, length):
            assert body == b"expected"

        def flush_data(self, _offset):
            return {}

        def get_file_properties(self):
            return SimpleNamespace(etag=None if case == "no_etag" else '"observed"')

        def download_file(self, *, etag, match_condition):
            assert etag == '"observed"'
            assert match_condition is MatchConditions.IfNotModified
            if case == "conflict":
                raise ResourceModifiedError("staging changed")
            if case in {"missing", "outage"}:
                error = ResourceNotFoundError("missing")
                error.status_code = 404
                error.error_code = "PathNotFound" if case == "missing" else "CapacityNotActive"
                raise error
            return SimpleNamespace(readall=lambda: b"other" if case == "changed" else b"expected")

    if case in {"changed", "conflict"}:
        with pytest.raises(DocumentConflictError, match="staging file changed"):
            _create_remote_bytes(File(), b"expected", name="state.json")
    elif case == "missing":
        with pytest.raises(DocumentConflictError, match="staging file disappeared"):
            _create_remote_bytes(File(), b"expected", name="state.json")
    elif case == "outage":
        with pytest.raises(ResourceNotFoundError):
            _create_remote_bytes(File(), b"expected", name="state.json")
    elif case == "no_etag":
        with pytest.raises(RuntimeError, match="staging file has no ETag"):
            _create_remote_bytes(File(), b"expected", name="state.json")
    else:
        assert _create_remote_bytes(File(), b"expected", name="state.json") == '"observed"'


def test_remote_initial_publish_uses_sdk_destination_and_source_headers(tmp_path):
    class Response(HttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = 201
            self.headers = {"etag": '"committed"', "x-ms-request-id": "test"}
            self.reason = "Created"
            self.content_type = "application/octet-stream"

        def body(self):
            return b""

        def close(self):
            pass

    class Transport(HttpTransport):
        def __init__(self):
            self.request = None

        def send(self, request, **_kwargs):
            assert "etag" not in _kwargs
            assert "source_etag" not in _kwargs
            self.request = request
            return Response(request)

        def open(self):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    transport = Transport()

    class FilesystemWithSdkRename:
        file_system_name = "workspace"

        def get_file_client(self, path):
            sdk_client = DataLakeFileClient(
                "https://example.dfs.core.windows.net",
                "workspace",
                path,
                credential=None,
                transport=transport,
            )

            class File:
                def create_file(self, *, if_none_match):
                    assert if_none_match == "*"

                def append_data(self, _body, *, offset, length):
                    assert offset == 0

                def flush_data(self, _offset):
                    return {"etag": '"staged"'}

                def rename_file(self, destination, **kwargs):
                    return sdk_client.rename_file(destination, **kwargs)

            return File()

    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = FilesystemWithSdkRename()
    store.create_only("state.json", {"revision": 1})

    assert transport.request.method == "PUT"
    assert transport.request.headers["If-None-Match"] == "*"
    assert transport.request.headers["x-ms-source-if-match"] == '"staged"'


@pytest.mark.parametrize("operation", ["create_only", "create_text_only", "write"])
def test_local_initial_create_never_exposes_partial_or_overwrites_competitor(
    tmp_path, monkeypatch, operation
):
    store = OneLakeDocumentStore(tmp_path)
    target = tmp_path / "state.json"
    expected = b"text" if operation == "create_text_only" else b'{\n  "revision": 1\n}\n'
    real_link = os.link
    real_replace = os.replace

    def create_competitor(source, destination):
        assert Path(destination) == target
        assert not target.exists()
        assert Path(source).read_bytes() == expected
        target.write_bytes(b"competitor")

    def competing_link(source, destination):
        create_competitor(source, destination)
        return real_link(source, destination)

    def competing_replace(source, destination):
        create_competitor(source, destination)
        return real_replace(source, destination)

    monkeypatch.setattr(os, "link", competing_link)
    monkeypatch.setattr(os, "replace", competing_replace)
    with pytest.raises(DocumentConflictError):
        if operation == "create_text_only":
            store.create_text_only("state.json", "text")
        elif operation == "create_only":
            store.create_only("state.json", {"revision": 1})
        else:
            store.write("state.json", {"revision": 1}, expected_revision=0)
    assert target.read_bytes() == b"competitor"
    assert not list(tmp_path.glob(".state.json.*.tmp"))


def test_local_initial_create_failure_does_not_publish_partial_document(tmp_path, monkeypatch):
    store = OneLakeDocumentStore(tmp_path)

    def fail_sync(_descriptor):
        raise OSError("synthetic synchronization failure")

    monkeypatch.setattr(os, "fsync", fail_sync)
    with pytest.raises(OSError, match="synchronization failure"):
        store.create_only("state.json", {"revision": 1})
    assert not (tmp_path / "state.json").exists()
    assert not list(tmp_path.glob(".state.json.*.tmp"))


@pytest.mark.parametrize("operation", ["create_only", "write"])
def test_local_initial_create_lost_ack_preserves_newer_document(tmp_path, monkeypatch, operation):
    store = OneLakeDocumentStore(tmp_path)
    target = tmp_path / "state.json"
    real_link = os.link

    def lose_ack_after_competing_update(source, destination):
        real_link(source, destination)
        target.unlink()
        target.write_bytes(b"competitor")
        raise OSError("synthetic lost link acknowledgment")

    monkeypatch.setattr(os, "link", lose_ack_after_competing_update)
    with pytest.raises(OSError, match="lost link acknowledgment"):
        if operation == "create_only":
            store.create_only("state.json", {"revision": 1})
        else:
            store.write("state.json", {"revision": 1}, expected_revision=0)
    assert target.read_bytes() == b"competitor"
    assert not list(tmp_path.glob(".state.json.*.tmp"))


def test_local_revision_write_still_updates_existing_empty_document(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    store.create_only("state.json", {})
    store.write("state.json", {"revision": 1}, expected_revision=0)
    assert store.read_snapshot("state.json").payload == {"revision": 1}


@pytest.mark.parametrize("body", ["[]", "not-json"])
def test_local_revision_write_does_not_replace_invalid_document(tmp_path, body):
    target = tmp_path / "state.json"
    target.write_text(body, encoding="utf-8")
    store = OneLakeDocumentStore(tmp_path)

    with pytest.raises(ValueError):
        store.write("state.json", {"revision": 1}, expected_revision=0)
    assert target.read_text(encoding="utf-8") == body


def test_changed_staging_source_cannot_replace_destination():
    fs = Filesystem()

    def alter_staging(path):
        fs.files[path] = (b"foreign content", '"foreign"')

    fs.before_rename = alter_staging
    with pytest.raises(DocumentConflictError):
        _replace_remote_bytes_atomic(
            fs, "lake/state.json", b'{"revision":2}',
            expected_etag='"original"', name="state.json",
        )
    assert fs.files["lake/state.json"] == (b'{"revision":1}', '"original"')
    assert any(body == b"foreign content" for body, _ in fs.files.values())


@pytest.mark.parametrize("operation", ["write", "replace_if_match"])
@pytest.mark.parametrize("code", ["BlobNotFound", "PathNotFound"])
def test_missing_path_during_rename_is_a_conflict(tmp_path, operation, code):
    fs = Filesystem()
    error = ResourceNotFoundError("path disappeared")
    error.status_code = 404
    error.error_code = code

    def remove_destination(_path):
        del fs.files["lake/state.json"]
        raise error

    fs.before_rename = remove_destination
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs
    with pytest.raises(DocumentConflictError, match="changed") as raised:
        if operation == "write":
            store.write("state.json", {"revision": 2}, expected_revision=1)
        else:
            store.replace_if_match("state.json", {"revision": 2}, expected_etag='"original"')
    assert raised.value.__cause__ is error
    assert fs.files == {}


@pytest.mark.parametrize("operation", ["write", "replace_if_match"])
@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("CapacityNotActive", 404),
        ("NotFound", 404),
        (None, 404),
        ("BlobNotFound", 503),
        ("PathNotFound", 403),
        ("CapacityNotActive", 412),
        ("BlobNotFound", 412),
    ],
)
def test_unavailable_path_during_rename_is_not_a_conflict(tmp_path, operation, code, status):
    fs = Filesystem()
    error = ResourceNotFoundError("storage unavailable")
    error.status_code = status
    error.error_code = code

    def unavailable(_path):
        raise error

    fs.before_rename = unavailable
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._base = "lake"
    store._file_system_client = fs
    with pytest.raises(ResourceNotFoundError) as raised:
        if operation == "write":
            store.write("state.json", {"revision": 2}, expected_revision=1)
        else:
            store.replace_if_match("state.json", {"revision": 2}, expected_etag='"original"')
    assert raised.value is error
    assert fs.files == {"lake/state.json": (b'{"revision":1}', '"original"')}


def test_unavailable_staging_cleanup_is_not_treated_as_missing():
    fs = Filesystem()
    error = ResourceNotFoundError("capacity unavailable")
    error.status_code = 404
    error.error_code = "CapacityNotActive"
    fs.cleanup_error = error

    def fail_rename(_path):
        raise ResourceModifiedError("destination changed")

    fs.before_rename = fail_rename
    with pytest.raises(ResourceNotFoundError) as raised:
        _replace_remote_bytes_atomic(
            fs, "lake/state.json", b'{"revision":2}',
            expected_etag='"original"', name="state.json",
        )
    assert raised.value is error
    assert isinstance(raised.value.__context__, DocumentConflictError)
    assert fs.files["lake/state.json"] == (b'{"revision":1}', '"original"')
