import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from backend.chunking import MAX_CHUNK_SOURCES, ConversationAwareChunker
from backend.message_repetition import MAX_REPETITIONS, collapse_stream
from backend.raw_repository import PostgresRawMessageRepository
from backend.testing_database import isolated_database_dsn
from backend.vector_models import NormalizedMessage


def message(index):
    return NormalizedMessage(
        external_id=str(index), author="Eva", content="Pátek",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=index),
        channel="Javor", channel_id="20", guild_id="10",
    )


def test_repeated_stream_has_bounded_lookahead_and_preserves_every_source_and_timestamp():
    seen = []

    def messages():
        for index in range(10_000):
            seen.append(index)
            yield message(index)

    chunks = ConversationAwareChunker().chunk_stream(collapse_stream(messages()))
    first = next(chunks)
    assert len(seen) <= MAX_CHUNK_SOURCES + MAX_REPETITIONS + 1
    complete = [first, *chunks]
    assert max(len(chunk.source_message_ids) for chunk in complete) <= MAX_CHUNK_SOURCES
    assert [int(key) for chunk in complete for key in chunk.source_message_ids] == seen
    assert complete[0].started_at == message(0).timestamp
    assert complete[-1].ended_at == message(9_999).timestamp


def test_chunker_renders_each_message_once_and_keeps_exact_boundary(monkeypatch):
    chunker = ConversationAwareChunker()
    render = chunker._render_message
    calls = []

    def count_render(item):
        calls.append(item.external_id)
        return render(item)

    monkeypatch.setattr(chunker, "_render_message", count_render)
    pair = render(message(0)) + "\n" + render(message(1))
    chunker.max_characters = len(pair)
    chunks = chunker.chunk([message(0), message(1), message(2)])
    assert calls == ["0", "1", "2"]
    assert [chunk.content for chunk in chunks] == [pair, render(message(2))]


@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_DSN"), reason="PostgreSQL is optional")
def test_identity_backfill_migrates_legacy_rows_once_and_skips_valid_rows():
    with isolated_database_dsn() as dsn:
        PostgresRawMessageRepository(dsn).ensure_schema()
        with psycopg.connect(dsn) as connection:
            seed_legacy_rows(connection)
            initial = read_versions(connection)
        PostgresRawMessageRepository(dsn).ensure_schema()
        with psycopg.connect(dsn) as connection:
            migrated = read_versions(connection)
            assert migrated[0][1:] == ("20", "Javor", "10")
            assert migrated[1] == initial[1]
            assert migrated[2][1:] == ("20", "Javor", "10")
        PostgresRawMessageRepository(dsn).ensure_schema()
        with psycopg.connect(dsn) as connection:
            assert read_versions(connection) == migrated


def seed_legacy_rows(connection):
    connection.execute("DELETE FROM archive_schema_migrations")
    connection.execute("INSERT INTO message_contents(content_hash,content) VALUES ('hash','text')")
    connection.execute("""INSERT INTO source_messages
        (external_id,message_order,author,channel,channel_id,guild_id,content_hash,conversation_id)
        VALUES ('1',1,'Ada','Javor','20','10','hash',NULL),
               ('2',2,'Eva',NULL,'21',NULL,'hash','custom')""")
    connection.execute("""INSERT INTO ingestion_sessions
        (id,channel,channel_id,guild_id,status) VALUES ('s','Javor','20','10','completed')""")


def read_versions(connection):
    rows = connection.execute("""SELECT xmin::text,conversation_id,conversation_label,container_id
        FROM source_messages ORDER BY external_id""").fetchall()
    return rows + connection.execute("""SELECT xmin::text,conversation_id,conversation_label,container_id
        FROM ingestion_sessions""").fetchall()
