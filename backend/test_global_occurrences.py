"""Global first/last occurrence queries must agree with the full ordered join."""
import os
from datetime import datetime, timedelta, timezone

import pytest

from backend.archive_text_search import PostgresArchiveTextSearch
from backend.archive_time import resolve_archive_time_range
from backend.occurrence_index import available
from backend.test_archive_evaluation import fixture_search

DSN = os.getenv("POSTGRES_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="PostgreSQL required")
START = datetime(2026, 2, 1, tzinfo=timezone.utc)


def insert_rows(db):
    db.execute("""INSERT INTO message_contents(content_hash,content,occurrence_count)
        VALUES ('orion','Orion běžný',319),('rare','Orion oprava',1),
               ('undated','Orion bez data',1)""")
    db.execute("""INSERT INTO source_messages
        (external_id,message_order,author,sent_at,source_type,conversation_id,content_hash)
        SELECT 'row-'||n,n,CASE WHEN n %% 2=0 THEN 'Eva' ELSE 'Jan' END,
            %s::timestamptz+(n/3)*interval '1 minute',
            CASE WHEN n %% 3=1 THEN 'whatsapp' ELSE 'discord' END,'room-'||(n %% 5),
            CASE WHEN n=160 THEN 'rare' ELSE 'orion' END
        FROM generate_series(1,320) n""", (START,))
    db.execute("""INSERT INTO source_messages
        (external_id,message_order,author,sent_at,source_type,conversation_id,content_hash)
        VALUES ('missing',1000,'Eva',NULL,'whatsapp','team','undated')""")


def results(search, sort):
    def lookup(term, **filters):
        return search.search([term], "whole_term", "all", sort, 8, **filters)

    return [
        lookup("Orion"), lookup("Orion", author="eva", excluded_message_ids=["row-2", "row-320"]),
        lookup("Orion", maximum_timestamp=START + timedelta(minutes=53)),
        lookup("Orion", time_range=resolve_archive_time_range(START.date(), START.date(), "UTC")),
        lookup("Orion oprava"), lookup("Orion bez data"), lookup("nenalezeno"),
    ]


@pytest.mark.parametrize("sort", ["oldest", "newest"])
def test_indexed_prefix_and_fallback_preserve_first_last_and_undated_flags(sort):
    with fixture_search(DSN) as search, search.connect() as db:
        insert_rows(db)
        assert not available(db)
        baseline = results(search, sort)
        db.execute("CREATE INDEX source_messages_time ON source_messages(sent_at)")
        assert available(db)
        actual = results(search, sort)
        assert actual == baseline
        assert [x.chronology_complete for x in actual] == [
            False, False, True, True, True, False, True,
        ]
        assert [m.external_id for m in actual[4].messages] == ["row-160"]
        assert [m.external_id for m in actual[5].messages] == ["missing"]


def test_common_terms_can_finish_without_falling_back_to_the_full_join(monkeypatch):
    def fail(*_args):
        pytest.fail("A full result in the prefix should not run the full join.")

    with fixture_search(DSN) as search, search.connect() as db:
        insert_rows(db)
        db.execute("CREATE INDEX source_messages_time ON source_messages(sent_at)")
        monkeypatch.setattr(PostgresArchiveTextSearch, "_search_query", fail)
        for sort in ("oldest", "newest"):
            result = search.search(["Orion"], "whole_term", "all", sort, 8)
            assert len(result.messages) == 8 and not result.chronology_complete
