"""Measure unscoped first and last occurrences of frequent and rare words."""
import argparse
import json
import time

import psycopg

from backend.archive_text_search import PostgresArchiveTextSearch
from backend.occurrence_index import available, install
from backend.openai_gateway import ExternalIntegrationError
from benchmarks.archive import connect_benchmark, latency
from benchmarks.scenarios import messages


def expected_rows(size, term, sort):
    descending = sort == "newest"
    if term == "Jiskra":
        matches = [m for m in messages() if term in m.content]
        rows = sorted(matches, key=lambda message: message.timestamp, reverse=descending)
        return [message.external_id for message in rows][:8]
    if term == "nenalezeno":
        return []
    step = 997 if term == "porada" else 1
    first_noise = len(list(messages())) + 1
    first = (size // step) * step if descending else ((first_noise + step - 1) // step) * step
    sign = -1 if descending else 1
    numbers = (first + sign * i * step for i in range(10))
    return [f"noise-{n}" for n in numbers if term == "porada" or n % 997][:8]


def measure(search, size, term, sort, repeats):
    expected = expected_rows(size, term, sort)
    samples, timeouts = [], 0
    for _ in range(repeats):
        start = time.perf_counter()
        try:
            result = search.search([term], "whole_term", "all", sort, 8)
        except ExternalIntegrationError as error:
            if not isinstance(error.__cause__, psycopg.errors.QueryCanceled):
                raise
            timeouts += 1
            continue
        samples.append((time.perf_counter() - start) * 1000)
        assert [row.external_id for row in result.messages] == expected
        assert result.chronology_complete
    return {"size": size, "sort": sort, "query": term, "timeouts": timeouts,
            "completed": len(samples), **(latency(samples) if samples else {})}


def run(repeats, index_time):
    dsn = connect_benchmark()
    with psycopg.connect(dsn, autocommit=True) as db:
        if index_time:
            install(db)
        print(json.dumps({"time_index": available(db)}), flush=True)
        size = db.execute("SELECT count(*) FROM archive_benchmark.source_messages").fetchone()[0]
        if size < 10_000:
            raise ValueError("Initialize benchmarks.archive with at least 10000 messages.")
    search = PostgresArchiveTextSearch(lambda: None, lambda: psycopg.connect(dsn))
    for term in ("Jiskra", "nenalezeno", "porada", "Dnes"):
        for sort in ("oldest", "newest"):
            print(json.dumps(measure(search, size, term, sort, repeats)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--index-time", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("Use a positive repeat count.")
    run(args.repeats, args.index_time)
