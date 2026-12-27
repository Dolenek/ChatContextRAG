from itertools import islice
from typing import Callable, Iterator, Optional

from backend.models import (
    FinishIngestionRequest, ImportRequest, IngestionSessionRequest,
    SourceMessageInput, WhatsAppImportPreview, WhatsAppImportResponse, WhatsAppPreviewMessage,
)
from backend.services import MessageIngestionService
from backend.whatsapp_inputs import WhatsAppInputFactory
from backend.whatsapp_parser import (
    WhatsAppExportParser, WhatsAppTextEntrySelectionRequired,
)


Progress = Callable[[int, Optional[int]], None]


class WhatsAppImportCoordinator:
    def __init__(
        self, ingestion_service: MessageIngestionService,
        parser: Optional[WhatsAppExportParser] = None,
    ) -> None:
        self.ingestion_service = ingestion_service
        self.parser = parser or WhatsAppExportParser()

    def preview(
        self, payload: bytes, file_name: str, date_order: Optional[str],
        timezone_name: str, text_entry: Optional[str],
    ) -> WhatsAppImportPreview:
        try:
            stream = self.parser.open_export(
                payload, file_name, date_order, timezone_name, text_entry,
            )
        except WhatsAppTextEntrySelectionRequired as error:
            return WhatsAppImportPreview(
                file_name=file_name, message_count=0,
                available_text_entries=error.entries, requires_text_entry=True,
            )
        summary = WhatsAppImportPreview(
            file_name=file_name, text_entry=stream.text_entry, message_count=0,
            detected_date_order=stream.detected_date_order,
            requires_date_order=stream.requires_date_order,
        )
        for message in stream.messages():
            summary.message_count += 1
            summary.media_placeholder_count += message.is_media_placeholder
            summary.system_message_count += message.is_system
            if len(summary.samples) < 5:
                summary.samples.append(WhatsAppPreviewMessage(
                    author=message.author, content=message.content, timestamp=message.timestamp,
                ))
        return summary

    def import_export(
        self, payload: bytes, file_name: str, conversation_id: str,
        conversation_label: str, date_order: Optional[str], timezone_name: str,
        text_entry: Optional[str], *, progress: Optional[Progress] = None,
    ) -> WhatsAppImportResponse:
        stream = self.parser.open_export(
            payload, file_name, date_order, timezone_name, text_entry,
        )
        if stream.requires_date_order and not date_order:
            raise ValueError("U nejednoznačného data zvolte DMY nebo MDY.")
        factory = WhatsAppInputFactory(conversation_id, conversation_label)
        parsed_count, ordered = factory.validate_export(stream.messages(), progress)
        if progress:
            progress(0, parsed_count)
        return self._store(
            conversation_id, conversation_label, parsed_count,
            factory.generate(stream.messages(), ordered), progress,
        )

    def _store(
        self, conversation_id: str, conversation_label: str, parsed_count: int,
        messages: Iterator[SourceMessageInput], progress: Optional[Progress],
    ) -> WhatsAppImportResponse:
        session = self.ingestion_service.create_session(IngestionSessionRequest(
            source_type="whatsapp", conversation_id=conversation_id,
            conversation_label=conversation_label,
        ))
        try:
            batches = self._batches(session.session_id, messages, parsed_count, progress)
            imported_count = self.ingestion_service.ingest_batches(session.session_id, batches)
            finished = self.ingestion_service.finish_session(
                session.session_id, FinishIngestionRequest(reason="completed"),
            )
        except Exception:
            try:
                self.ingestion_service.finish_session(
                    session.session_id, FinishIngestionRequest(reason="stopped", queue_indexing=False),
                )
            except Exception:
                pass
            raise
        return WhatsAppImportResponse(
            parsed_count=parsed_count, imported_count=imported_count,
            duplicate_count=parsed_count - imported_count, skipped_count=0,
            conversation_id=conversation_id,
            indexing_job_id=finished.indexing_job_id,
        )

    @staticmethod
    def _batches(
        session_id: str, messages: Iterator[SourceMessageInput],
        total: int, progress: Optional[Progress],
    ) -> Iterator[ImportRequest]:
        processed = 0
        while batch := list(islice(messages, 400)):
            yield ImportRequest(session_id=session_id, messages=batch)
            # The repository requests another batch only after committing.
            processed += len(batch)
            if progress:
                progress(processed, total)
