"""Optional index for probing the time-ordered edges of a large archive."""
import os

import psycopg


def available(connection) -> bool:
    row = connection.execute("""SELECT EXISTS(
        SELECT 1 FROM pg_index
        WHERE indexrelid=to_regclass('source_messages_time')
          AND indrelid=to_regclass('source_messages') AND indisvalid AND indisready
    )""").fetchone()
    return bool(row and row[0])


def install(connection):
    connection.execute("""CREATE INDEX CONCURRENTLY IF NOT EXISTS source_messages_time
                          ON source_messages(sent_at)""")
    if not available(connection):
        raise RuntimeError("The occurrence index is invalid. Inspect it before retrying.")


if __name__ == "__main__":
    with psycopg.connect(os.environ["POSTGRES_DSN"], autocommit=True) as connection:
        install(connection)
