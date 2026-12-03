from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest

import storage.datasets as datasets_module
from onboarding.graph_normalize import Normalizer
from onboarding.ingestion_storage import DatasetStore
from storage.datasets import DatasetStore as NeutralDatasetStore
from storage.onelake_documents import DocumentConflictError, DocumentSnapshot

FIXTURE = Path(__file__).parent / "fixtures" / "mock_arg_responses.json"


def test_store_writes_jsonl_parquet_and_ontology_metadata(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text())
    graph = Normalizer().normalize(payload, datetime(2026, 8, 17, tzinfo=UTC))
    store = DatasetStore(tmp_path)

    manifest = store.publish(graph, payload, {"runId": "run-1"})

    assert (tmp_path / "current/entities/VirtualMachine.jsonl").exists()
    parquet = tmp_path / "current/entities/VirtualMachine.parquet"
    assert parquet.exists()
    assert pq.read_table(parquet).num_rows == 1
    ontology = json.loads((tmp_path / "current/ontology/ontology.json").read_text())
    assert "VirtualMachine" in ontology["entityTypes"]
    assert "belongsTo" in ontology["relationshipTypes"]
    assert manifest["datasets"]["entities/VirtualMachine"]["rowCount"] == 1
    assert (tmp_path / "current").is_symlink() or sys.platform == "win32"
    assert not (tmp_path / "current/queries/resources.jsonl").exists()


def test_store_converts_parquet_rows_in_bounded_batches(
    tmp_path: Path,
    monkeypatch,
) -> None:
    batch_size = 8
    rows = [
        {"id": f"resource-{index}", "payload": {"value": "x" * 128}}
        for index in range(batch_size * 2 + 3)
    ]
    observed_batch_sizes: list[int] = []
    original = datasets_module._parquet_table

    def recording_table(rows, *, schema=None):
        observed_batch_sizes.append(len(rows))
        return original(rows, schema=schema)

    monkeypatch.setattr(datasets_module, "_PARQUET_BATCH_SIZE", batch_size)
    monkeypatch.setattr(datasets_module, "_parquet_table", recording_table)

    NeutralDatasetStore(tmp_path).publish(
        {"entities/Resource": rows},
        {},
        {"runId": "bounded-parquet"},
    )

    assert observed_batch_sizes == [
        batch_size,
        batch_size,
        3,
        batch_size,
        batch_size,
        3,
    ]
    assert pq.read_table(
        tmp_path / "current/entities/Resource.parquet"
    ).num_rows == len(rows)


def test_store_unifies_parquet_schema_across_batch_boundaries(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(datasets_module, "_PARQUET_BATCH_SIZE", 2)
    rows = [
        {"id": "one", "score": 1},
        {"id": "two", "score": 2},
        {"id": "three", "score": 3.5},
    ]

    NeutralDatasetStore(tmp_path).publish(
        {"entities/Resource": rows},
        {},
        {"runId": "widened-parquet-schema"},
    )

    parquet_rows = pq.read_table(
        tmp_path / "current/entities/Resource.parquet"
    ).to_pylist()
    assert {row["id"]: row["score"] for row in parquet_rows} == {
        "one": 1.0,
        "two": 2.0,
        "three": 3.5,
    }


def test_store_is_idempotent_for_same_content(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text())
    graph = Normalizer().normalize(payload, datetime(2026, 8, 17, tzinfo=UTC))
    store = DatasetStore(tmp_path)

    first = store.publish(graph, payload, {"runId": "run-1"})
    second = store.publish(graph, payload, {"runId": "run-2"})

    assert first["contentHash"] == second["contentHash"]
    assert second["changedDatasets"] == []


@pytest.mark.parametrize("delayed_name", ["current.json", "state/dataset_hashes.json"])
def test_guarded_remote_publish_fences_a_delayed_write(monkeypatch, delayed_name) -> None:
    class Storage:
        def __init__(self) -> None:
            self.mutex = threading.Lock()
            self.documents = {}
            self.leases = {}
            self.version = 0
            self.started = threading.Event()
            self.resume = threading.Event()

        def makedirs(self, *_args, **_kwargs) -> None:
            pass

    storage = Storage()

    class Documents:
        def __init__(self, _root) -> None:
            pass

        def read_snapshot(self, name):
            with storage.mutex:
                payload, etag = storage.documents.get(name, ({}, None))
                return DocumentSnapshot(dict(payload), etag)

        def create_only(self, name, payload, *, before_commit):
            before_commit()
            with storage.mutex:
                if name in storage.documents:
                    raise DocumentConflictError("already exists")
                storage.version += 1
                etag = str(storage.version)
                storage.documents[name] = (dict(payload), etag)
                return DocumentSnapshot(dict(payload), etag)

        def replace_if_match(
            self, name, payload, *, expected_etag, destination_lease_id, before_commit
        ):
            before_commit()
            if name == delayed_name and threading.current_thread().name == "old-publisher":
                storage.started.set()
                if not storage.resume.wait(10):
                    raise AssertionError("delayed write was not resumed")
            with storage.mutex:
                if (
                    storage.leases.get(name) != destination_lease_id
                    or storage.documents[name][1] != expected_etag
                ):
                    raise DocumentConflictError("lease or ETag changed")
                storage.version += 1
                etag = str(storage.version)
                storage.documents[name] = (dict(payload), etag)
                return DocumentSnapshot(dict(payload), etag)

    class Lease:
        def __init__(self, _root, *, lock_document, create_if_missing):
            assert not create_if_missing
            self.name = lock_document
            self.id = uuid.uuid4().hex

        @property
        def lease_id(self):
            self.assert_held()
            return self.id

        def assert_held(self):
            if storage.leases.get(self.name) != self.id:
                raise RuntimeError("lease lost")

    @contextmanager
    def lease_context(lock):
        with storage.mutex:
            if lock.name in storage.leases:
                raise RuntimeError("lease contended")
            storage.leases[lock.name] = lock.id
        try:
            yield lock
        finally:
            with storage.mutex:
                if storage.leases.get(lock.name) == lock.id:
                    del storage.leases[lock.name]

    monkeypatch.setattr(datasets_module, "OneLakeDocumentStore", Documents)
    monkeypatch.setattr(datasets_module, "RunLock", Lease)
    monkeypatch.setattr(datasets_module, "renewing_run_lock", lease_context)

    def store():
        result = NeutralDatasetStore.__new__(NeutralDatasetStore)
        result._document_root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files"
        result._guarded_publication = None
        result.root = "lake/Files"
        result.fs = storage
        result.is_remote = True
        result.retain_raw_queries = False
        result._publication_hashes = lambda: dict(
            storage.documents.get("state/dataset_hashes.json", ({}, None))[0]
        )
        result._current_datasets = lambda _names: {}
        result._current_ontology = lambda: None
        result._write_generation = lambda _data, _ontology, _manifest, run: f"generations/{run}"
        return result

    errors = []

    def delayed_publish():
        try:
            store().publish(
                {"entities/Resource": [{"id": "old"}]}, {}, {"runId": "old"},
                assert_lock_held=lambda: None,
            )
        except DocumentConflictError as exc:
            errors.append(exc)

    worker = threading.Thread(target=delayed_publish, name="old-publisher")
    worker.start()
    try:
        assert storage.started.wait(10)
        with storage.mutex:
            storage.leases.clear()
        store().publish(
            {"entities/Resource": [{"id": "new"}]}, {}, {"runId": "new"},
            assert_lock_held=lambda: None,
        )
    finally:
        storage.resume.set()
        worker.join(timeout=10)

    assert not worker.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], DocumentConflictError)
    assert storage.documents["current.json"][0] == {"generation": "new"}
    assert storage.documents["state/dataset_hashes.json"][0]["entities/Resource"]


@pytest.mark.parametrize(
    ("field", "first_value", "second_value"),
    [
        ("observed_at", "2026-09-01T00:00:00Z", "2026-09-02T00:00:00Z"),
        ("ingested_at", "2026-09-01T00:00:00Z", "2026-09-02T00:00:00Z"),
        ("run_id", "source-run-1", "source-run-2"),
        (
            "lastObservedTimestamp",
            "2026-09-01T00:00:00Z",
            "2026-09-02T00:00:00Z",
        ),
    ],
)
def test_store_integrity_hash_covers_semantically_volatile_fields(
    tmp_path: Path,
    field: str,
    first_value: str,
    second_value: str,
) -> None:
    store = NeutralDatasetStore(tmp_path)
    first = store.publish(
        {"entities/Resource": [{"id": "resource-1", field: first_value}]},
        {},
        {"runId": "integrity-run-1"},
        ontology={"generatedAt": first_value},
    )
    second = store.publish(
        {"entities/Resource": [{"id": "resource-1", field: second_value}]},
        {},
        {"runId": "integrity-run-2"},
        ontology={"generatedAt": second_value},
    )

    first_detail = first["datasets"]["entities/Resource"]
    second_detail = second["datasets"]["entities/Resource"]
    assert first_detail["contentHash"] == second_detail["contentHash"]
    assert first_detail["integrityHash"] != second_detail["integrityHash"]
    assert first["datasets"]["ontology/ontology"]["integrityHash"]
    assert second["datasets"]["ontology/ontology"]["integrityHash"]
    assert first["integrityHash"] != second["integrityHash"]


def test_store_can_retain_raw_queries_when_explicitly_enabled(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text())
    graph = Normalizer().normalize(payload, datetime(2026, 8, 17, tzinfo=UTC))

    DatasetStore(tmp_path, retain_raw_queries=True).publish(graph, payload, {"runId": "raw-run"})

    assert (tmp_path / "current/queries/resources.jsonl").exists()


def test_generation_written_through_aiops_shim_reads_through_neutral_store(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text())
    graph = Normalizer().normalize(payload, datetime(2026, 8, 17, tzinfo=UTC))

    DatasetStore(tmp_path).publish(graph, payload, {"runId": "compat-run"})

    rows = NeutralDatasetStore(tmp_path).read_dataset("entities/VirtualMachine")
    assert rows[0]["id"].endswith("/virtualmachines/vm-prod-01")


def test_partial_publish_retains_absent_datasets_and_ontology(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text())
    graph = Normalizer().normalize(payload, datetime(2026, 8, 17, tzinfo=UTC))
    store = DatasetStore(tmp_path)
    store.publish(graph, payload, {"runId": "full-run"})

    partial = NeutralDatasetStore(tmp_path).publish(
        {"inventory/os_observations": [{"resource_id": "inventory-only"}]},
        {},
        {"runId": "partial-run"},
    )

    assert NeutralDatasetStore(tmp_path).read_dataset("entities/VirtualMachine")
    assert NeutralDatasetStore(tmp_path).read_dataset("relationships/relationships")
    assert NeutralDatasetStore(tmp_path).read_dataset("inventory/os_observations") == [
        {"resource_id": "inventory-only"}
    ]
    ontology_files = list((tmp_path / "current/ontology").glob("ontology.json"))
    assert len(ontology_files) == 1
    assert json.loads(ontology_files[0].read_text())["entityTypes"]
    assert "entities/VirtualMachine" not in partial["changedDatasets"]


def test_partial_publish_preserves_hash_baseline_for_next_full_publish(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text())
    graph = Normalizer().normalize(payload, datetime(2026, 8, 17, tzinfo=UTC))
    store = DatasetStore(tmp_path)
    first = store.publish(graph, payload, {"runId": "full-run-1"})
    NeutralDatasetStore(tmp_path).publish(
        {"inventory/os_observations": [{"resource_id": "inventory-only"}]},
        {},
        {"runId": "partial-run"},
    )

    second = store.publish(graph, payload, {"runId": "full-run-2"})

    assert first["changedDatasets"]
    assert second["changedDatasets"] == []


def test_partial_publish_recovers_after_pointer_switch_before_hash_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NeutralDatasetStore(tmp_path)
    store.publish({"first/rows": [{"id": "first"}]}, {}, {"runId": "first"})
    original_write = datasets_module._atomic_text

    def fail_hash_update(path, content):
        if Path(path) == store.hash_path:
            raise OSError("hash update interrupted")
        original_write(path, content)

    with monkeypatch.context() as patch:
        patch.setattr(datasets_module, "_atomic_text", fail_hash_update)
        with pytest.raises(OSError, match="hash update interrupted"):
            store.publish({"second/rows": [{"id": "second"}]}, {}, {"runId": "second"})

    recovered = store.publish(
        {"third/rows": [{"id": "third"}]}, {}, {"runId": "third"}
    )

    assert store.read_dataset("first/rows") == [{"id": "first"}]
    assert store.read_dataset("second/rows") == [{"id": "second"}]
    assert store.read_dataset("third/rows") == [{"id": "third"}]
    assert "second/rows" not in recovered["changedDatasets"]


def test_guarded_remote_publish_recovers_after_pointer_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fsspec

    import storage.fs as fs_module

    fs = fsspec.filesystem("memory", skip_instance_cache=True)
    root = "/publisher-recovery"
    versions: dict[str, int] = {}
    fail_hash_update = False

    class Documents:
        def __init__(self, _root):
            pass

        def read_snapshot(self, name):
            if name not in versions:
                return DocumentSnapshot({}, None)
            with fs.open(f"{root}/{name}", "rt") as handle:
                return DocumentSnapshot(json.load(handle), str(versions[name]))

        def create_only(self, name, payload, *, before_commit):
            before_commit()
            if name in versions:
                raise DocumentConflictError("already exists")
            return self._write(name, payload)

        def replace_if_match(
            self, name, payload, *, expected_etag, destination_lease_id, before_commit
        ):
            before_commit()
            assert destination_lease_id == "lease"
            if str(versions[name]) != expected_etag:
                raise DocumentConflictError("changed")
            if name == "state/dataset_hashes.json" and fail_hash_update:
                raise OSError("hash update interrupted")
            return self._write(name, payload)

        def _write(self, name, payload):
            versions[name] = versions.get(name, 0) + 1
            with fs.open(f"{root}/{name}", "wt") as handle:
                json.dump(payload, handle)
            return DocumentSnapshot(dict(payload), str(versions[name]))

    class Lease:
        lease_id = "lease"

        def __init__(self, *_args, **_kwargs):
            pass

        def assert_held(self):
            pass

    @contextmanager
    def lease_context(lock):
        yield lock

    monkeypatch.setattr(fs_module, "resolve_fs", lambda _uri: (fs, root))
    monkeypatch.setattr(datasets_module, "OneLakeDocumentStore", Documents)
    monkeypatch.setattr(datasets_module, "RunLock", Lease)
    monkeypatch.setattr(datasets_module, "renewing_run_lock", lease_context)
    store = NeutralDatasetStore("abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files")
    store.publish({"first/rows": [{"id": "first"}]}, {}, {"runId": "first"},
                  assert_lock_held=lambda: None)
    fail_hash_update = True
    with pytest.raises(OSError, match="hash update interrupted"):
        store.publish({"second/rows": [{"id": "second"}]}, {}, {"runId": "second"},
                      assert_lock_held=lambda: None)
    fail_hash_update = False
    store.publish({"third/rows": [{"id": "third"}]}, {}, {"runId": "third"},
                  assert_lock_held=lambda: None)
    assert store.read_dataset("second/rows") == [{"id": "second"}]
    assert store.read_dataset("third/rows") == [{"id": "third"}]


def test_partial_publish_rejects_corrupted_active_manifest(tmp_path: Path) -> None:
    store = NeutralDatasetStore(tmp_path)
    store.publish({"first/rows": [{"id": "first"}]}, {}, {"runId": "first"})
    manifest_path = Path(store.current_generation()) / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["datasets"]["first/rows"]["contentHash"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest))

    with pytest.raises(ValueError, match="invalid content hash"):
        store.publish({"second/rows": [{"id": "second"}]}, {}, {"runId": "second"})
    assert store.read_dataset("first/rows") == [{"id": "first"}]


def test_windows_activation_retains_immutable_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = NeutralDatasetStore(tmp_path)
    monkeypatch.setattr(datasets_module.sys, "platform", "win32")

    store.publish(
        {"inventory/os_observations": [{"resource_id": "vm-1"}]},
        {},
        {"runId": "windows-run", "status": "completed"},
    )
    pinned_generation = store.generation_path("windows-run")

    store.publish(
        {"inventory/os_observations": [{"resource_id": "vm-2"}]},
        {},
        {"runId": "windows-run-2", "status": "completed"},
    )

    assert pinned_generation == store.generations / "windows-run"
    assert store.generation_path("windows-run") == pinned_generation
    assert store.read_datasets(
        ["inventory/os_observations"],
        generation=pinned_generation,
    ) == {"inventory/os_observations": [{"resource_id": "vm-1"}]}
    assert store.read_dataset("inventory/os_observations") == [
        {"resource_id": "vm-2"}
    ]


def test_windows_activation_restores_current_when_pointer_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = NeutralDatasetStore(tmp_path)
    monkeypatch.setattr(datasets_module.sys, "platform", "win32")
    store.publish(
        {"inventory/os_observations": [{"resource_id": "vm-1"}]},
        {},
        {"runId": "windows-run", "status": "completed"},
    )
    pointer_before = Path(store.pointer_path).read_text(encoding="utf-8")

    def fail_pointer_write(path: Path, content: str) -> None:
        raise OSError("simulated pointer failure")

    monkeypatch.setattr(datasets_module, "_atomic_text", fail_pointer_write)

    with pytest.raises(OSError, match="simulated pointer failure"):
        store.publish(
            {"inventory/os_observations": [{"resource_id": "vm-2"}]},
            {},
            {"runId": "windows-run-2", "status": "completed"},
        )

    assert Path(store.pointer_path).read_text(encoding="utf-8") == pointer_before
    assert store.read_dataset("inventory/os_observations") == [
        {"resource_id": "vm-1"}
    ]


def test_windows_generation_cleanup_is_bounded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = NeutralDatasetStore(tmp_path)
    monkeypatch.setattr(datasets_module.sys, "platform", "win32")

    for index in range(5):
        store.publish(
            {"inventory/os_observations": [{"resource_id": f"vm-{index}"}]},
            {},
            {"runId": f"windows-run-{index}", "status": "completed"},
        )

    generations = {
        path.name
        for path in store.generations.iterdir()
        if path.is_dir() and not path.name.startswith(".")
    }
    assert len(generations) == 3
    assert "windows-run-4" in generations
    assert Path(store.current_generation() or "").name == "windows-run-4"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX uses symlink activation")
def test_local_generation_cleanup_remains_bounded(tmp_path: Path) -> None:
    store = NeutralDatasetStore(tmp_path)

    for index in range(5):
        store.publish(
            {"inventory/os_observations": [{"resource_id": f"vm-{index}"}]},
            {},
            {"runId": f"local-run-{index}", "status": "completed"},
        )

    generations = {
        path.name
        for path in store.generations.iterdir()
        if path.is_dir() and not path.name.startswith(".")
    }
    assert generations == {"local-run-2", "local-run-3", "local-run-4"}
    assert Path(store.current_generation() or "").name == "local-run-4"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are not enforced on Windows")
def test_store_uses_owner_only_permissions(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text())
    graph = Normalizer().normalize(payload, datetime(2026, 8, 17, tzinfo=UTC))

    DatasetStore(tmp_path).publish(graph, payload, {"runId": "secure-run"})

    assert os.stat(tmp_path).st_mode & 0o777 == 0o700
    assert os.stat(tmp_path / "current/entities/VirtualMachine.jsonl").st_mode & 0o777 == 0o600
    assert os.stat(tmp_path / "current/entities/VirtualMachine.parquet").st_mode & 0o777 == 0o600


def test_run_lock_rejects_a_concurrent_writer(tmp_path: Path) -> None:
    from storage.locking import RunLock

    with (
        RunLock(tmp_path),
        pytest.raises(RuntimeError, match="already running"),
        RunLock(tmp_path),
    ):
        pass
