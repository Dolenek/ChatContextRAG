"""Measure the SQL for ten neighbors either side of a synthetic archive message."""
import argparse
import json
import time

import psycopg

from backend.chat_models import ChatScope
from backend.message_context_repository import PostgresMessageContextReader
from benchmarks.archive import connect_benchmark, latency


def fixture_query(size):
    # The archive fixture alternates sources across 113 rooms, so the same
    # source and room recur after exactly 226 messages.
    number = size // 2
    scope = ChatScope(
        source_type="discord" if number % 2 == 0 else "whatsapp",
        conversation_id=f"room-{number % 113}",
    )
    params = PostgresMessageContextReader._parameters(
        f"noise-{number}", 10, 10, scope, None,
    )
    expected = [f"noise-{number + offset * 226}" for offset in range(-10, 11)]
    return PostgresMessageContextReader._query(), params, expected


def plan_scans(plan):
    if "Index Name" in plan:
        yield {"index": plan["Index Name"],
               "rows": plan["Actual Rows"] * plan["Actual Loops"]}
    for child in plan.get("Plans", []):
        yield from plan_scans(child)


def benchmark(repeats):
    dsn = connect_benchmark()
    with psycopg.connect(dsn) as db:
        db.execute("SET TRANSACTION READ ONLY")
        size = db.execute("SELECT count(*) FROM archive_benchmark.source_messages").fetchone()[0]
        if size < 10_000:
            raise ValueError("Initialize benchmarks.archive with at least 10000 messages.")
        query, params, expected = fixture_query(size)
        db.execute("SET LOCAL statement_timeout='10s'")
        plan = db.execute(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query, params,
        ).fetchone()[0][0]["Plan"]
    samples = []
    for _ in range(repeats):
        with psycopg.connect(dsn) as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout='10s'")
            start = time.perf_counter()
            rows = db.execute(query, params).fetchall()
            samples.append((time.perf_counter() - start) * 1000)
            assert [row[0] for row in rows] == expected
    return {"size": size, "samples": repeats, "scans": list(plan_scans(plan)),
            "buffers": plan["Shared Hit Blocks"] + plan["Shared Read Blocks"],
            **latency(samples)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("Use a positive repeat count.")
    print(json.dumps(benchmark(args.repeats)))
