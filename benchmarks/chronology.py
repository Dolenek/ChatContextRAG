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


if __name__ == "__main__":
    print({"covered_days_fraction": coverage(os.environ["POSTGRES_TEST_DSN"])})
