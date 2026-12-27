import os
import uuid
from contextlib import contextmanager, nullcontext

import psycopg
import pytest
from psycopg import sql

from benchmarks.archive import insert_fixtures, search_case
from benchmarks.scenarios import evaluate, messages, scenarios
from backend.archive_text_search import PostgresArchiveTextSearch
from backend.raw_schema import _message_schema_statements


def test_synthetic_archive_ground_truth_and_metrics():
    cases = list(scenarios())
    archive = {message.external_id: message for message in messages()}
    assert len(set(case.question for case in cases)) >= 60
    for case in cases:
        for key in case.expected:
            assert archive[key].conversation_id == case.scope.conversation_id
            assert archive[key].source_type == case.scope.source_type
            assert not case.author or case.author == archive[key].author
    perfect = evaluate(cases, [case.expected for case in cases])
    assert all(value == 1 for value in perfect.values())
    empty = evaluate(cases, [[] for _ in cases])
    assert empty["recall_at_k"] == empty["mrr"] == empty["complete_multimessage"] == 0
    assert empty["correct_empty"] == 1
    assert evaluate(cases, [["wrong", *case.expected] for case in cases])["mrr"] == .5


@contextmanager
def fixture_search(dsn):
    schema = sql.Identifier("evaluation_" + uuid.uuid4().hex)
    with psycopg.connect(dsn) as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        connection.execute(sql.SQL("SET LOCAL search_path={}").format(schema))
        for statement in _message_schema_statements():
            connection.execute(statement)
        insert_fixtures(connection)
        connection.execute(sql.SQL("SET LOCAL search_path={},public").format(schema))
        yield PostgresArchiveTextSearch(lambda: None, lambda: nullcontext(connection))
        connection.rollback()


@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_DSN"), reason="PostgreSQL required")
def test_czech_archive_retrieval_quality_floor():
    cases = list(scenarios())
    with fixture_search(os.environ["POSTGRES_TEST_DSN"]) as search:
        results = [search_case(search, case) for case in cases]
    scores = evaluate(cases, results)
    assert scores["recall_at_k"] == scores["mrr"] == 1
    assert scores["correct_empty"] == scores["complete_multimessage"] == 1


@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_DSN"), reason="PostgreSQL required")
def test_dense_proposals_do_not_hide_later_decisions():
    from benchmarks.chronology import coverage

    assert coverage(os.environ["POSTGRES_TEST_DSN"]) == 1


@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_DSN"), reason="PostgreSQL required")
def test_folded_search_is_literal_and_author_is_server_filtered():
    with fixture_search(os.environ["POSTGRES_TEST_DSN"]) as search:
        def lookup(term, author=None, mode="folded"):
            return search.search([term], mode, "all", "oldest", 20, author=author).messages

        assert not lookup("sykora", mode="whole_term")
        assert [m.external_id for m in lookup("sykora", "pepa")] == ["case-1-0", "case-1-3"]
        assert not lookup("%") and not lookup("_")
        assert not lookup("sykora", "Mirek")


@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_DSN"), reason="PostgreSQL required")
@pytest.mark.parametrize("with_vector", [False, True])
def test_identical_confirmations_on_different_dates_are_separate_events(with_vector):
    from benchmarks.chronology import repeated_coverage

    assert repeated_coverage(os.environ["POSTGRES_TEST_DSN"], with_vector) == 1
