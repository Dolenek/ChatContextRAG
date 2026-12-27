"""Isolate PostgreSQL integration fixtures in a fresh schema per test."""
import os
import uuid
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo


@contextmanager
def isolated_database_dsn():
    test_dsn = os.environ["POSTGRES_TEST_DSN"]
    schema_name = f"fixture_{uuid.uuid4().hex}"
    with psycopg.connect(test_dsn, autocommit=True) as connection:
        connection.execute(f'CREATE SCHEMA "{schema_name}"')
    parameters = conninfo_to_dict(test_dsn)
    parameters["options"] = f"-c search_path={schema_name},public"
    try:
        yield make_conninfo(**parameters)
    finally:
        with psycopg.connect(test_dsn, autocommit=True) as connection:
            connection.execute(f'DROP SCHEMA "{schema_name}" CASCADE')
