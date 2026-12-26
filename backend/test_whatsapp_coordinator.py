import io
import zipfile

import pytest

from backend.models import ImportResponse, IngestionSessionView
from backend.whatsapp_import import WhatsAppImportCoordinator
from backend.whatsapp_parser import WhatsAppExportParser


def test_preview_reports_zip_entry_selection_without_starting_ingestion() -> None:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("one.txt", "13/7/2026 09:15 - Ada: One")
        archive.writestr("two.txt", "13/7/2026 09:15 - Ada: Two")
    ingestion = FakeIngestionService()

    preview = WhatsAppImportCoordinator(ingestion).preview(
        payload.getvalue(), "chat.zip", None, "UTC", None,
    )

    assert preview.requires_text_entry is True
    assert preview.available_text_entries == ["one.txt", "two.txt"]
    assert ingestion.sessions == []


def test_import_requires_explicit_order_for_ambiguous_dates() -> None:
    coordinator = WhatsAppImportCoordinator(FakeIngestionService())

    with pytest.raises(ValueError, match="DMY nebo MDY"):
        coordinator.import_export(
            b"7/8/26, 09:15 - Ada: Hello\n", "chat.txt", "family", "Family",
            None, "UTC", None,
        )


def test_import_stores_at_most_four_hundred_messages_per_request() -> None:
    ingestion = FakeIngestionService()
    coordinator = WhatsAppImportCoordinator(ingestion)

    result = coordinator.import_export(
        b"13/7/26 09:15 - Ada: Hello\n" * 401, "chat.txt", "family", "Family", "DMY", "UTC", None,
    )

    assert [len(request.messages) for request in ingestion.import_requests] == [400, 1]
    assert result.parsed_count == 401
    assert result.imported_count == 401
    assert result.indexing_job_id == "job-1"
    assert ingestion.finish_reasons == ["completed"]


def test_failed_import_stops_the_created_session() -> None:
    ingestion = FakeIngestionService(fail_import=True)
    coordinator = WhatsAppImportCoordinator(ingestion)

    with pytest.raises(RuntimeError, match="storage failed"):
        coordinator.import_export(
            b"13/7/26 09:15 - Ada: Hello\n" * 401, "chat.txt", "family", "Family", "DMY", "UTC", None,
        )

    assert ingestion.finish_reasons == ["stopped"]
    assert ingestion.queue_indexing == [False]


@pytest.mark.parametrize(
    ("payload", "file_name", "message"),
    [
        (b"\xff", "chat.txt", "UTF-8"),
        (b"not a zip", "chat.zip", "platný ZIP"),
    ],
)
def test_parser_rejects_invalid_file_encodings_and_archives(payload, file_name, message) -> None:
    with pytest.raises(ValueError, match=message):
        WhatsAppExportParser().parse(payload, file_name)


def test_parser_rejects_unknown_timezone() -> None:
    with pytest.raises(ValueError, match="zóna"):
        WhatsAppExportParser().parse(
            b"13/7/2026 09:15 - Ada: Hello\n", "chat.txt",
            timezone_name="Mars/Olympus",
        )


class FakeIngestionService:
    def __init__(self, fail_import=False) -> None:
        self.fail_import = fail_import
        self.sessions = []
        self.import_requests = []
        self.finish_reasons = []
        self.queue_indexing = []

    def create_session(self, request):
        self.sessions.append(request)
        return IngestionSessionView(session_id="session-1", status="running")

    def ingest_batches(self, session_id, batches):
        return sum(self.ingest(batch).imported_count for batch in batches)

    def ingest(self, request):
        if self.fail_import:
            raise RuntimeError("storage failed")
        self.import_requests.append(request)
        return ImportResponse(
            imported_count=len(request.messages), chunk_count=0,
            messages=request.messages,
        )

    def finish_session(self, _session_id, request):
        self.finish_reasons.append(request.reason)
        self.queue_indexing.append(request.queue_indexing)
        return IngestionSessionView(
            session_id="session-1", status=request.reason,
            indexing_job_id="job-1" if request.reason == "completed" else None,
        )


def test_preview_preserves_counts_and_first_samples_with_mixed_line_endings() -> None:
    service = FakeIngestionService()
    payload = (b"[7/13/26, 9:15PM] Ada: Hello\r\ncontinued\r" * 6
               + b"[7/13/26, 9:16PM] Alice left\n[7/13/26, 9:16PM] Ada: <Media omitted>")
    preview = WhatsAppImportCoordinator(service).preview(
        payload, "chat.txt", None, "UTC", None,
    )
    assert preview.detected_date_order == "MDY"
    assert preview.message_count == 8
    assert preview.system_message_count == preview.media_placeholder_count == 1
    assert len(preview.samples) == 5
    assert preview.samples[0].content == "Hello\ncontinued"
    assert preview.samples[0].timestamp.hour == 21
    assert service.sessions == []


@pytest.mark.parametrize("invalid", [
    b"31/02/26 09:16 - Ada: invalid date",
    b"13/7/26 09:16 - Ada: contains\x00null",
    b"13/7/26 09:16 - Ada: " + b"a" * 10001,
])
def test_invalid_tail_prevents_writing_earlier_batches(invalid) -> None:
    service = FakeIngestionService()
    coordinator = WhatsAppImportCoordinator(service)
    payload = b"13/7/26 09:15 - Ada: valid\n" * 401 + invalid
    with pytest.raises(ValueError):
        coordinator.import_export(payload, "chat.txt", "a", "A", "DMY", "UTC", None)
    assert service.sessions == service.import_requests == []


def test_non_contiguous_duplicate_ordinals_keep_original_ids_and_order() -> None:
    service = FakeIngestionService()
    payload = (b"13/7/26 09:15 - Ada: same\n13/7/26 09:14 - Bob: earlier\n"
               b"13/7/26 09:15 - Ada: same\n")
    coordinator = WhatsAppImportCoordinator(service)
    coordinator.import_export(payload, "chat.txt", "test", "Test", "DMY", "UTC", None)
    first, earlier, second = service.import_requests[0].messages
    assert earlier.message_order < first.message_order < second.message_order
    assert first.external_id != second.external_id
    assert second.message_order == first.message_order + 1


def test_upload_routes_keep_synchronous_archive_work_off_the_event_loop() -> None:
    import asyncio
    from io import BytesIO

    from fastapi import FastAPI, UploadFile
    from backend.ingestion_routes import register_ingestion_routes

    class Probe:
        @staticmethod
        def preview(*_args):
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            return "checked"

        import_export = preview

    app = FastAPI()
    register_ingestion_routes(app, None, Probe())
    paths = {route.path: route.endpoint for route in app.routes}
    preview = paths["/imports/whatsapp/preview"]
    store = paths["/imports/whatsapp"]
    assert asyncio.run(preview(UploadFile(BytesIO(b"preview")))) == "checked"
    assert asyncio.run(store(UploadFile(BytesIO(b"store")), "a", "A")) == "checked"
