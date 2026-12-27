"""Measure dated milestone coverage when the first day crowds out later hits."""
import os
import uuid
from contextlib import contextmanager, nullcontext
from datetime import date

import psycopg
from pgvector.psycopg import register_vector
from psycopg import sql

from backend.archive_time import resolve_archive_time_range
from backend.chat_models import ChatScope
from backend.hybrid_repository import PostgresHybridRepository
from backend.raw_schema import raw_schema_statements


@contextmanager
def archive(dsn):
    schema = sql.Identifier("events_" + uuid.uuid4().hex)
    with psycopg.connect(dsn) as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(connection)
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        connection.execute(sql.SQL("SET LOCAL search_path={}").format(schema))
        for statement in raw_schema_statements("fixture", 3):
            connection.execute(statement)
        connection.execute(sql.SQL("SET LOCAL search_path={},public").format(schema))
        hybrid = PostgresHybridRepository(dsn, 3)
        connection.execute(hybrid._create_chunks_sql())
        connection.execute(hybrid._create_links_sql())
        insert_chronology(connection)
        hybrid.retrieval.ensure_schema = lambda: None
        hybrid.retrieval._connect = lambda: nullcontext(connection)
        yield hybrid
        connection.rollback()


def insert_chronology(connection):
    connection.execute("""INSERT INTO message_contents(content_hash,content)
        SELECT n::text, CASE WHEN n<=40 THEN 'schůze schůze schůze návrh '
          ELSE 'schůze změna ' END || n FROM generate_series(1,47) n""")
    connection.execute("""INSERT INTO source_messages
        (external_id,message_order,author,sent_at,source_type,conversation_id,content_hash)
        SELECT n::text,n,'Jana','2025-01-01 08:00Z'::timestamptz+
          greatest(0,n-40)*interval '1 day'+n*interval '1 minute','discord','team',n::text
          FROM generate_series(1,47) n""")


def coverage(dsn):
    with archive(dsn) as hybrid:
        interval = resolve_archive_time_range(date(2025, 1, 1), date(2025, 1, 8), "UTC")
        chunks = hybrid.search_hybrid(
            "schůze", [1., 0., 0.], 8, ChatScope(source_type="discord", conversation_id="team"),
            time_range=interval,
        )
        return len({chunk.started_at.astimezone(interval.start_at.tzinfo).date()
                    for chunk in chunks}) / 8


def insert_confirmations(connection, with_vector):
    connection.execute("""INSERT INTO message_contents(content_hash,content,occurrence_count)
        VALUES ('repeated','Potvrzuji rezervaci.',10)""")
    connection.execute("""INSERT INTO source_messages
        (external_id,message_order,author,sent_at,source_type,conversation_id,content_hash)
        SELECT 'repeat-'||n,n,'Eva','2025-01-01 08:00Z'::timestamptz+
          (n-1)*interval '1 day',CASE WHEN n=0 THEN 'discord' ELSE 'whatsapp' END,
          'team','repeated' FROM generate_series(0,9) n""")
    if with_vector:
        connection.execute("""INSERT INTO rag_chunks
            (embedding_index_id,id,content,authors,source_message_ids,channel,started_at,
             ended_at,embedding_model,embedding,metadata)
            SELECT 'default-openai','indexed',c.content,ARRAY[author],ARRAY[external_id],
              conversation_id,sent_at,sent_at,'fixture','[1,0,0]',
              jsonb_build_object('source_type',source_type,'conversation_id',conversation_id)
            FROM source_messages JOIN message_contents c USING(content_hash)
            WHERE external_id='repeat-1'""")
        connection.execute("""INSERT INTO rag_chunk_messages
            (embedding_index_id,chunk_id,message_id,position)
            VALUES ('default-openai','indexed','repeat-1',0)""")


def repeated_coverage(dsn, with_vector):
    with archive(dsn) as hybrid:
        with hybrid.retrieval._connect() as connection:
            insert_confirmations(connection, with_vector)
        interval = resolve_archive_time_range(date(2025, 1, 1), date(2025, 1, 8), "UTC")
        chunks = hybrid.search_hybrid(
            "potvrzuji", [1., 0., 0.], 8, ChatScope(source_type="whatsapp", conversation_id="team"),
            time_range=interval,
        )
        expected = {f"repeat-{n}" for n in range(1, 9)}
        found = [key for chunk in chunks for key in chunk.source_message_ids]
        assert set(found) <= expected and len(found) == len(set(found))
        return len(found) / len(expected)


if __name__ == "__main__":
    dsn = os.environ["POSTGRES_TEST_DSN"]
    print({"covered_days_fraction": coverage(dsn),
           "identical_text": repeated_coverage(dsn, False),
           "identical_text_with_vector": repeated_coverage(dsn, True)})
