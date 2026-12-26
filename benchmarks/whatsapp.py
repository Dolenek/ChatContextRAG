"""Measure WhatsApp export processing without a database or network service."""
import argparse
import hashlib
import json
import statistics
import time
import tracemalloc
from datetime import datetime, timedelta
from types import SimpleNamespace

from backend.whatsapp_import import WhatsAppImportCoordinator


def fixture(size, unique=False):
    start = datetime(2025, 1, 13)
    payload = bytearray()
    for index in range(size):
        if index % 17 == 0:
            when = (start + timedelta(minutes=index // 17)).strftime("%d/%m/%Y %H:%M")
        payload.extend(f"{when} - Jana: Změna číslo {index if unique else index % 13}\n".encode())
    return bytes(payload)


class CountingIngestion:
    def __init__(self):
        self.digest = hashlib.sha256()
        self.previous = -1
        self.inversions = 0

    @staticmethod
    def create_session(_request):
        return SimpleNamespace(session_id="test")

    def ingest_batches(self, session_id, batches):
        return sum(self.ingest(batch).imported_count for batch in batches)

    def ingest(self, request):
        assert 1 <= len(request.messages) <= 400
        for message in request.messages:
            self.digest.update(message.external_id.encode())
            self.inversions += message.message_order <= self.previous
            self.previous = message.message_order
        return SimpleNamespace(imported_count=len(request.messages))

    @staticmethod
    def finish_session(_session_id, request):
        assert request.reason == "completed"
        return SimpleNamespace(indexing_job_id=None)


def process(payload, size):
    ingestion = CountingIngestion()
    coordinator = WhatsAppImportCoordinator(ingestion)
    started = time.perf_counter()
    result = coordinator.import_export(
        payload, "test.txt", "team", "Team", "DMY", "UTC", None,
    )
    elapsed = time.perf_counter() - started
    assert result.imported_count == result.parsed_count == size
    return elapsed, ingestion.digest.hexdigest(), ingestion.inversions


def benchmark(size, runs):
    payload = fixture(size)
    times = [process(payload, size)[0] for _ in range(runs)]
    tracemalloc.start()
    try:
        _, digest, inversions = process(payload, size)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {
        "messages": size, "payload_bytes": len(payload), "python_peak_bytes": peak,
        "id_digest": digest, "out_of_order": inversions,
        "median_seconds": round(statistics.median(times), 3), "runs": runs,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", type=int, default=100_000)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.messages, args.runs)))
