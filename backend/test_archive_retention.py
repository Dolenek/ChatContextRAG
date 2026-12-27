import pytest
from pydantic import ValidationError

from backend.models import ClearDatabaseRequest


def test_history_deletion_is_a_strict_opt_in():
    assert not ClearDatabaseRequest(confirmation="VYMAZAT").delete_chat_history
    assert ClearDatabaseRequest(confirmation="VYMAZAT", delete_chat_history=True).delete_chat_history
    with pytest.raises(ValidationError):
        ClearDatabaseRequest(confirmation="VYMAZAT", delete_chat_history="true")


def test_archive_clear_preserves_or_deletes_chat_history_atomically():
    import os
    from contextlib import nullcontext

    import psycopg
    from backend.raw_archive_reset import RawArchiveResetter
    from backend.raw_schema import chat_session_schema_statements

    if not os.getenv("POSTGRES_TEST_DSN"):
        pytest.skip("PostgreSQL required")
    with psycopg.connect(os.environ["POSTGRES_TEST_DSN"]) as connection:
        connection.execute("CREATE TEMP TABLE archive_fixture (id int)")
        connection.execute("SET LOCAL search_path=pg_temp")
        for statement in chat_session_schema_statements():
            connection.execute(statement)
        connection.execute("INSERT INTO chat_sessions(id,title) VALUES ('s','saved')")
        connection.execute("INSERT INTO chat_session_messages(session_id,position,role,content)"
                           " VALUES ('s',1,'assistant','[E1]')")
        connection.execute("CREATE TEMP TABLE conversation_chunks(id int)")
        connection.execute("INSERT INTO conversation_chunks VALUES (1)")
        connection.execute("CREATE TEMP TABLE embedding_indexes(status text,last_error text,updated_at timestamptz)")
        for table in RawArchiveResetter._truncate_sql().split("TRUNCATE ")[1].split(" CASCADE")[0].split(","):
            connection.execute(psycopg.sql.SQL("CREATE TEMP TABLE {}(id int)").format(
                psycopg.sql.Identifier(table.strip())))
        reset = RawArchiveResetter(lambda: None, lambda: nullcontext(connection), None)
        assert reset.delete_all(include_legacy=True) == (1, 0)
        assert connection.execute("SELECT content FROM chat_session_messages").fetchone() == ("[E1]",)
        reset.delete_all(delete_chat_history=True)
        assert not connection.execute("SELECT * FROM chat_session_messages").fetchall()
        assert not connection.execute("SELECT * FROM chat_sessions").fetchall()
        connection.rollback()
