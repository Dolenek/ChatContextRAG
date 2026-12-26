import hashlib
from typing import List, Sequence

from psycopg.types.json import Jsonb

from backend.content_occurrences import ContentOccurrences
from backend.ingestion_errors import IngestionSessionNotFoundError
from backend.vector_models import NormalizedMessage


class RawMessageWriter:
    def store_messages(
        self, connection, session_id: str, messages: Sequence[NormalizedMessage],
        on_change=None,
    ) -> tuple:
        unique_messages = self.deduplicate_messages(messages)
        self._assert_running_session(connection, session_id)
        self._lock_message_ids(connection, unique_messages)
        previous = self._existing_messages(connection, unique_messages)
        hashes = [self.content_hash(message.content) for message in unique_messages]
        counts = ContentOccurrences(unique_messages, hashes, previous)
        inserted_contents = counts.prepare(connection)
        changed = self._upsert_messages(connection, unique_messages, hashes, previous)
        inserted_links = self._link_session_messages(connection, session_id, unique_messages)
        counts.apply(connection)
        self._increment_session_count(connection, session_id, inserted_links)
        if changed and on_change:
            on_change(connection)
        return len(unique_messages) - len(previous), inserted_contents

    def _upsert_messages(self, connection, messages, hashes, previous) -> int:
        rows = []
        for message, digest in zip(messages, hashes):
            order = message.message_order
            if order is None:
                saved = previous.get(message.external_id)
                order = int(saved[1]) if saved else self.message_order(message.external_id)
            rows.append((
                message.external_id, order, message.author, message.timestamp,
                message.channel, message.channel_id, message.guild_id, message.source_type,
                message.conversation_id or message.channel_id,
                message.conversation_label or message.channel,
                message.container_id or message.guild_id, message.container_label,
                Jsonb(message.source_metadata), digest,
            ))
        if not rows:
            return 0
        columns = tuple(list(column) for column in zip(*rows))
        return connection.execute(self._message_upsert_sql(), columns).rowcount

    @staticmethod
    def _message_upsert_sql() -> str:
        return """INSERT INTO source_messages
          (external_id,message_order,author,sent_at,channel,channel_id,guild_id,
           source_type,conversation_id,conversation_label,container_id,
           container_label,source_metadata,content_hash)
          SELECT * FROM unnest(
            %s::text[],%s::numeric[],%s::text[],%s::timestamptz[],%s::text[],%s::text[],
            %s::text[],%s::text[],%s::text[],%s::text[],%s::text[],%s::text[],
            %s::jsonb[],%s::text[])
          ON CONFLICT(external_id) DO UPDATE SET author=EXCLUDED.author,
            message_order=EXCLUDED.message_order,
            sent_at=EXCLUDED.sent_at,channel=EXCLUDED.channel,
            channel_id=EXCLUDED.channel_id,guild_id=EXCLUDED.guild_id,
            source_type=EXCLUDED.source_type,conversation_id=EXCLUDED.conversation_id,
            conversation_label=EXCLUDED.conversation_label,
            container_id=EXCLUDED.container_id,container_label=EXCLUDED.container_label,
            source_metadata=EXCLUDED.source_metadata,content_hash=EXCLUDED.content_hash,
            updated_at=NOW()
          WHERE (source_messages.author,source_messages.sent_at,source_messages.channel,
            source_messages.channel_id,source_messages.guild_id,source_messages.source_type,
            source_messages.conversation_id,source_messages.conversation_label,
            source_messages.container_id,source_messages.container_label,
            source_messages.source_metadata,source_messages.content_hash)
          IS DISTINCT FROM
            (EXCLUDED.author,EXCLUDED.sent_at,EXCLUDED.channel,EXCLUDED.channel_id,
             EXCLUDED.guild_id,EXCLUDED.source_type,EXCLUDED.conversation_id,
             EXCLUDED.conversation_label,EXCLUDED.container_id,
             EXCLUDED.container_label,EXCLUDED.source_metadata,EXCLUDED.content_hash)
          OR source_messages.message_order IS DISTINCT FROM EXCLUDED.message_order"""

    @staticmethod
    def _link_session_messages(connection, session_id, messages) -> int:
        message_ids = [message.external_id for message in messages]
        result = connection.execute(
            """INSERT INTO ingestion_session_messages(session_id,message_id)
               SELECT %s, imported.message_id FROM unnest(%s::text[]) imported(message_id)
               ON CONFLICT DO NOTHING""",
            (session_id, message_ids),
        )
        return result.rowcount

    @staticmethod
    def _increment_session_count(
        connection, session_id: str, inserted_links: int,
    ) -> None:
        connection.execute(
            """UPDATE ingestion_sessions
               SET raw_message_count=raw_message_count+%s WHERE id=%s""",
            (inserted_links, session_id),
        )

    @staticmethod
    def _existing_messages(connection, messages) -> dict:
        message_ids = [message.external_id for message in messages]
        rows = connection.execute(
            """SELECT external_id,content_hash,message_order FROM source_messages
               WHERE external_id=ANY(%s)""", (message_ids,),
        ).fetchall()
        return {key: (digest, order) for key, digest, order in rows}

    @staticmethod
    def _lock_message_ids(connection, messages) -> None:
        message_ids = [message.external_id for message in messages]
        connection.execute(
            """SELECT pg_advisory_xact_lock(hashtextextended(message_id, 0))
               FROM (SELECT DISTINCT unnest(%s::text[]) AS message_id
                     ORDER BY message_id) locked_messages""",
            (message_ids,),
        )

    @staticmethod
    def _assert_running_session(connection, session_id: str) -> None:
        row = connection.execute(
            "SELECT status FROM ingestion_sessions WHERE id=%s FOR UPDATE", (session_id,)
        ).fetchone()
        if not row:
            raise IngestionSessionNotFoundError()
        if row[0] != "running":
            raise ValueError("Ingestion session is not running.")

    @staticmethod
    def deduplicate_messages(
        messages: Sequence[NormalizedMessage],
    ) -> List[NormalizedMessage]:
        latest_by_external_id = {}
        for message in messages:
            latest_by_external_id[message.external_id] = message
        return list(latest_by_external_id.values())

    @staticmethod
    def content_hash(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def message_order(external_id: str) -> int:
        return int(external_id) if external_id.isdigit() else 0
