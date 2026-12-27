"""Run only on a dedicated, local PostgreSQL benchmark database."""
import argparse
import json
import math
import os
import statistics
import time
import tracemalloc

import psycopg
from psycopg.conninfo import make_conninfo

from backend.czech_search import index_sql
from backend.archive_text_search import PostgresArchiveTextSearch
from backend.hybrid_repository import PostgresHybridRepository
from backend.raw_message_writer import RawMessageWriter
from backend.raw_schema import raw_schema_statements
from benchmarks.scenarios import evaluate, messages, scenarios


def connect_benchmark():
    dsn = os.environ["POSTGRES_BENCH_DSN"]
    with psycopg.connect(dsn) as connection:
        if not connection.info.dbname.endswith("_bench"):
            raise ValueError("Use a dedicated database ending in _bench")
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        connection.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
    return make_conninfo(dsn, options="-c search_path=archive_benchmark,public")


def initialize(dsn):
    with psycopg.connect(dsn) as connection:
        connection.execute("CREATE SCHEMA archive_benchmark")
        connection.execute("SET LOCAL search_path=archive_benchmark")
        for statement in raw_schema_statements("fixture", 3):
            connection.execute(statement)
        connection.execute("SET LOCAL search_path=archive_benchmark,public")
        hybrid = PostgresHybridRepository(dsn, 3)
        connection.execute(hybrid._create_chunks_sql())
        connection.execute(hybrid._create_links_sql())
        insert_fixtures(connection)


def insert_fixtures(connection):
    for message in messages():
        digest = RawMessageWriter.content_hash(message.content)
        connection.execute(
            """INSERT INTO message_contents(content_hash,content,occurrence_count)
               VALUES (%s,%s,1) ON CONFLICT(content_hash) DO UPDATE SET
               occurrence_count=message_contents.occurrence_count+1""",
            (digest, message.content),
        )
        connection.execute(
            """INSERT INTO source_messages(external_id,message_order,author,sent_at,
                   source_type,conversation_id,content_hash) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (message.external_id, message.message_order, message.author, message.timestamp,
             message.source_type, message.conversation_id, digest),
        )


def grow(dsn, size):
    with psycopg.connect(dsn) as connection:
        count = connection.execute(
            "SELECT count(*) FROM archive_benchmark.source_messages"
        ).fetchone()[0]
        if size < count:
            raise ValueError("Use ascending sizes or a fresh benchmark database")
        for start in range(count + 1, size + 1, 50_000):
            stop = min(size, start + 49_999)
            connection.execute(
                """INSERT INTO message_contents(content_hash,content,occurrence_count)
                   SELECT 'noise-'||n,CASE WHEN n %% 997=0 THEN 'porada týmu '
                     ELSE 'Dnes je na serveru zpráva ' END||n,1
                   FROM generate_series(%s,%s) n""", (start, stop))
            connection.execute(
                """INSERT INTO source_messages(external_id,message_order,author,sent_at,
                       source_type,conversation_id,content_hash)
                   SELECT 'noise-'||n,n,'Osoba '||(n %% 191),
                     '2021-01-01'::timestamptz+n*interval '30 seconds',
                     CASE WHEN n %% 2=0 THEN 'discord' ELSE 'whatsapp' END,
                     'room-'||(n %% 113),'noise-'||n
                   FROM generate_series(%s,%s) n""", (start, stop))
            connection.commit()
        connection.execute("ANALYZE message_contents")
        connection.execute("ANALYZE source_messages")


def search_case(search, case):
    result = search.search(case.terms, case.match, "all", case.sort, 8, case.scope,
                           author=case.author)
    assert all((m.source_type, m.conversation_id) ==
               (case.scope.source_type, case.scope.conversation_id) for m in result.messages)
    return [m.external_id for m in result.messages]


class CountingConnection(psycopg.Connection):
    queries = 0

    def execute(self, *args, **kwargs):
        type(self).queries += 1
        return super().execute(*args, **kwargs)


def measure_hybrid(dsn, repeats):
    from pgvector.psycopg import register_vector

    def connect():
        connection = CountingConnection.connect(dsn)
        register_vector(connection)
        CountingConnection.queries = 0
        return connection

    hybrid = PostgresHybridRepository(dsn, 3).retrieval
    hybrid.ensure_schema = lambda: None
    hybrid._connect = connect
    elapsed = []
    for _ in range(repeats):
        start = time.perf_counter()
        chunks = hybrid.search("porada", [1, 0, 0], 8, dimensions=3)
        assert chunks and any("porada" in chunk.content for chunk in chunks)
        elapsed.append((time.perf_counter() - start) * 1000)
    return {"queries": CountingConnection.queries, **latency(elapsed)}


def latency(samples):
    return {"p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(sorted(samples)[math.ceil(len(samples) * .95) - 1], 2)}


def measure(dsn, size, repeats):
    search = PostgresArchiveTextSearch(lambda: None, lambda: psycopg.connect(dsn))
    cases = list(scenarios())
    elapsed, results = [], []
    tracemalloc.start()
    for case in cases:
        started = time.perf_counter()
        results.append(search_case(search, case))
        elapsed.append((time.perf_counter() - started) * 1000)
    hybrid = measure_hybrid(dsn, repeats)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return {"messages": size, "cases": len(cases), "text": latency(elapsed),
            "hybrid": hybrid, "python_peak_bytes": peak, **evaluate(cases, results)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--index-fuzzy", action="store_true")
    parser.add_argument("--sizes", type=int, nargs="+", default=[100_000])
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 1 or min(args.sizes) < 1000:
        parser.error("Use positive repeats and at least 1000 messages")
    dsn = connect_benchmark()
    if args.initialize:
        initialize(dsn)
    for size in args.sizes:
        grow(dsn, size)
        if args.index_fuzzy:
            with psycopg.connect(dsn) as connection:
                connection.execute(index_sql(concurrent=False))
        print(json.dumps(measure(dsn, size, args.repeats)), flush=True)


if __name__ == "__main__":
    main()
