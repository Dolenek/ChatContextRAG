"""Measure repeat startup, chunk rendering and duplicate bursts without inference."""
import argparse
import hashlib
import json
import statistics
import time
import tracemalloc
from datetime import datetime, timedelta, timezone

import psycopg

from backend.chunking import ConversationAwareChunker
from backend.message_repetition import collapse_stream
from backend.raw_repository import PostgresRawMessageRepository
from backend.testing_database import isolated_database_dsn
from backend.vector_models import NormalizedMessage


def generate(count, repeated):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(count):
        yield NormalizedMessage(
            external_id=str(index), author="Ada" if repeated else f"Autor {index % 7}",
            content="Termín schůzky", timestamp=start + timedelta(milliseconds=index),
            channel="Javor", channel_id="20", guild_id="10",
        )


def render(count, repeated=False):
    chunks = ConversationAwareChunker().chunk_stream(collapse_stream(generate(count, repeated)))
    digest = hashlib.sha256()
    links = 0
    size = 0
    largest = 0
    for chunk in chunks:
        size += 1
        largest = max(largest, len(chunk.source_message_ids))
        digest.update(chunk.chunk_id.encode())
        for identifier in chunk.source_message_ids:
            if identifier != str(links):
                raise AssertionError("Lost or reordered source link")
            links += 1
    assert links == count
    return {"chunks": size, "largest_chunk_links": largest, "digest": digest.hexdigest()}


def measure_render(count, repeats):
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        summary = render(count)
        times.append(round(time.perf_counter() - start, 3))
    print(json.dumps({"messages": count, "render_seconds": times,
                      "median_seconds": statistics.median(times), **summary}), flush=True)
    tracemalloc.start()
    duplicates = render(count, repeated=True)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(json.dumps({"repeats": count, "peak_bytes": peak, **duplicates}), flush=True)


def populate(dsn, count):
    with psycopg.connect(dsn) as connection:
        connection.execute("""INSERT INTO message_contents(content_hash,content,occurrence_count)
            VALUES ('test-content','Testovací zpráva',%s)""", (count,))
        connection.execute("""INSERT INTO source_messages
            (external_id,message_order,author,channel,channel_id,guild_id,
             conversation_id,conversation_label,container_id,content_hash)
            SELECT n::text,n,'Ada','General','20','10','20','General','10','test-content'
            FROM generate_series(1,%s) n""", (count,))
        connection.execute("""INSERT INTO ingestion_sessions
            (id,channel_id,conversation_id,status) VALUES ('session','20','20','completed')""")


def current_version(dsn):
    with psycopg.connect(dsn) as connection:
        return connection.execute(
            "SELECT xmin::text FROM source_messages WHERE external_id='1'"
        ).fetchone()[0]


def measure_startup(count, repeats):
    with isolated_database_dsn() as dsn:
        PostgresRawMessageRepository(dsn).ensure_schema()
        populate(dsn, count)
        times, updated = [], []
        for _ in range(repeats):
            version = current_version(dsn)
            start = time.perf_counter()
            PostgresRawMessageRepository(dsn).ensure_schema()
            times.append(round(1000 * (time.perf_counter() - start), 2))
            with psycopg.connect(dsn) as connection:
                updated.append(connection.execute(
                    "SELECT COUNT(*) FROM source_messages WHERE xmin<>%s::xid", (version,),
                ).fetchone()[0])
        print(json.dumps({"messages": count, "startup_ms": times,
                          "median_ms": statistics.median(times), "rows_rewritten": updated}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--messages", type=int, default=100_000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--startup", action="store_true", help="Requires POSTGRES_TEST_DSN")
    args = parser.parse_args()
    if args.messages < 1 or args.repeats < 1:
        parser.error("Use a positive message and repeat count")
    if args.startup:
        measure_startup(args.messages, args.repeats)
    else:
        measure_render(args.messages, args.repeats)


if __name__ == "__main__":
    main()
