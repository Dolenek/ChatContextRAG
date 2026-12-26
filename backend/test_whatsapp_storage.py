import os
from dataclasses import replace

import psycopg
import pytest

from backend.models import IngestionSessionRequest
from backend.normalization import SourceMessageNormalizer
from backend.raw_repository import PostgresRawMessageRepository
from backend.services import MessageIngestionService
from backend.testing_database import isolated_database_dsn
from backend.vector_models import NormalizedMessage
from backend.whatsapp_import import WhatsAppImportCoordinator

pytestmark = pytest.mark.skipif(
    not os.getenv("POSTGRES_TEST_DSN"), reason="POSTGRES_TEST_DSN is not configured",
)


def test_reimport_repairs_legacy_ties_and_changed_timezone_only_once() -> None:
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn, available_providers=lambda: [])
        importer = WhatsAppImportCoordinator(
            MessageIngestionService(SourceMessageNormalizer(), raw, None),
        )
        payload = (b"13/7/26 09:15 - Ada: proposal\n13/7/26 09:15 - Ada: changed\n"
                   b"13/7/26 09:15 - Ada: confirmed")

        def upload(tz):
            return importer.import_export(payload, "chat.txt", "team", "Team", None, tz, None)

        assert upload("UTC").imported_count == 3
        with psycopg.connect(dsn) as db:
            db.execute("UPDATE source_messages SET message_order=0")
        assert upload("Europe/Prague").duplicate_count == 3
        repaired = stored_rows(dsn)
        assert [row[0] for row in repaired] == ["proposal", "changed", "confirmed"]
        assert all(int(row[1]) == int(row[2].timestamp()) * 1_000_000_000 + position
                   for position, row in enumerate(repaired))
        assert upload("Europe/Prague").imported_count == 0
        assert stored_rows(dsn) == repaired


def stored_rows(dsn):
    with psycopg.connect(dsn) as db:
        return db.execute("""SELECT content,message_order,sent_at,updated_at,external_id
            FROM source_messages JOIN message_contents USING(content_hash)
            ORDER BY message_order,external_id""").fetchall()


def test_explicit_zero_order_wins_and_an_omitted_order_cannot_erase_it() -> None:
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn)
        session = raw.create_session(IngestionSessionRequest(channel_id="room"))
        message = NormalizedMessage(
            external_id="123", author="Ada", content="hello", timestamp=None,
            channel="team", channel_id="room", guild_id="test",
        )
        raw.store_messages(session.session_id, [message])
        assert stored_rows(dsn)[0][1] == 123
        raw.store_messages(session.session_id, [replace(message, message_order=0)])
        raw.store_messages(session.session_id, [replace(message, content="edited")])
        assert stored_rows(dsn)[0][1] == 0
