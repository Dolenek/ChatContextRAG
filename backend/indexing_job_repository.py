from typing import Callable, List, Optional

from backend.indexing_job_sql import (
    claim_job_sql, claimable_job_sql, renew_lease_sql,
    select_jobs_sql, snapshot_messages_sql,
)
from backend.indexing_job_view import indexing_job_view
from backend.models import IndexingJobView, IngestionSessionView
from backend.ingestion_session_repository import PostgresIngestionSessionRepository


class PostgresIndexingJobRepository:
    _to_view = staticmethod(indexing_job_view)

    def __init__(
        self, ensure_schema: Callable[[], None], connect: Callable,
        lease_seconds: int = 90, available_providers: Callable[[], list[str]] | None = None,
    ) -> None:
        self.ensure_schema = ensure_schema
        self.connect = connect
        self.lease_seconds = lease_seconds
        self.available_providers = available_providers
        self.sessions = PostgresIngestionSessionRepository(
            lambda: self.ensure_schema(), lambda: self.connect(), available_providers,
        )

    def finish_session(
        self, session_id: str, reason: str, queue_indexing: bool = True,
    ) -> IngestionSessionView:
        return self.sessions.finish_session(session_id, reason, queue_indexing)

    def get_session(self, session_id: str) -> IngestionSessionView:
        return self.sessions.get_session(session_id)

    def queue_session_indexing(self, session_id: str) -> IngestionSessionView:
        return self.sessions.queue_session_indexing(session_id)

    def get(self, job_id: str) -> IndexingJobView:
        self.ensure_schema()
        with self.connect() as connection:
            row = connection.execute(select_jobs_sql("id=%s"), (job_id,)).fetchone()
        if not row:
            raise ValueError("Indexing job was not found.")
        return self._to_view(row)

    def list(self, limit: int) -> List[IndexingJobView]:
        self.ensure_schema()
        with self.connect() as connection:
            rows = connection.execute(
                select_jobs_sql("TRUE") + " ORDER BY created_at DESC LIMIT %s", (limit,)
            ).fetchall()
        return [self._to_view(row) for row in rows]

    def list_active(self) -> List[IndexingJobView]:
        self.ensure_schema()
        with self.connect() as connection:
            rows = connection.execute(
                select_jobs_sql("status IN ('queued','running')")
                + " ORDER BY created_at,id LIMIT 200"
            ).fetchall()
        return [self._to_view(row) for row in rows]

    def retry(self, job_id: str) -> IndexingJobView:
        self.ensure_schema()
        with self.connect() as connection:
            row = connection.execute(
                """UPDATE indexing_jobs SET status='queued', total_messages=0,
                   processed_messages=0, stored_chunks=0, last_error=NULL,
                   started_at=NULL, finished_at=NULL, worker_id=NULL,
                   lease_expires_at=NULL WHERE id=%s
                   AND status IN ('completed','failed','cancelled')
                   AND (finished_at IS NULL OR finished_at<=transaction_timestamp())
                   RETURNING id""",
                (job_id,),
            ).fetchone()
            if not row:
                self._raise_retry_error(connection, job_id)
            self._discard_job_staging(connection, job_id)
        return self.get(job_id)

    def cancel(self, job_id: str) -> IndexingJobView:
        self.ensure_schema()
        with self.connect() as connection:
            row = connection.execute(
                """UPDATE indexing_jobs SET status='cancelled', last_error=NULL,
                   finished_at=NOW(), worker_id=NULL, lease_expires_at=NULL
                   WHERE id=%s AND status IN ('queued','running') RETURNING id""",
                (job_id,),
            ).fetchone()
            if row:
                self._discard_job_staging(connection, job_id)
                connection.execute(
                    """UPDATE embedding_indexes SET status='failed',
                       last_error='Initial index build was cancelled.',updated_at=NOW()
                       WHERE id=(SELECT embedding_index_id FROM indexing_jobs WHERE id=%s)
                         AND status='building'""", (job_id,),
                )
        return self.get(job_id)

    def claim_next(self, worker_id: str) -> Optional[IndexingJobView]:
        self.ensure_schema()
        with self.connect() as connection:
            providers = self.available_providers() if self.available_providers else None
            row = connection.execute(claimable_job_sql(), (providers, providers)).fetchone()
            if not row:
                return None
            claimed = connection.execute(
                claim_job_sql(), (worker_id, self.lease_seconds, row[0]),
            ).fetchone()
            if not claimed:
                return None
            job = connection.execute(select_jobs_sql("id=%s"), (row[0],)).fetchone()
        return self._to_view(job)

    def renew_lease(self, job_id: str, worker_id: str) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                renew_lease_sql(), (self.lease_seconds, job_id, worker_id),
            ).fetchone()
        return bool(row)

    def update_progress(
        self, job_id: str, worker_id: str, processed: int, chunks: int,
    ) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                """UPDATE indexing_jobs SET processed_messages=%s, stored_chunks=%s,
                   lease_expires_at=NOW()+make_interval(secs=>%s)
                   WHERE id=%s AND status='running' AND worker_id=%s RETURNING id""",
                (processed, chunks, self.lease_seconds, job_id, worker_id),
            ).fetchone()
        return bool(row)

    def prepare_total(self, job_id: str, session_id: str, worker_id: str) -> int:
        with self.connect() as connection:
            job_type = self._owned_job_type(connection, job_id, session_id, worker_id)
            connection.execute("DELETE FROM indexing_job_messages WHERE job_id=%s", (job_id,))
            if job_type == "rebuild":
                # A retry may be older than the currently published generation.
                count = connection.execute(
                    "INSERT INTO indexing_job_messages(job_id,message_id,source_updated_at) "
                    "SELECT %s,external_id,updated_at FROM source_messages", (job_id,),
                ).rowcount
            else:
                count = connection.execute(
                    snapshot_messages_sql(),
                    (session_id, job_id, job_id, job_id, job_id, job_id),
                ).rowcount
            connection.execute(
                """UPDATE indexing_jobs SET total_messages=%s,
                   lease_expires_at=clock_timestamp()+make_interval(secs=>%s) WHERE id=%s""",
                (count, self.lease_seconds, job_id),
            )
        return count

    def fail(self, job_id: str, worker_id: str, error: str) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """UPDATE indexing_jobs SET status='failed', last_error=%s,
                   finished_at=NOW(), worker_id=NULL, lease_expires_at=NULL
                   WHERE id=%s AND status='running' AND worker_id=%s
                   RETURNING embedding_index_id""", (error[:1000], job_id, worker_id),
            ).fetchone()
            if row:
                self._discard_job_staging(connection, job_id)
                connection.execute(
                    """UPDATE embedding_indexes SET status=CASE WHEN status='building'
                       THEN 'failed' ELSE status END,last_error=%s,updated_at=NOW() WHERE id=%s""",
                    (error[:1000], row[0]),
                )

    @staticmethod
    def _owned_job_type(connection, job_id: str, session_id: str, worker_id: str) -> str:
        row = connection.execute(
            """SELECT job_type FROM indexing_jobs WHERE id=%s AND status='running'
               AND session_id=%s AND worker_id=%s FOR UPDATE""", (job_id, session_id, worker_id),
        ).fetchone()
        if not row:
            raise RuntimeError("Indexing job lease is no longer owned by this worker.")
        return row[0]

    @staticmethod
    def _raise_retry_error(connection, job_id: str) -> None:
        row = connection.execute(
            "SELECT status FROM indexing_jobs WHERE id=%s", (job_id,),
        ).fetchone()
        if not row:
            raise ValueError("Indexing job was not found.")
        raise ValueError("Only a completed, failed, or cancelled indexing job can be retried.")

    @staticmethod
    def _discard_job_staging(connection, job_id: str) -> None:
        row = connection.execute("SELECT to_regclass('rag_staged_chunks')").fetchone()
        if row and row[0]:
            connection.execute("DELETE FROM rag_staged_chunks WHERE job_id=%s", (job_id,))
