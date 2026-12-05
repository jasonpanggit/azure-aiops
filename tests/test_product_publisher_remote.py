"""Remote publisher behavior exercised with a lease-enforcing local service fake."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import pyarrow as pa
import pytest
from deltalake import DeltaTable, write_deltalake
from test_product_publisher_new import TABLE_CONTRACTS, product

import fabric.product_publisher as module
from fabric.product_publisher import (
    FabricProductPublisher,
    ProductPublicationSafetyError,
)
from storage.datasets import (
    AuthoritativeDatasetPublisher,
    DatasetStore,
    GenerationPointerConditions,
)
from storage.locking import LeaseLostError, RunLockContended
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore

FILES = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/data"
TABLES = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Tables"


class LeaseService:
    def __init__(self):
        self.mutex = Lock()
        self.current = None
        self.number = 0
        self.expire_on_replace = False
        self.observed_leases = []

    def acquire(self):
        with self.mutex:
            if self.current is not None:
                raise RunLockContended("busy")
            self.number += 1
            self.current = f"lease-{self.number}"
            return self.current

    def expire(self):
        with self.mutex:
            self.current = None

    def replace(self, documents, name, payload, expected_etag, lease):
        with self.mutex:
            if self.expire_on_replace:
                self.current = None
                self.expire_on_replace = False
            self.observed_leases.append(lease)
            if lease is None or lease != self.current:
                raise DocumentConflictError("lease expired")
            return documents.replace_if_match(
                name, payload, expected_etag=expected_etag
            )


@contextmanager
def fake_renewal(lock):
    lock.id = lock.service.acquire()
    try:
        yield lock
    finally:
        with lock.service.mutex:
            if lock.service.current == lock.id:
                lock.service.current = None


def make_publisher(tmp_path, monkeypatch, service, tokens=None):
    store = object.__new__(DatasetStore)
    store.is_remote = True
    store._document_root = FILES
    options_calls = tokens if tokens is not None else []

    def fresh_options():
        options_calls.append(len(options_calls) + 1)
        return {
            "azure_storage_token": str(options_calls[-1]),
            "azure_use_fabric_endpoint": "true",
        }

    publisher = FabricProductPublisher(
        store,
        product_name="inventory",
        table_contracts=TABLE_CONTRACTS,
        table_root=TABLES,
        storage_options_provider=fresh_options,
    )
    documents = OneLakeDocumentStore(tmp_path / "documents")

    class ServiceDocuments:
        def __getattr__(self, name):
            return getattr(documents, name)

        def replace_if_match(
            self, name, payload, *, expected_etag, destination_lease_id=None
        ):
            return service.replace(
                documents, name, payload, expected_etag, destination_lease_id
            )

    publisher._documents = ServiceDocuments()
    publisher._pointer = AuthoritativeDatasetPublisher(
        store, publisher._documents, publisher_identity="inventory-product"
    )
    monkeypatch.setattr(publisher, "_create_document", documents.create_only)
    monkeypatch.setattr(
        publisher, "_table_path", lambda name: tmp_path / "tables" / name
    )
    original_options = publisher._options

    def local_options():
        original_options()
        return {}

    monkeypatch.setattr(publisher, "_options", local_options)

    class FakeRunLock:
        def __init__(self, root, *, lock_document, create_if_missing):
            assert root == publisher.product_root
            assert lock_document == "current.json" and create_if_missing is False
            self.service = service
            self.id = None

        def assert_held(self):
            if self.id != self.service.current or self.id is None:
                raise LeaseLostError("expired")

        @property
        def lease_id(self):
            self.assert_held()
            return self.id

    monkeypatch.setattr(module, "RunLock", FakeRunLock)
    monkeypatch.setattr(module, "renewing_run_lock", fake_renewal)
    return publisher


def current(publisher):
    return GenerationPointerConditions.from_snapshot(publisher.read_pointer())


def test_remote_requires_exact_matching_safe_roots_and_fresh_options():
    store = object.__new__(DatasetStore)
    store.is_remote = True
    store._document_root = FILES
    for root in (
        None,
        TABLES.replace("lakehouse", "other"),
        TABLES.replace("workspace", "other"),
        TABLES + "?x=1",
        TABLES + "/bad schema",
        TABLES + "/../Tables",
    ):
        with pytest.raises(ProductPublicationSafetyError):
            FabricProductPublisher(
                store,
                product_name="inventory",
                table_contracts=TABLE_CONTRACTS,
                table_root=root,
                storage_options_provider=dict,
            )
    schema_tables = TABLES + "/other"
    publisher = FabricProductPublisher(
        store,
        product_name="inventory",
        table_contracts=TABLE_CONTRACTS,
        table_root=schema_tables,
        storage_options_provider=dict,
    )
    assert publisher._tables_root == schema_tables
    with pytest.raises(ProductPublicationSafetyError):
        FabricProductPublisher(
            store,
            product_name="inventory",
            table_contracts=TABLE_CONTRACTS,
            table_root=TABLES,
        )


def test_remote_creates_metadata_parent_directories(tmp_path, monkeypatch):
    publisher = make_publisher(tmp_path, monkeypatch, LeaseService())
    paths = []
    documents = []

    class Client:
        def get_directory_client(self, path):
            return SimpleNamespace(
                create_directory=lambda **kwargs: paths.append((path, kwargs))
            )

    monkeypatch.undo()
    publisher._documents = SimpleNamespace(
        _client=lambda: Client(),
        _base="lakehouse/Files/data/inventory-products",
        create_only=lambda name, payload: documents.append((name, payload)),
    )
    publisher._create_document("generations/one/schemas/table.json", {"x": 1})
    assert [path for path, _ in paths] == [
        "lakehouse/Files/data",
        "lakehouse/Files/data/inventory-products",
        "lakehouse/Files/data/inventory-products/generations",
        "lakehouse/Files/data/inventory-products/generations/one",
        "lakehouse/Files/data/inventory-products/generations/one/schemas",
    ]
    assert all(conditions == {"if_none_match": "*"} for _, conditions in paths)
    assert documents == [("generations/one/schemas/table.json", {"x": 1})]


def test_remote_retains_generations_empty_table_and_rollback(tmp_path, monkeypatch):
    service = LeaseService()
    tokens = []
    publisher = make_publisher(tmp_path, monkeypatch, service, tokens)
    first, second = product("first"), product("second", empty=True)
    publisher.publish(
        first, pointer_conditions=current(publisher), owner_id="a", fence=1
    )
    publisher.publish(
        second, pointer_conditions=current(publisher), owner_id="b", fence=2
    )
    publisher.rollback(
        target_generation="first",
        pointer_conditions=current(publisher),
        owner_id="c",
        fence=3,
    )
    assert publisher.read_pointer().pointer.active_generation == "first"
    assert DeltaTable(str(tmp_path / "tables/things_product_v1")).count() == 2
    assert len(tokens) > 5
    assert service.observed_leases == ["lease-2", "lease-3"]
    assert (tmp_path / "documents/generations/second/manifest.json").is_file()
    assert list((tmp_path / "documents/publication-audits").glob("rollback-*.json"))


def test_uncertain_append_is_never_retried_or_promoted(tmp_path, monkeypatch):
    publisher = make_publisher(tmp_path, monkeypatch, LeaseService())
    candidate = product("uncertain")
    original = module.write_deltalake
    calls = []

    def commit_then_fail(*args, **kwargs):
        calls.append(1)
        original(*args, **kwargs)
        raise OSError("response lost")

    monkeypatch.setattr(module, "write_deltalake", commit_then_fail)
    with pytest.raises(ProductPublicationSafetyError):
        publisher.stage(candidate)
    with pytest.raises(ProductPublicationSafetyError, match="cannot be reused"):
        publisher.publish(
            candidate,
            pointer_conditions=current(publisher),
            owner_id="a",
            fence=1,
        )
    assert len(calls) == 1
    assert publisher.read_pointer().pointer is None
    assert DeltaTable(str(tmp_path / "tables/things_product_v1")).count() == 2


def test_remote_reverification_detects_generation_tampering(tmp_path, monkeypatch):
    publisher = make_publisher(tmp_path, monkeypatch, LeaseService())
    candidate = product("first")
    publisher.publish(
        candidate, pointer_conditions=current(publisher), owner_id="a", fence=1
    )
    write_deltalake(
        str(tmp_path / "tables/things_product_v1"),
        pa.Table.from_pylist(candidate.tables[0].rows(), schema=candidate.tables[0].schema),
        mode="append",
    )
    with pytest.raises(ProductPublicationSafetyError, match="integrity mismatch"):
        publisher.stage(candidate)


def test_only_one_initial_pointer_cas_wins(tmp_path, monkeypatch):
    service = LeaseService()
    first = make_publisher(tmp_path, monkeypatch, service)
    second = make_publisher(tmp_path, monkeypatch, service)
    first.stage(product("first"))
    second.stage(product("second"))
    barrier = Barrier(2)

    def run(publisher, generation):
        try:
            publisher.publish(
                product(generation),
                pointer_conditions=GenerationPointerConditions.initial(),
                owner_id=generation,
                fence=1,
                pre_cas_hook=barrier.wait,
            )
            return True
        except ProductPublicationSafetyError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(lambda p: run(*p), [(first, "first"), (second, "second")])
        )
    assert sorted(outcomes) == [False, True]
    assert first.read_pointer().pointer.active_generation in {"first", "second"}


def test_lease_expiring_at_service_transition_cannot_promote(tmp_path, monkeypatch):
    service = LeaseService()
    publisher = make_publisher(tmp_path, monkeypatch, service)
    publisher.publish(
        product("first"), pointer_conditions=current(publisher), owner_id="a", fence=1
    )
    service.expire_on_replace = True
    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            product("second"),
            pointer_conditions=current(publisher),
            owner_id="b",
            fence=2,
        )
    assert publisher.read_pointer().pointer.active_generation == "first"
    assert service.observed_leases == ["lease-2"]


def test_existing_pointer_lease_excludes_concurrent_promotion(tmp_path, monkeypatch):
    service = LeaseService()
    first = make_publisher(tmp_path, monkeypatch, service)
    second = make_publisher(tmp_path, monkeypatch, service)
    first.publish(
        product("first"), pointer_conditions=current(first), owner_id="a", fence=1
    )
    predecessor = current(first)
    entered, release = Event(), Event()

    def wait_for_competitor():
        entered.set()
        assert release.wait(timeout=10)

    def run_first():
        return first.publish(
            product("second"),
            pointer_conditions=predecessor,
            owner_id="b",
            fence=2,
            pre_cas_hook=wait_for_competitor,
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_first)
        try:
            assert entered.wait(timeout=10)
            with pytest.raises(ProductPublicationSafetyError):
                second.publish(
                    product("third"),
                    pointer_conditions=predecessor,
                    owner_id="c",
                    fence=3,
                )
        finally:
            release.set()
        future.result()
    assert first.read_pointer().pointer.active_generation == "second"
    with pytest.raises(ProductPublicationSafetyError):
        second.publish(
            product("fourth"),
            pointer_conditions=predecessor,
            owner_id="d",
            fence=4,
        )
    assert first.read_pointer().pointer.active_generation == "second"


def test_remote_postcheck_failure_retains_audited_rollback(tmp_path, monkeypatch):
    service = LeaseService()
    publisher = make_publisher(tmp_path, monkeypatch, service)
    publisher.publish(
        product("first"), pointer_conditions=current(publisher), owner_id="a", fence=1
    )
    with pytest.raises(ProductPublicationSafetyError, match="rollback succeeded"):
        publisher.publish(
            product("second"),
            pointer_conditions=current(publisher),
            owner_id="b",
            fence=2,
            post_check=lambda _: False,
            rollback_fence_allocator=lambda: 3,
        )
    assert publisher.read_pointer().pointer.active_generation == "first"
    assert service.observed_leases == ["lease-2", "lease-2"]
    assert DeltaTable(str(tmp_path / "tables/things_product_v1")).count() == 4


def test_concurrent_same_generation_only_one_stage_attempt(tmp_path, monkeypatch):
    service = LeaseService()
    first = make_publisher(tmp_path, monkeypatch, service)
    second = make_publisher(tmp_path, monkeypatch, service)
    barrier = Barrier(2)
    original = first._documents.read_snapshot

    def synchronized(name, *args, **kwargs):
        snapshot = original(name, *args, **kwargs)
        if name.endswith("stage-intent.json") and not snapshot.exists:
            barrier.wait(timeout=10)
        return snapshot

    monkeypatch.setattr(first._documents, "read_snapshot", synchronized)
    monkeypatch.setattr(second._documents, "read_snapshot", synchronized)

    def run(publisher):
        try:
            publisher.stage(product("same"))
            return True
        except ProductPublicationSafetyError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run, (first, second)))
    assert sorted(outcomes) == [False, True]
    assert DeltaTable(str(tmp_path / "tables/things_product_v1")).count() == 2
