"""Measure PostgreSQL polling by the actual summary worker during an import."""
import argparse
import json
import statistics

import psycopg

from backend.hybrid_repository import PostgresHybridRepository
from backend.normalization import SourceMessageNormalizer
from backend.raw_repository import PostgresRawMessageRepository
from backend.read_models import (
    PostgresReadModelRefresher, PostgresReadModelStore, ReadModelRefreshWorker,
)
from backend.services import MessageIngestionService
from backend.testing_database import isolated_database_dsn
from backend.whatsapp_import import WhatsAppImportCoordinator
from benchmarks.ingestion import import_once, verify
from benchmarks.whatsapp import fixture


class CountRefreshes(PostgresReadModelRefresher):
    def __init__(self, dsn):
        super().__init__(dsn)
        self.attempts = 0

    def refresh_next(self):
        self.attempts += 1
        return super().refresh_next()


def publish_and_check(dsn, size):
    refresher = PostgresReadModelRefresher(dsn, debounce_seconds=0)
    for _ in range(10):
        if not refresher.refresh_next():
            break
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT raw_message_count FROM workspace_read_summary").fetchone() == (size,)
        assert not db.execute("""SELECT 1 FROM read_model_refresh_state
            WHERE status<>'ready' OR published_revision<>requested_revision""").fetchone()


def measure(payload, size):
    with isolated_database_dsn() as dsn:
        store = PostgresReadModelStore(dsn)
        raw = PostgresRawMessageRepository(
            dsn, read_model_store=store, available_providers=lambda: [],
        )
        raw.ensure_schema()
        PostgresHybridRepository(dsn, 1536, store).ensure_schema()
        store.ensure_schema()
        publish_and_check(dsn, 0)
        service = MessageIngestionService(SourceMessageNormalizer(), raw, None)
        refresher = CountRefreshes(dsn)
        worker = ReadModelRefreshWorker(store, refresher)
        worker.start()
        try:
            elapsed = import_once(WhatsAppImportCoordinator(service), payload, size)
        finally:
            worker.stop()
        verify(dsn, size)
        publish_and_check(dsn, size)
        return {"elapsed_s": round(elapsed, 3), "worker_connections": refresher.attempts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", type=int, default=20_000)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if min(args.runs, args.messages) < 1:
        parser.error("Use positive message and repeat counts.")
    payload = fixture(args.messages)
    runs = [measure(payload, args.messages) for _ in range(args.runs)]
    print(json.dumps({
        "messages": args.messages, "runs": runs,
        "medians": {key: statistics.median(row[key] for row in runs) for key in runs[0]},
    }))
