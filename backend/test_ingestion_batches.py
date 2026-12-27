"""Transactional raw-batch invariants on isolated PostgreSQL schemas."""
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import psycopg
import pytest

from backend.models import IngestionSessionRequest
from backend.openai_gateway import ExternalIntegrationError
from backend.raw_repository import PostgresRawMessageRepository
from backend.testing_database import isolated_database_dsn
from backend.vector_models import NormalizedMessage

pytestmark = pytest.mark.skipif(
    not os.getenv("POSTGRES_TEST_DSN"), reason="POSTGRES_TEST_DSN is not configured",
)


def message(number, content):
    return NormalizedMessage(
        external_id=str(number), author="Ada", content=content, timestamp=None,
        channel="team", channel_id="team", guild_id="one",
        source_metadata={"nested": ["text with \"quotes\" and \\ backslashes", number]},
    )


def create_session(repository):
    return repository.create_session(IngestionSessionRequest(channel_id="team")).session_id


def counts(dsn):
    with psycopg.connect(dsn) as db:
        return dict(db.execute("SELECT content,occurrence_count FROM message_contents"))


def test_edits_swaps_retries_and_partial_replacement_keep_exact_counts() -> None:
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn)
        session = create_session(raw)
        assert raw.store_messages(session, [
            message(1, "X"), message(1, "A"), message(2, "B"), message(3, "A"),
        ]) == (3, 2)
        assert raw.store_messages(session, [message(1, "B"), message(2, "A")]) == (0, 0)
        assert counts(dsn) == {"A": 2, "B": 1}
        assert raw.store_messages(session, [message(2, "B")]) == (0, 0)
        assert counts(dsn) == {"A": 1, "B": 2}
        assert raw.store_messages(session, [message(3, "C")]) == (0, 1)
        assert counts(dsn) == {"C": 1, "B": 2}
        assert raw.get_session(session).raw_message_count == 3


def test_unchanged_source_rows_still_link_to_new_sessions_without_refresh() -> None:
    with isolated_database_dsn() as dsn:
        invalidate = Mock()
        raw = PostgresRawMessageRepository(dsn)
        session = create_session(raw)
        raw.read_model_store = SimpleNamespace(invalidate_all=invalidate)
        messages = [message(1, "one"), message(2, "one")]
        assert raw.store_messages(session, messages) == (2, 1)
        with psycopg.connect(dsn) as db:
            version = db.execute("SELECT xmin FROM message_contents").fetchone()
        second = create_session(raw)
        assert raw.store_messages(second, messages) == (0, 0)
        assert raw.get_session(second).raw_message_count == 2
        with psycopg.connect(dsn) as db:
            assert db.execute("SELECT xmin FROM message_contents").fetchone() == version
        assert invalidate.call_count == 1
        raw.store_messages(second, [replace(messages[0], author="Bob")])
        assert invalidate.call_count == 2


def test_batch_preserves_mixed_timestamp_formats_and_nested_metadata() -> None:
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn)
        session = create_session(raw)
        messages = [
            message(1, "all"),
            replace(message(2, "all"), timestamp=datetime(2026, 6, 1)),
            replace(message(3, "all"), timestamp=datetime(2026, 6, 1, tzinfo=timezone.utc)),
            replace(message(4, "all"), message_order=2**64 - 1),
        ]
        assert raw.store_messages(session, messages) == (4, 1)
        stored = raw.load_messages_by_ids(["1", "2", "3", "4"])
        assert [m.source_metadata for m in stored] == [m.source_metadata for m in messages]
        assert stored[0].timestamp is None
        assert stored[1].timestamp.year == 2026
        assert stored[2].timestamp == messages[2].timestamp
        assert stored[3].message_order == 2**64 - 1


def test_concurrent_batches_count_shared_text_and_overlapping_ids_once() -> None:
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn)
        sessions = [create_session(raw) for _ in range(4)]
        ready = Barrier(len(sessions))

        def write(index):
            ready.wait(timeout=10)
            numbers = range(index * 25, index * 25 + 50)
            return raw.store_messages(sessions[index], [message(n, "same") for n in numbers])

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(write, range(len(sessions))))
        assert sum(raw_count for raw_count, _ in results) == 125
        assert sum(unique_count for _, unique_count in results) == 1
        assert counts(dsn) == {"same": 125}
        assert all(raw.get_session(key).raw_message_count == 50 for key in sessions)


def test_batch_connection_commits_before_next_read_and_rolls_back_failure(monkeypatch) -> None:
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn)
        session = create_session(raw)
        connect = Mock(wraps=raw._connect)
        monkeypatch.setattr(raw, "_connect", connect)

        def batches():
            yield [message(1, "first")]
            assert counts(dsn) == {"first": 1}
            yield [replace(message(2, "failing"), message_order=10**22)]
            pytest.fail("the writer continued after a failed transaction")

        with pytest.raises(ExternalIntegrationError):
            raw.store_batches(session, batches())
        assert connect.call_count == 1
        assert counts(dsn) == {"first": 1}
        assert raw.get_session(session).raw_message_count == 1
