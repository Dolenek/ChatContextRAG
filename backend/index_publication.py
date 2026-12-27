"""Publish chunks and their source versions in the owning job transaction."""


def check_rebuild_coverage(connection, job_id: str, index_id: str) -> None:
    incomplete = connection.execute(
        """SELECT NOT EXISTS (SELECT 1 FROM indexing_job_messages WHERE job_id=%s)
            OR EXISTS (
              SELECT 1 FROM indexing_job_messages target
              WHERE target.job_id=%s AND NOT EXISTS (
                SELECT 1 FROM rag_staged_chunk_messages link
                WHERE link.job_id=target.job_id AND link.embedding_index_id=%s
                  AND link.message_id=target.message_id))""",
        (job_id, job_id, index_id),
    ).fetchone()[0]
    if incomplete:
        raise RuntimeError("Rebuild staging is incomplete. Published chunks were preserved.")


def replace_session_chunks(
    connection, job_id: str, session_id: str,
    embedding_index_id: str, job_type: str,
) -> None:
    if job_type == "rebuild":
        connection.execute(
            "DELETE FROM rag_chunks WHERE embedding_index_id=%s",
            (embedding_index_id,),
        )
    else:
        connection.execute(
            """DELETE FROM rag_chunks WHERE embedding_index_id=%s AND id IN (
             SELECT DISTINCT cm.chunk_id FROM rag_chunk_messages cm
             JOIN indexing_job_messages jm ON jm.message_id=cm.message_id
             WHERE cm.embedding_index_id=%s AND jm.job_id=%s)""",
            (embedding_index_id, embedding_index_id, job_id),
        )
    connection.execute(commit_sql(), (job_id,))
    connection.execute(
        """DELETE FROM rag_chunk_messages WHERE embedding_index_id=%s AND chunk_id IN
           (SELECT id FROM rag_staged_chunks WHERE job_id=%s)""",
        (embedding_index_id, job_id),
    )
    connection.execute(
        """INSERT INTO rag_chunk_messages
           (embedding_index_id,chunk_id,message_id,position,source_updated_at)
           SELECT link.embedding_index_id,link.chunk_id,link.message_id,link.position,
                  target.source_updated_at
           FROM rag_staged_chunk_messages link
           JOIN indexing_job_messages target USING (job_id,message_id)
           WHERE link.job_id=%s""", (job_id,),
    )
    connection.execute("DELETE FROM rag_staged_chunks WHERE job_id=%s", (job_id,))


def commit_sql() -> str:
    return """INSERT INTO rag_chunks
        (embedding_index_id,id,content,authors,source_message_ids,channel,started_at,ended_at,
         embedding_model,embedding,metadata)
        SELECT embedding_index_id,id,content,authors,source_message_ids,channel,started_at,ended_at,
               embedding_model,embedding,metadata
        FROM rag_staged_chunks WHERE job_id=%s
        ON CONFLICT(embedding_index_id,id) DO UPDATE SET content=EXCLUDED.content,
          authors=EXCLUDED.authors, source_message_ids=EXCLUDED.source_message_ids,
          channel=EXCLUDED.channel, started_at=EXCLUDED.started_at,
          ended_at=EXCLUDED.ended_at, embedding_model=EXCLUDED.embedding_model,
          embedding=EXCLUDED.embedding, metadata=EXCLUDED.metadata, updated_at=NOW()"""
