from itertools import islice
from typing import Iterator, Optional

from backend.models import (
    FinishIngestionRequest, ImportRequest, IngestionSessionRequest,
    SourceMessageInput, WhatsAppImportPreview, WhatsAppImportResponse, WhatsAppPreviewMessage,
)
from backend.services import MessageIngestionService
from backend.whatsapp_inputs import WhatsAppInputFactory
from backend.whatsapp_parser import (
    WhatsAppExportParser, WhatsAppTextEntrySelectionRequired,
)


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
        text_entry: Optional[str],
    ) -> WhatsAppImportResponse:
        stream = self.parser.open_export(
            payload, file_name, date_order, timezone_name, text_entry,
        )
        if stream.requires_date_order and not date_order:
            raise ValueError("U nejednoznačného data zvolte DMY nebo MDY.")
        factory = WhatsAppInputFactory(conversation_id, conversation_label)
        ordered = factory.validate_order(stream.messages())
        messages = factory.generate(stream.messages(), ordered)
        session = self.ingestion_service.create_session(IngestionSessionRequest(
            source_type="whatsapp", conversation_id=conversation_id,
            conversation_label=conversation_label,
        ))
        try:
            parsed_count, imported_count = self._store_batches(session.session_id, messages)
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

    def _store_batches(
        self, session_id: str, messages: Iterator[SourceMessageInput],
    ) -> tuple[int, int]:
        parsed_count = imported_count = 0
        while batch := list(islice(messages, 400)):
            parsed_count += len(batch)
            response = self.ingestion_service.ingest(ImportRequest(
                session_id=session_id, messages=batch,
            ))
            imported_count += response.imported_count
        return parsed_count, imported_count
