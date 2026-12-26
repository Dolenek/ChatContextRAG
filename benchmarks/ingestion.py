"""Measure archive writes and retries in an isolated PostgreSQL test schema."""
import argparse
import json
import statistics
import time

import psycopg

from backend.normalization import SourceMessageNormalizer
from backend.raw_repository import PostgresRawMessageRepository
from backend.services import MessageIngestionService
from backend.testing_database import isolated_database_dsn
from backend.whatsapp_import import WhatsAppImportCoordinator
from benchmarks.whatsapp import fixture


def import_once(coordinator, payload, expected):
    started = time.perf_counter()
    result = coordinator.import_export(payload, "test.txt", "team", "Team", "DMY", "UTC", None)
    elapsed = time.perf_counter() - started
    assert result.imported_count == expected
    return elapsed


def verify(dsn, size):
    with psycopg.connect(dsn) as db:
        rows, positions, updated = db.execute("""SELECT count(*),
            count(DISTINCT message_order), max(updated_at) FROM source_messages""").fetchone()
        assert rows == positions == size
        assert not db.execute("""SELECT 1 FROM message_contents c
            LEFT JOIN (SELECT content_hash,count(*) AS tally FROM source_messages
                       GROUP BY content_hash) grouped USING (content_hash)
            WHERE c.occurrence_count IS DISTINCT FROM tally LIMIT 1""").fetchone()
        return updated


def measure(payload, size):
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn, available_providers=lambda: [])
        raw.ensure_schema()
        service = MessageIngestionService(SourceMessageNormalizer(), raw, None)
        coordinator = WhatsAppImportCoordinator(service)
        first = import_once(coordinator, payload, size)
        latest = verify(dsn, size)
        repeat = import_once(coordinator, payload, 0)
        assert verify(dsn, size) == latest
        return first, repeat


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", type=int, default=20_000)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--unique", action="store_true")
    args = parser.parse_args()
    payload = fixture(args.messages, unique=args.unique)
    results = [measure(payload, args.messages) for _ in range(args.runs)]
    first, repeat = zip(*results)
    print(json.dumps({
        "messages": args.messages, "unique": args.unique, "runs": args.runs,
        "first_median_s": round(statistics.median(first), 3),
        "retry_median_s": round(statistics.median(repeat), 3),
        "times_s": results,
    }))


if __name__ == "__main__":
    main()
