import os
import uuid
from types import SimpleNamespace

import psycopg
import pytest

from backend.embedding_indexes import PostgresEmbeddingIndexRepository
from backend.models import EmbeddingIndexCreate
from backend.raw_repository import PostgresRawMessageRepository


TEST_DSN = os.getenv("POSTGRES_TEST_DSN")
pytestmark = pytest.mark.skipif(not TEST_DSN, reason="POSTGRES_TEST_DSN is not configured")


def index_repository():
    raw_repository = PostgresRawMessageRepository(TEST_DSN)
    raw_repository.ensure_schema()
    provider = SimpleNamespace(embed_texts=lambda _texts: [[0.1, 0.2]])
    registry = SimpleNamespace(create_embedding_provider=lambda *_arguments: provider)
    return PostgresEmbeddingIndexRepository(TEST_DSN, registry, "test-model", 2)


def test_index_creation_persists_real_probe_and_job_transaction():
    repository = index_repository()
    created = repository.create(EmbeddingIndexCreate(
        name=f"probe-{uuid.uuid4().hex}", provider_id="test", model="test-model",
    ))
    try:
        persisted = repository.get(created.embedding_index_id)
        assert persisted.dimensions == 2
        with psycopg.connect(TEST_DSN) as connection:
            job_count = connection.execute(
                "SELECT COUNT(*) FROM indexing_jobs WHERE embedding_index_id=%s",
                (created.embedding_index_id,),
            ).fetchone()[0]
        assert persisted.status == ("building" if job_count else "ready")
        assert job_count <= 1
    finally:
        with psycopg.connect(TEST_DSN) as connection:
            connection.execute(
                "DELETE FROM ingestion_sessions WHERE id IN "
                "(SELECT session_id FROM indexing_jobs WHERE embedding_index_id=%s)",
                (created.embedding_index_id,),
            )
            connection.execute("DELETE FROM embedding_indexes WHERE id=%s",
                               (created.embedding_index_id,))


def test_queue_failure_rolls_back_real_index_insert(monkeypatch):
    repository = index_repository()
    index_name = f"rollback-{uuid.uuid4().hex}"

    def fail_queue(*_arguments):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(repository, "_queue_all_messages", fail_queue)
    with pytest.raises(RuntimeError, match="queue unavailable"):
        repository.create(EmbeddingIndexCreate(
            name=index_name, provider_id="test", model="test-model",
        ))
    with psycopg.connect(TEST_DSN) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM embedding_indexes WHERE name=%s", (index_name,),
        ).fetchone()[0]
    assert count == 0
