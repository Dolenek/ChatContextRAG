import os
from types import SimpleNamespace

import psycopg
import pytest

from backend.chunking import ConversationAwareChunker
from backend.embedding_indexes import DEFAULT_INDEX_ID, PostgresEmbeddingIndexRepository
from backend.hybrid_repository import PostgresHybridRepository
from backend.indexing_worker import PersistentIndexingWorker
from backend.models import IngestionSessionRequest
from backend.raw_repository import PostgresRawMessageRepository
from backend.testing_database import isolated_database_dsn
from backend.vector_models import NormalizedMessage

pytestmark = pytest.mark.skipif(
    not os.getenv("POSTGRES_TEST_DSN"), reason="POSTGRES_TEST_DSN is not configured",
)


@pytest.fixture()
def archive():
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn, "test-model", 2)
        raw.ensure_schema()
        hybrid = PostgresHybridRepository(dsn, 2)
        hybrid.ensure_schema()
        indexes = PostgresEmbeddingIndexRepository(dsn, None, "test-model", 2)
        indexes.ensure_schema()
        provider = SimpleNamespace(
            model_name="test-model", dimensions=2,
            embed_texts=lambda texts: [[1.0, 0.0] for _ in texts],
        )
        worker = PersistentIndexingWorker(
            raw, hybrid, ConversationAwareChunker(), provider,
            worker_id="worker-a", index_repository=indexes,
        )
        yield SimpleNamespace(
            raw=raw, worker=worker, hybrid=hybrid, indexes=indexes, provider=provider,
            connect=lambda: psycopg.connect(dsn),
        )


def ingest(archive, *contents, start=1, queue=True):
    session = archive.raw.create_session(IngestionSessionRequest(channel_id="room"))
    archive.raw.store_messages(session.session_id, [
        NormalizedMessage(
            external_id=str(index), author="Ada", content=content, timestamp=None,
            channel="test", channel_id="room", guild_id="test",
        )
        for index, content in enumerate(contents, start)
    ])
    return archive.raw.finish_session(session.session_id, "completed", queue)


def process(archive):
    job = archive.raw.claim_next_job(archive.worker.worker_id)
    assert job
    archive.worker._process_job(job)
    return archive.raw.get_job(job.job_id)


def published(archive):
    with archive.connect() as connection:
        return connection.execute(
            "SELECT message_id,content FROM rag_chunk_messages links JOIN rag_chunks chunks "
            "ON chunks.id=links.chunk_id AND chunks.embedding_index_id=links.embedding_index_id "
            "WHERE links.embedding_index_id=%s ORDER BY message_id", (DEFAULT_INDEX_ID,),
        ).fetchall()


def test_rebuild_keeps_every_message_even_if_none_were_edited(archive):
    ingest(archive, "První návrh", "Dohoda", "Změna termínu")
    assert process(archive).status == "completed"
    before = published(archive)
    assert [row[0] for row in before] == ["1", "2", "3"]
    assert archive.indexes.queue_rebuild(DEFAULT_INDEX_ID)
    rebuilt = process(archive)
    assert rebuilt.status == "completed"
    assert published(archive) == before
    assert rebuilt.total_messages == rebuilt.processed_messages == 3


def test_reclaimed_job_rejects_late_failure_from_old_owner(archive):
    ingest(archive, "Původní zpráva")
    job = archive.raw.claim_next_job("worker-a")

    def reclaim_then_fail(_texts):
        with archive.connect() as connection:
            connection.execute(
                "UPDATE indexing_jobs SET lease_expires_at=NOW() WHERE id=%s", (job.job_id,),
            )
        replacement = archive.raw.claim_next_job("worker-b")
        assert replacement.job_id == job.job_id
        raise RuntimeError("stale worker")

    archive.provider.embed_texts = reclaim_then_fail
    archive.worker._process_job(job)
    assert archive.raw.get_job(job.job_id).status == "running"
    assert archive.raw.renew_job_lease(job.job_id, "worker-b")
    assert archive.indexes.get(DEFAULT_INDEX_ID).last_error is None


def test_retried_rebuild_includes_newer_messages_and_incomplete_staging_preserves_index(archive):
    ingest(archive, "Začátek")
    process(archive)
    rebuild_id = archive.indexes.queue_rebuild(DEFAULT_INDEX_ID)
    assert process(archive).status == "completed"
    ingest(archive, "Druhá zpráva", start=2)
    process(archive)
    archive.raw.retry_job(rebuild_id)
    assert process(archive).total_messages == 2
    before = published(archive)
    assert [row[0] for row in before] == ["1", "2"]

    archive.raw.retry_job(rebuild_id)
    job = archive.raw.claim_next_job("worker-a")
    archive.raw.prepare_job_total(job.job_id, job.session_id, "worker-a")
    with pytest.raises(RuntimeError, match="staging is incomplete"):
        archive.hybrid.commit_staged_chunks(
            job.job_id, job.session_id, "worker-a", DEFAULT_INDEX_ID, "rebuild",
        )
    assert published(archive) == before
    assert archive.raw.get_job(job.job_id).status == "running"


def test_parallel_claims_serialize_each_index_but_allow_other_indexes(archive):
    ingest(archive, "První")
    first = archive.raw.claim_next_job("worker-a")
    ingest(archive, "Druhá", start=2)
    assert archive.raw.claim_next_job("worker-b") is None
    with archive.connect() as connection:
        connection.execute("""INSERT INTO embedding_indexes
            (id,name,provider_id,model,dimensions,status)
            VALUES('other','Other','test','local',2,'ready')""")
    archive.indexes.queue_rebuild("other")
    assert archive.raw.claim_next_job("worker-b").embedding_index_id == "other"
    assert not archive.hybrid.commit_staged_chunks(
        first.job_id, first.session_id, "worker-a", "other", "rebuild",
    )
    archive.raw.cancel_job(first.job_id)
    archive.raw.fail_job(first.job_id, "worker-a", "late")
    assert archive.indexes.get(DEFAULT_INDEX_ID).last_error is None
    assert archive.raw.claim_next_job("worker-c").embedding_index_id == DEFAULT_INDEX_ID


def test_edits_during_embedding_remain_eligible_for_the_next_snapshot(archive):
    ingest(archive, "Původní návrh", "Dohoda")
    embed = archive.provider.embed_texts

    def change_during_embedding(texts):
        ingest(archive, "Opravený návrh")
        return embed(texts)

    archive.provider.embed_texts = change_during_embedding
    assert process(archive).status == "completed"
    assert "Původní návrh" in published(archive)[0][1]
    archive.provider.embed_texts = embed
    updated = process(archive)
    assert updated.total_messages == 2
    assert "Opravený návrh" in published(archive)[0][1]
    ingest(archive, "Opravený návrh")
    assert process(archive).total_messages == 0


def test_unavailable_providers_do_not_break_text_only_imports_or_queued_jobs(archive):
    available = []
    raw = PostgresRawMessageRepository(
        archive.raw.database_dsn, "test-model", 2, available_providers=lambda: available,
    )
    text_only = SimpleNamespace(raw=raw)
    session = ingest(text_only, "Čeká na konfiguraci")
    assert session.indexing_job_ids == []
    assert raw.load_messages_by_ids(["1"])[0].content == "Čeká na konfiguraci"

    available.append("openai")
    queued = raw.queue_session_indexing(session.session_id)
    assert len(queued.indexing_job_ids) == 1
    available.clear()
    assert raw.claim_next_job("no-key") is None
    assert raw.get_job(queued.indexing_job_id).status == "queued"
    with archive.connect() as connection:
        connection.execute("""INSERT INTO embedding_indexes
            (id,name,provider_id,model,dimensions,status)
            VALUES('other','Other','local','test',2,'ready')""")
    available.append("local")
    ingest(text_only, "Lokální model", start=2)
    assert raw.claim_next_job("local").embedding_index_id == "other"
    available.append("openai")
    assert raw.claim_next_job("configured").job_id == queued.indexing_job_id


def test_manual_sync_detects_edits_and_provider_failure_keeps_published_generation(archive):
    ingest(archive, "Sobota", "Bez změny")
    process(archive)
    before = published(archive)
    ingest(archive, "Neděle", queue=False)
    sync_id = archive.indexes.queue_sync(DEFAULT_INDEX_ID)
    embed = archive.provider.embed_texts

    def fail(_texts):
        raise RuntimeError("offline provider")

    archive.provider.embed_texts = fail
    assert process(archive).status == "failed"
    assert published(archive) == before
    index = archive.indexes.get(DEFAULT_INDEX_ID)
    assert index.status == "ready" and index.last_error == "offline provider"
    archive.provider.embed_texts = embed
    archive.raw.retry_job(sync_id)
    assert process(archive).status == "completed"
    assert "Neděle" in published(archive)[0][1]
    assert archive.indexes.get(DEFAULT_INDEX_ID).last_error is None
