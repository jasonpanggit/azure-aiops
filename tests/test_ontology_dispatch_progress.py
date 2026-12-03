from __future__ import annotations

import asyncio
import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from ontology_discovery import coordinator as module
from ontology_discovery.contracts import EvidenceBatch, RunProcessingFailure
from ontology_discovery.curator import OntologyCurator
from ontology_discovery.store import (
    EvidenceBatchConflict,
    OntologyRunStore,
    RunClaimConflict,
    RunLeaseLost,
)

NOW = datetime(2026, 11, 4, tzinfo=UTC)
SCOPE = "tenant:subscription:connection"


def _batch(index):
    return EvidenceBatch(
        batch_id=f"OEB-{index}", scope=SCOPE, source_generation_id="generation",
        observed_at=NOW, freshness="current", coverage="complete",
        changed_entities=(), candidate_pairs=(), evidence_records=(),
    )


def _insufficient_response(payload):
    batch_id = json.loads(payload["input"][0]["content"])["evidence"]["batch_id"]
    return {"output_text": json.dumps({
        "batch_id": batch_id, "status": "insufficient_evidence",
        "proposals": [], "missing_evidence": ["No corroboration"],
    })}


class Evidence:
    async def collect(self, _run):
        return {
            "changed_entities": [], "candidate_pairs": [], "evidence_records": [],
            "source_generation_id": "generation", "observed_at": NOW,
            "freshness": "current", "coverage": "complete",
        }


def _run(store):
    queued, _ = store.get_or_create_run(
        connection_id="connection", source_generation_id="generation",
        trigger="manual", requested_by="test", now=NOW,
    )
    return store.claim(
        queued["run_id"], expected_revision=queued["revision"],
        owner="worker", lease_seconds=60, now=NOW,
    )


def test_parallel_dispatch_is_bounded_and_receipts_are_task_local(tmp_path, monkeypatch):
    batches = [_batch(i) for i in range(25)]
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: batches)
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    active = 0
    maximum = 0
    first_wave = None

    async def transport(payload, **_):
        nonlocal active, maximum
        batch_id = json.loads(payload["input"][0]["content"])["evidence"]["batch_id"]
        active += 1
        maximum = max(maximum, active)
        try:
            if active == 16:
                first_wave.set()
            await asyncio.wait_for(first_wave.wait(), timeout=5)
            return {
                "model": batch_id,
                "output_text": json.dumps({
                    "batch_id": batch_id, "status": "insufficient_evidence",
                    "proposals": [], "missing_evidence": ["No corroboration"],
                }),
            }
        finally:
            active -= 1

    async def execute():
        nonlocal first_wave
        first_wave = asyncio.Event()
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        processor = module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
        )
        try:
            result = await processor.advance(run)
            assert result.payload["batch_ids"] == [b.batch_id for b in batches]
        finally:
            await curator.aclose()
        assert curator.last_attempt is not None

    asyncio.run(execute())
    assert maximum == 16
    assert active == 0
    records = store.list_evidence_batches(run_id=run["run_id"])
    assert len(records) == 25
    assert all(row["status"] == "dispatched" for row in records)
    assert all(row["result"]["provider_receipt"]["model"] == row["batch_id"] for row in records)

def test_full_wave_uses_two_writes_and_replay_skips_provider(tmp_path, monkeypatch):
    batches = [_batch(i) for i in range(32)]
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: batches)
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    writes = []
    reads = []
    calls = []
    original = store._persist_advanced
    original_read = store._read_state

    def read():
        reads.append(True)
        return original_read()

    def persist(state, moment):
        writes.append(len(state["evidence_batches"]))
        return original(state, moment)

    monkeypatch.setattr(store, "_persist_advanced", persist)
    monkeypatch.setattr(store, "_read_state", read)

    async def transport(payload, **_):
        batch_id = json.loads(payload["input"][0]["content"])["evidence"]["batch_id"]
        rows = store.list_evidence_batches(run_id=run["run_id"])
        assert any(row["batch_id"] == batch_id for row in rows)
        calls.append(batch_id)
        return {"output_text": json.dumps({
            "batch_id": batch_id, "status": "insufficient_evidence",
            "proposals": [], "missing_evidence": ["No corroboration"],
        })}

    async def execute():
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        processor = module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
        )
        try:
            await processor.advance(run)
            assert len(writes) == 4  # Two writes per wave; the fresh lease is not renewed.
            assert len(reads) == 40  # Eight coordinator reads plus 32 provider probes.
            await processor.advance(run)
            assert len(reads) == 44  # Replay requires no acknowledgement reads.
        finally:
            await curator.aclose()

    asyncio.run(execute())
    assert len(calls) == 32
    assert len(writes) == 4  # Replay does not renew or rewrite unchanged batches.
    assert all(row["status"] == "dispatched" for row in store.list_evidence_batches())


@pytest.mark.parametrize(
    ("invalid", "reason"),
    [
        ("cancelled", "run_cancelled"),
        ("expired", "run_lease_lost"),
        ("replaced", "run_lease_lost"),
        ("deadline", "run_deadline_exceeded"),
    ],
)
def test_wave_rejects_late_responses_before_acknowledgement(
    tmp_path, monkeypatch, invalid, reason,
):
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: [_batch(i) for i in range(2)])
    store = OntologyRunStore(
        tmp_path / "state.json", default_deadline_seconds=30 if invalid == "deadline" else 1800,
    )
    run = _run(store)
    clock = NOW
    invalidated = False

    async def transport(payload, **_):
        nonlocal clock, invalidated
        if not invalidated:
            invalidated = True
            if invalid == "cancelled":
                store.request_cancel(
                    run["run_id"], expected_revision=run["revision"], actor="test", now=clock,
                )
            elif invalid == "deadline":
                clock = NOW + timedelta(seconds=31)
            else:
                clock = NOW + timedelta(seconds=61)
                if invalid == "replaced":
                    due = store.list_due(now=clock)[0]
                    store.claim(
                        run["run_id"], expected_revision=due["revision"], owner="replacement",
                        lease_seconds=60, now=clock,
                    )
        return _insufficient_response(payload)

    async def execute():
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        try:
            await module.BoundedEvidenceProcessor(
                store=store, evidence_provider=Evidence(), curator=curator, now=lambda: clock,
            ).advance(run)
        finally:
            await curator.aclose()

    with pytest.raises(RunProcessingFailure) as exc:
        asyncio.run(execute())
    assert exc.value.failure_class == reason
    rows = store.list_evidence_batches(run_id=run["run_id"])
    assert len(rows) == 2
    assert all(row["status"] == "persisted" and not row["result"] for row in rows)


def test_wave_commit_rechecks_fence_after_post_wave_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: [_batch(i) for i in range(2)])
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    acknowledge = store.mark_evidence_batches_dispatched

    def cancel_before_commit(*args, **kwargs):
        current = store.get(run["run_id"])
        store.request_cancel(
            run["run_id"], expected_revision=current["revision"], actor="test", now=NOW,
        )
        return acknowledge(*args, **kwargs)

    monkeypatch.setattr(store, "mark_evidence_batches_dispatched", cancel_before_commit)

    async def transport(payload, **_):
        return _insufficient_response(payload)

    async def execute():
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        try:
            await module.BoundedEvidenceProcessor(
                store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
            ).advance(run)
        finally:
            await curator.aclose()

    with pytest.raises(RunProcessingFailure) as exc:
        asyncio.run(execute())
    assert exc.value.failure_class == "run_cancelled"
    rows = store.list_evidence_batches(run_id=run["run_id"])
    assert len(rows) == 2
    assert all(row["status"] == "persisted" and not row["result"] for row in rows)


def test_wave_reports_pending_batch_when_an_earlier_batch_was_dispatched(tmp_path, monkeypatch):
    batches = [_batch(i) for i in range(2)]
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: batches)
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    rows = store.save_evidence_batches(
        run_id=run["run_id"], batches=[batch.to_dict() for batch in batches],
        owner=run["lease_owner"], fencing_token=run["fencing_token"], now=NOW,
    )
    store.mark_evidence_batch_dispatched(
        rows[0]["batch_id"], expected_revision=rows[0]["revision"], result={"status": "ok"},
        owner=run["lease_owner"], fencing_token=run["fencing_token"], now=NOW,
    )

    async def transport(payload, **_):
        current = store.get(run["run_id"])
        store.request_cancel(
            run["run_id"], expected_revision=current["revision"], actor="test", now=NOW,
        )
        return _insufficient_response(payload)

    async def execute():
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        try:
            await module.BoundedEvidenceProcessor(
                store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
            ).advance(run)
        finally:
            await curator.aclose()

    with pytest.raises(RunProcessingFailure) as exc:
        asyncio.run(execute())
    assert exc.value.failure_class == "run_cancelled"
    assert exc.value.payload["unresolved_batch_ids"] == ["OEB-1"]
    rows = store.list_evidence_batches(run_id=run["run_id"])
    assert [row["status"] for row in rows] == ["dispatched", "persisted"]


@pytest.mark.parametrize("operation", ["save", "dispatch"])
@pytest.mark.parametrize("denial", ["cancelled", "expired", "replaced"])
def test_atomic_wave_guards_preserve_all_consequential_rows(tmp_path, operation, denial):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    rows = store.save_evidence_batches(
        run_id=run["run_id"], batches=[_batch(i).to_dict() for i in range(3)], now=NOW,
    )
    moment = NOW
    cancelled = threading.Event()
    if denial == "cancelled":
        cancelled.set()
    else:
        moment += timedelta(seconds=61)
        if denial == "replaced":
            due = store.list_due(now=moment)[0]
            store.claim(
                run["run_id"], expected_revision=due["revision"], owner="replacement",
                lease_seconds=60, now=moment,
            )
    before = store.list_evidence_batches()
    kwargs = {
        "owner": run["lease_owner"], "fencing_token": run["fencing_token"],
        "now": lambda: moment, "cancellation": cancelled,
    }
    with pytest.raises((RunClaimConflict, RunLeaseLost)):
        if operation == "save":
            store.save_evidence_batches(
                run_id=run["run_id"],
                batches=[_batch(i).to_dict() for i in range(3, 6)], **kwargs,
            )
        else:
            store.mark_evidence_batches_dispatched(updates=[
                {"batch_id": row["batch_id"], "expected_revision": row["revision"], "result": {}}
                for row in rows
            ], **kwargs)
    assert store.list_evidence_batches() == before


def test_one_conflicting_wave_revision_cannot_acknowledge_other_batches(tmp_path):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    rows = store.save_evidence_batches(
        run_id=run["run_id"], batches=[_batch(i).to_dict() for i in range(3)], now=NOW,
    )
    updates = [
        {"batch_id": row["batch_id"], "expected_revision": 0, "result": {"status": "ok"}}
        for row in rows
    ]
    updates[-1]["expected_revision"] = 1
    before = store.path.read_bytes()
    with pytest.raises(EvidenceBatchConflict):
        store.mark_evidence_batches_dispatched(
            updates=updates, owner="worker", fencing_token=run["fencing_token"], now=NOW,
        )
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("size", [0, 17])
@pytest.mark.parametrize("operation", ["save", "dispatch"])
def test_wave_sizes_fail_before_mutation(tmp_path, size, operation):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    before = store.path.read_bytes()
    with pytest.raises(ValueError):
        if operation == "save":
            store.save_evidence_batches(
                run_id=run["run_id"], batches=[_batch(i).to_dict() for i in range(size)],
                now=NOW,
            )
        else:
            store.mark_evidence_batches_dispatched(updates=[
                {"batch_id": f"batch-{i}", "expected_revision": 0, "result": {}}
                for i in range(size)
            ], now=NOW)
    assert store.path.read_bytes() == before


def test_wave_save_checks_later_content_conflict_before_any_append(tmp_path):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    batch = _batch(0).to_dict()
    store.save_evidence_batches(run_id=run["run_id"], batches=[batch], now=NOW)
    changed = {**batch, "observed_at": (NOW + timedelta(seconds=1)).isoformat()}
    before = store.path.read_bytes()
    with pytest.raises(EvidenceBatchConflict):
        store.save_evidence_batches(
            run_id=run["run_id"], batches=[_batch(1).to_dict(), changed], now=NOW,
        )
    assert store.path.read_bytes() == before


def test_second_wave_failure_preserves_previous_wave_and_replays(tmp_path, monkeypatch, caplog):
    batches = [_batch(i) for i in range(32)]
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: batches)
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    failed = True
    active = set()
    calls = []

    async def transport(payload, **_):
        batch_id = json.loads(payload["input"][0]["content"])["evidence"]["batch_id"]
        calls.append(batch_id)
        active.add(batch_id)
        try:
            if failed and batch_id == "OEB-16":
                raise RuntimeError("controlled provider failure")
            await asyncio.sleep(0)
            return {"model": batch_id, "output_text": json.dumps({
                "batch_id": batch_id, "status": "insufficient_evidence",
                "proposals": [], "missing_evidence": ["No corroboration"],
            })}
        finally:
            active.remove(batch_id)

    async def execute():
        nonlocal failed
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        processor = module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
        )
        try:
            with pytest.raises(RunProcessingFailure):
                await processor.advance(run)
            assert active == set()
            rows = store.list_evidence_batches()
            acknowledged = {batch.batch_id for batch in batches[:16]}
            assert all(row["status"] == (
                "dispatched" if row["batch_id"] in acknowledged else "persisted"
            ) for row in rows)
            acknowledged_calls = {batch.batch_id: calls.count(batch.batch_id) for batch in batches[:16]}
            failed = False
            await processor.advance(run)
            assert all(calls.count(batch_id) == count for batch_id, count in acknowledged_calls.items())
            assert all(row["status"] == "dispatched" for row in store.list_evidence_batches())
        finally:
            await curator.aclose()

    with caplog.at_level("INFO", logger="aiops.ontology_discovery.coordinator"):
        asyncio.run(execute())
    progress = [message for message in caplog.messages if "ontology_dispatch_progress" in message]
    assert [message.split("persisted_completed_batches=")[1].split()[0] for message in progress] == ["16", "16", "32"]
    assert all("total_batches=32" in message and f"run_id={run['run_id']}" in message for message in progress)
    assert "event=interrupted stage=wave_provider" in caplog.text
    assert "controlled provider failure" not in caplog.text


def test_failed_parallel_dispatch_cancels_and_joins_remaining_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: [_batch(i) for i in range(25)])
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    active = 0

    async def transport(payload, **_):
        nonlocal active
        batch_id = json.loads(payload["input"][0]["content"])["evidence"]["batch_id"]
        active += 1
        try:
            if batch_id == "OEB-0":
                await asyncio.sleep(0.01)
                raise ValueError("invalid provider")
            await asyncio.Event().wait()
        finally:
            active -= 1

    async def execute():
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        processor = module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
        )
        try:
            with pytest.raises(RunProcessingFailure):
                await asyncio.wait_for(processor.advance(run), timeout=5)
            assert active == 0
        finally:
            await curator.aclose()

    asyncio.run(execute())
    assert not any(row["status"] == "dispatched" for row in store.list_evidence_batches(run_id=run["run_id"]))


def test_borrowed_curator_subclasses_remain_sequential(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: [_batch(i) for i in range(5)])
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    active = 0
    maximum = 0

    class Borrowed(OntologyCurator):
        async def propose(self, _context, batch):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            try:
                await asyncio.sleep(0)
                return {
                    "batch_id": batch["batch_id"], "status": "insufficient_evidence",
                    "proposals": [], "missing_evidence": ["No corroboration"],
                }
            finally:
                active -= 1

    async def execute():
        curator = Borrowed(
            project_endpoint="https://invalid.invalid/project", agent_name="borrowed",
            transport=lambda *_args, **_kwargs: {},
        )
        try:
            await module.BoundedEvidenceProcessor(
                store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
            ).advance(run)
        finally:
            await curator.aclose()

    asyncio.run(execute())
    assert maximum == 1
    assert all(row["status"] == "dispatched" for row in store.list_evidence_batches(run_id=run["run_id"]))


def test_renewal_failure_stops_all_live_parallel_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: [_batch(i) for i in range(25)])
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    active = 0

    async def execute():
        ready = asyncio.Event()

        async def transport(_payload, **_):
            nonlocal active
            active += 1
            try:
                if active == 16:
                    ready.set()
                await asyncio.Event().wait()
            finally:
                active -= 1

        async def lost(_run, _batch, _cancellation=None):
            await ready.wait()
            raise RunProcessingFailure(
                failure_class="run_lease_lost", checkpoint="evidence_dispatch_stopped",
                payload={}, message="run_lease_lost",
            )

        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        processor = module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=curator, now=lambda: NOW,
        )
        monkeypatch.setattr(processor, "_keep_lease", lost)
        try:
            with pytest.raises(RunProcessingFailure) as exc:
                await asyncio.wait_for(processor.advance(run), timeout=5)
            assert exc.value.failure_class == "run_lease_lost"
            assert active == 0
        finally:
            await curator.aclose()

    asyncio.run(execute())
    assert not any(row["status"] == "dispatched" for row in store.list_evidence_batches(run_id=run["run_id"]))


def test_dispatch_renews_before_first_heartbeat_when_source_used_claim_time(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: [_batch(i) for i in range(3)])
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    clock = NOW + timedelta(seconds=41)
    original_sleep = asyncio.sleep

    async def execute():
        first_tick = asyncio.Event()

        async def tick(delay):
            nonlocal clock
            assert delay == 20
            if first_tick.is_set():
                await asyncio.Event().wait()
            clock += timedelta(seconds=20)
            first_tick.set()
            await original_sleep(0)

        async def transport(payload, **_):
            await first_tick.wait()
            batch_id = json.loads(payload["input"][0]["content"])["evidence"]["batch_id"]
            return {"output_text": json.dumps({
                "batch_id": batch_id, "status": "insufficient_evidence",
                "proposals": [], "missing_evidence": ["No corroboration"],
            })}

        monkeypatch.setattr(module.asyncio, "sleep", tick)
        curator = OntologyCurator(
            project_endpoint="https://invalid.invalid/project", agent_name="curator",
            agent_version="2", transport=transport,
        )
        try:
            await asyncio.wait_for(module.BoundedEvidenceProcessor(
                store=store, evidence_provider=Evidence(), curator=curator, now=lambda: clock,
            ).advance(run), timeout=5)
        finally:
            await curator.aclose()

    asyncio.run(execute())
    current = store.get(run["run_id"])
    assert current["fencing_token"] == run["fencing_token"]
    assert current["deadline_at"] == run["deadline_at"]
    assert datetime.fromisoformat(current["lease_expires_at"]) >= NOW + timedelta(seconds=101)
    assert all(row["status"] == "dispatched" for row in store.list_evidence_batches(run_id=run["run_id"]))


def test_unknown_provider_failure_logs_only_closed_reason(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(module, "split_evidence_batches", lambda **_: [_batch(0)])
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)

    class Borrowed:
        async def propose(self, *_):
            raise RuntimeError("private-output-and-token")

    with pytest.raises(RunProcessingFailure) as exc:
        asyncio.run(module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=Borrowed(), now=lambda: NOW,
        ).advance(run))
    assert exc.value.failure_class == "curator_provider_failed"
    assert "reason=curator_provider_failed" in caplog.text
    assert "private-output-and-token" not in caplog.text


@pytest.mark.parametrize(
    ("elapsed", "renewed"),
    [(0, False), (19, False), (20, True), (59, True)],
)
def test_dispatch_lease_renews_only_when_near_expiry(tmp_path, elapsed, renewed):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    moment = NOW + timedelta(seconds=elapsed)
    processor = module.BoundedEvidenceProcessor(
        store=store, evidence_provider=Evidence(), curator=object(), now=lambda: moment,
    )

    asyncio.run(processor._renew_lease(run, _batch(0), threading.Event()))
    current = store.get(run["run_id"])
    assert current["revision"] == run["revision"] + int(renewed)
    assert current["fencing_token"] == run["fencing_token"]
    assert current["deadline_at"] == run["deadline_at"]
    expected_expiry = moment + timedelta(seconds=60) if renewed else NOW + timedelta(seconds=60)
    assert datetime.fromisoformat(current["lease_expires_at"]) == expected_expiry


def test_heartbeat_renews_same_fence_without_extending_run_deadline(tmp_path, monkeypatch):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    moment = NOW
    sleep = asyncio.sleep

    async def execute():
        nonlocal moment
        ready = asyncio.Event()
        calls = 0

        async def tick(delay):
            nonlocal moment, calls
            assert delay == 20
            if calls == 3:
                ready.set()
                await asyncio.Event().wait()
            calls += 1
            moment += timedelta(seconds=20)
            await sleep(0)

        monkeypatch.setattr(module.asyncio, "sleep", tick)
        processor = module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=object(), now=lambda: moment,
        )
        task = asyncio.create_task(processor._keep_lease(run, _batch(0)))
        try:
            await asyncio.wait_for(ready.wait(), timeout=5)
            current = store.get(run["run_id"])
            assert current["fencing_token"] == run["fencing_token"]
            assert current["lease_owner"] == run["lease_owner"]
            assert current["deadline_at"] == run["deadline_at"]
            assert datetime.fromisoformat(current["lease_expires_at"]) == NOW + timedelta(seconds=120)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(execute())


@pytest.mark.parametrize(
    ("elapsed", "reason"),
    [(60, "run_lease_lost"), (61, "run_lease_lost"), (1801, "run_deadline_exceeded")],
)
def test_heartbeat_cannot_resurrect_expired_work(tmp_path, monkeypatch, elapsed, reason):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    before = store.get(run["run_id"])

    async def tick(_delay):
        return None

    monkeypatch.setattr(module.asyncio, "sleep", tick)
    processor = module.BoundedEvidenceProcessor(
        store=store, evidence_provider=Evidence(), curator=object(),
        now=lambda: NOW + timedelta(seconds=elapsed),
    )
    with pytest.raises(RunProcessingFailure) as exc:
        asyncio.run(processor._keep_lease(run, _batch(0)))
    assert exc.value.failure_class == reason
    assert store.get(run["run_id"]) == before


@pytest.mark.parametrize("operation", ["save", "dispatch"])
def test_evidence_writes_reject_replaced_fence_inside_store_lock(tmp_path, operation):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    batch = _batch(0)
    persisted = store.save_evidence_batch(run_id=run["run_id"], batch=batch.to_dict(), now=NOW)
    moment = NOW + timedelta(seconds=61)
    due = store.list_due(now=moment)
    fresh = store.claim(
        run["run_id"], expected_revision=due[0]["revision"], owner="new-worker",
        lease_seconds=60, now=moment,
    )
    assert fresh["fencing_token"] > run["fencing_token"]
    kwargs = {
        "owner": run["lease_owner"], "fencing_token": run["fencing_token"],
        "now": lambda: moment,
    }
    with pytest.raises(RunLeaseLost):
        if operation == "save":
            store.save_evidence_batch(run_id=run["run_id"], batch=batch.to_dict(), **kwargs)
        else:
            store.mark_evidence_batch_dispatched(
                batch.batch_id, expected_revision=persisted["revision"], result={}, **kwargs,
            )
    assert store.list_evidence_batches(run_id=run["run_id"])[0]["status"] == "persisted"


def test_cancelled_thread_write_is_joined_and_cannot_persist(tmp_path, monkeypatch):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    entered = threading.Event()
    release = threading.Event()
    original_lock = store._claim_lock

    @contextmanager
    def blocked_lock():
        entered.set()
        assert release.wait(5)
        with original_lock():
            yield

    monkeypatch.setattr(store, "_claim_lock", blocked_lock)

    async def execute():
        processor = module.BoundedEvidenceProcessor(
            store=store, evidence_provider=Evidence(), curator=object(), now=lambda: NOW,
        )
        cancellation = threading.Event()
        task = asyncio.create_task(processor._fenced_write(
            store.save_evidence_batch, run_id=run["run_id"], batch=_batch(0).to_dict(),
            owner=run["lease_owner"], fencing_token=run["fencing_token"],
            now=lambda: NOW, cancellation=cancellation,
        ))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            assert cancellation.is_set()
            assert not task.done()
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert store.list_evidence_batches(run_id=run["run_id"]) == []

    asyncio.run(execute())


@pytest.mark.parametrize("operation", ["save", "dispatch", "renew"])
def test_cancel_signal_prevents_store_transition(tmp_path, operation):
    store = OntologyRunStore(tmp_path / "state.json")
    run = _run(store)
    batch = _batch(0)
    persisted = store.save_evidence_batch(run_id=run["run_id"], batch=batch.to_dict(), now=NOW)
    cancellation = threading.Event()
    cancellation.set()
    kwargs = {
        "owner": run["lease_owner"], "fencing_token": run["fencing_token"],
        "now": lambda: NOW, "cancellation": cancellation,
    }
    with pytest.raises(RunClaimConflict, match="worker_cancelled"):
        if operation == "save":
            store.save_evidence_batch(run_id=run["run_id"], batch=batch.to_dict(), **kwargs)
        elif operation == "dispatch":
            store.mark_evidence_batch_dispatched(
                batch.batch_id, expected_revision=persisted["revision"], result={}, **kwargs,
            )
        else:
            store.renew_lease(run["run_id"], expected_revision=run["revision"], lease_seconds=60, **kwargs)
    assert store.get(run["run_id"]) == run
    assert store.list_evidence_batches(run_id=run["run_id"])[0]["status"] == "persisted"
