import asyncio
import json
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.ingestion_routes import register_ingestion_routes
from backend.test_whatsapp_coordinator import FakeIngestionService
from backend.whatsapp_import import WhatsAppImportCoordinator
from backend.whatsapp_stream import import_records


ROW = b"13/7/26 09:15 - Ada: private message\n"
ARGUMENTS = (ROW * 801, "chat.txt", "room", "Room", "DMY", "UTC", None)
NDJSON = "application/x-ndjson"


def upload(service, payload=ROW, accept=NDJSON):
    application = FastAPI()
    register_ingestion_routes(application, service, WhatsAppImportCoordinator(service))
    with TestClient(application) as client:
        return client.post(
            "/imports/whatsapp", files={"export_file": ("chat.txt", payload)},
            data={"conversation_id": "room", "conversation_label": "Room"},
            headers={"Accept": accept},
        )


def test_progress_tracks_committed_batches_including_duplicates():
    class DuplicateImport(FakeIngestionService):
        def ingest(self, request):
            response = super().ingest(request)
            response.imported_count = 0
            return response

    service = DuplicateImport()
    counts = []
    result = WhatsAppImportCoordinator(service).import_export(
        *ARGUMENTS, progress=lambda n, total: counts.append(
            (n, total, len(service.import_requests))
        ),
    )
    assert [row for row in counts if row[1] is not None] == [
        (0, 801, 0), (400, 801, 1), (800, 801, 2), (801, 801, 3),
    ]
    assert result.imported_count == 0
    assert result.duplicate_count == 801


def test_progress_stream_returns_exactly_one_final_result_matching_json():
    plain = upload(FakeIngestionService(), accept="*/*")
    assert plain.status_code == 200 and plain.headers["content-type"] == "application/json"
    response = upload(FakeIngestionService())
    assert response.status_code == 200
    assert response.headers["content-type"] == NDJSON
    assert response.headers["x-accel-buffering"] == "no"
    records = [json.loads(line) for line in response.iter_lines()]
    assert records[0] == {"type": "progress", "processed_count": 0, "total_count": None}
    assert records[-2] == {"type": "progress", "processed_count": 1, "total_count": 1}
    assert all(record["type"] == "progress" for record in records[:-1])
    assert records[-1] == {"type": "final", "response": plain.json()}
    assert records[-1]["response"]["indexing_job_id"] == "job-1"
    assert "private" not in response.text


@pytest.mark.parametrize("payload,fail,code", [
    (b"private invalid input", False, "invalid_export"),
    (ROW, True, "import_failed"),
])
def test_stream_failure_is_terminal_and_redacted(payload, fail, code):
    service = FakeIngestionService(fail_import=fail)
    response = upload(service, payload)
    records = [json.loads(line) for line in response.iter_lines()]
    assert records[-1]["type"] == "error" and records[-1]["code"] == code
    assert all(record["type"] == "progress" for record in records[:-1])
    assert "storage failed" not in response.text and "private" not in response.text
    assert service.finish_reasons == (["stopped"] if fail else [])


def test_disconnected_preflight_never_creates_a_session():
    service = FakeIngestionService()

    def cancel(processed, total):
        assert processed == 0 and total is None
        raise InterruptedError

    with pytest.raises(InterruptedError):
        WhatsAppImportCoordinator(service).import_export(*ARGUMENTS, progress=cancel)
    assert service.sessions == []


def test_disconnect_stops_after_the_current_transaction_without_scheduling_indexing():
    entered, release, stopped = Event(), Event(), Event()

    class PausedService(FakeIngestionService):
        def ingest(self, request):
            entered.set()
            assert release.wait(5)
            return super().ingest(request)

        def finish_session(self, session_id, request):
            result = super().finish_session(session_id, request)
            stopped.set()
            return result

    service = PausedService()

    async def disconnect():
        records = import_records(WhatsAppImportCoordinator(service), ARGUMENTS, 0.01)
        assert json.loads(await anext(records))["total_count"] is None
        try:
            async with asyncio.timeout(3):
                while not entered.is_set():
                    await anext(records)
                heartbeat = json.loads(await anext(records))
                assert heartbeat == {"type": "progress", "processed_count": 0, "total_count": 801}
        finally:
            await records.aclose()
            release.set()
        assert await asyncio.to_thread(stopped.wait, 3)

    asyncio.run(disconnect())
    assert len(service.import_requests) == 1
    assert service.finish_reasons == ["stopped"] and service.queue_indexing == [False]
