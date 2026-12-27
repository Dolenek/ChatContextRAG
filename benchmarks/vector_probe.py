"""Measure ranked search with stored synthetic halfvecs and the production HNSW index."""
import argparse
import json
import time
from datetime import date, timezone

import numpy as np
import psycopg
from pgvector import HalfVector
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg.conninfo import make_conninfo

from backend.archive_time import resolve_archive_time_range
from backend.chat_models import ChatScope
from backend.hybrid_repository import PostgresHybridRepository
from backend.hybrid_search_sql import vector_search_sql, vector_parameters
from backend.raw_schema import raw_schema_statements
from benchmarks.archive import CountingConnection, connect_benchmark, latency

INDEX_ID = "default-openai"
SCOPE = ChatScope(source_type="discord", conversation_id="room-0")
INTERVAL = resolve_archive_time_range(date(2025, 1, 1), date(2025, 1, 8), "UTC")
TOPICS = 251


def centers(dimensions):
    return np.random.default_rng(42).standard_normal((TOPICS, dimensions), dtype=np.float32)


def copy_vectors(connection, size, dimensions):
    topics = centers(dimensions)
    generator = np.random.default_rng(43)
    connection.execute("CREATE TEMP TABLE samples (n int, embedding halfvec) ON COMMIT DROP")
    with connection.cursor().copy("COPY samples FROM STDIN (FORMAT BINARY)") as stream:
        stream.set_types(["int4", "halfvec"])
        for start in range(1, size + 1, 512):
            rows = min(512, size + 1 - start)
            noise = generator.standard_normal((rows, dimensions), dtype=np.float32)
            for n, delta in enumerate(noise, start):
                stream.write_row((n, HalfVector(topics[n % TOPICS] + 0.3 * delta)))


def store_archive(connection, size):
    connection.execute("""INSERT INTO message_contents(content_hash,content,occurrence_count)
        SELECT n::text,(CASE WHEN n %% 149=0 THEN 'porada' ELSE 'příspěvek' END)||' '||n,1
        FROM generate_series(1,%s) n""", (size,))
    connection.execute("""INSERT INTO source_messages
        (external_id,message_order,author,sent_at,source_type,conversation_id,content_hash)
        SELECT n::text,n,'Jana','2025-01-01 00:00Z'::timestamptz+
          (8*(n-1)/%s)*interval '1 day'+(n %% 86400)*interval '1 second',
          CASE WHEN n %% 2=0 THEN 'discord' ELSE 'whatsapp' END,
          'room-'||(n / 2 %% 4),n::text FROM generate_series(1,%s) n""", (size, size))
    connection.execute("""INSERT INTO rag_chunks
        (embedding_index_id,id,content,authors,source_message_ids,channel,started_at,
         ended_at,embedding_model,embedding,metadata)
        SELECT %s,m.external_id,c.content,ARRAY[m.author],ARRAY[m.external_id],m.conversation_id,
          m.sent_at,m.sent_at,'fixture',s.embedding,jsonb_build_object(
            'source_type',m.source_type,'conversation_id',m.conversation_id)
        FROM samples s JOIN source_messages m ON m.external_id=s.n::text
        JOIN message_contents c USING(content_hash)""", (INDEX_ID,))
    connection.execute("""INSERT INTO rag_chunk_messages
        (embedding_index_id,chunk_id,message_id,position)
        SELECT embedding_index_id,id,id,0 FROM rag_chunks""")


def initialize(dsn, schema_name, size, dimensions):
    schema = sql.Identifier(schema_name)
    with psycopg.connect(dsn) as connection:
        register_vector(connection)
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        connection.execute(sql.SQL("SET LOCAL search_path={}").format(schema))
        for statement in raw_schema_statements("fixture", dimensions):
            connection.execute(statement)
        connection.execute(sql.SQL("SET LOCAL search_path={},public").format(schema))
        hybrid = PostgresHybridRepository(dsn, dimensions)
        connection.execute(hybrid._create_chunks_sql())
        connection.execute(hybrid._create_links_sql())
        copy_vectors(connection, size, dimensions)
        store_archive(connection, size)
        connection.execute("SET LOCAL max_parallel_maintenance_workers = 0")
        connection.execute("SET LOCAL maintenance_work_mem = '512MB'")
        hybrid._ensure_model_indexes(connection)
        for table in ("source_messages", "message_contents", "rag_chunks", "rag_chunk_messages"):
            connection.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(table)))


def exact_neighbors(connection, vector, scope):
    # Adding zero forces exhaustive cosine sorting instead of an ANN index scan.
    rows = connection.execute("""SELECT id FROM rag_chunks
        WHERE embedding_index_id=%s AND (%s::text IS NULL OR
          (metadata->>'source_type'=%s AND metadata->>'conversation_id'=%s))
        ORDER BY (embedding <=> %s)+0, id LIMIT 8""",
        (INDEX_ID, scope.source_type if scope else None, SCOPE.source_type,
         SCOPE.conversation_id, HalfVector(vector))).fetchall()
    return {row[0] for row in rows}


def retrieval(dsn, dimensions):
    def connect():
        connection = CountingConnection.connect(dsn)
        connection.read_only = True
        register_vector(connection)
        CountingConnection.queries = 0
        return connection

    hybrid = PostgresHybridRepository(dsn, dimensions)
    hybrid.retrieval.ensure_schema = lambda: None
    hybrid.retrieval._connect = connect
    return hybrid


def measure(hybrid, connection, vectors, scope=None, mixed=False, interval=None):
    timings, recall, covered, queries = [], [], [], []
    for vector in vectors:
        start = time.perf_counter()
        chunks = hybrid.search_hybrid(
            "porada" if mixed else "beztextoveshody", vector, 8, scope, time_range=interval,
        )
        timings.append((time.perf_counter() - start) * 1000)
        queries.append(CountingConnection.queries)
        assert chunks and all(c.source_message_ids for c in chunks)
        if not mixed:
            assert all(c.chunk_id for c in chunks)
        if scope:
            assert all((c.source_type, c.conversation_id) ==
                       (scope.source_type, scope.conversation_id) for c in chunks)
        if interval:
            assert all(interval.contains(c.started_at) for c in chunks)
            covered.append(len({c.started_at.astimezone(timezone.utc).date() for c in chunks}))
        if not mixed and not interval:
            expected = exact_neighbors(connection, vector, scope)
            recall.append(len(expected & {c.chunk_id for c in chunks}) / len(expected))
    metrics = {**latency(timings), "max_sql": max(queries)}
    if recall:
        metrics["exact_cosine_recall_at_8"] = round(sum(recall) / len(recall), 4)
    if covered:
        metrics["mean_days_of_8"] = round(sum(covered) / len(covered), 2)
    return metrics


def evaluate(dsn, size, dimensions, repeats):
    vectors = centers(dimensions)[:repeats]
    hybrid = retrieval(dsn, dimensions)
    with psycopg.connect(dsn) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        register_vector(connection)
        schema = connection.execute("SELECT current_schema()").fetchone()[0]
        if schema != f"vectors_{size}_{dimensions}":
            raise ValueError("Initialize this size and dimension first with --initialize.")
        assert connection.execute("SELECT count(*) FROM rag_chunks").fetchone()[0] == size
        plan = connection.execute(
            "EXPLAIN (ANALYZE, BUFFERS) " + vector_search_sql(INDEX_ID, dimensions),
            vector_parameters(vectors[0], None),
        ).fetchall()
        return {
            "vectors": size, "dimensions": dimensions, "repeats": repeats,
            "hnsw": any("_hnsw" in line for line, in plan),
            "vector": measure(hybrid, connection, vectors),
            "scoped": measure(hybrid, connection, vectors, SCOPE),
            "hybrid": measure(hybrid, connection, vectors, mixed=True),
            "scoped_hybrid_dates": measure(hybrid, connection, vectors, SCOPE, True, INTERVAL),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--vectors", type=int, default=100_000)
    parser.add_argument("--dimensions", type=int, default=384)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.repeats <= TOPICS or not 1 <= args.dimensions <= 4000 or args.vectors < 256:
        parser.error("Use 1–251 queries, 1–4000 dimensions, and at least 256 vectors.")
    schema = f"vectors_{args.vectors}_{args.dimensions}"
    dsn = make_conninfo(connect_benchmark(), options=f"-c search_path={schema},public")
    if args.initialize:
        initialize(dsn, schema, args.vectors, args.dimensions)
    print(json.dumps(evaluate(dsn, args.vectors, args.dimensions, args.repeats)))


if __name__ == "__main__":
    main()
