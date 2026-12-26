"""Inspect representative read plans on the dedicated synthetic archive."""
from benchmarks.archive import connect_benchmark
from backend.hybrid_search_sql import fulltext_parameters, fulltext_sql, neighbor_query
from backend.retrieval_candidates import expanded_text_query

import psycopg


def main():
    with psycopg.connect(connect_benchmark()) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL statement_timeout = '10s'")
        checks = (
            (neighbor_query(), (None, None, "noise-997")),
            (expanded_text_query(fulltext_sql()), (*fulltext_parameters("porada", None), None, None)),
        )
        for query, params in checks:
            for row in connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + query, params):
                print(row[0])


if __name__ == "__main__":
    main()
