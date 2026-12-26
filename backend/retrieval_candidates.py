"""Batch candidate retrieval and source-scoped expansion with bounded round trips."""
from collections import defaultdict
from dataclasses import replace

from backend.hybrid_search_sql import (
    NEIGHBOR_FIELDS, fulltext_parameters, fulltext_sql, nearby_sql,
    render_context, vector_parameters, vector_search_sql,
)


def windows(interval):
    if not interval or not interval.start_at or not interval.end_at:
        return [interval]
    width = (interval.end_at - interval.start_at) / 8
    return [
        replace(interval, start_at=interval.start_at + width * n,
                end_at=interval.start_at + width * (n + 1))
        for n in range(8)
    ]


def candidates(statement, parameters, interval, score, identity):
    """Reserve a place for each period before global cut-off, then rank by score."""
    ranges = windows(interval)
    if len(ranges) == 1:
        return statement, parameters(interval)
    branches = [
        f"(SELECT r.*, {index} bucket FROM ({statement}) r)"
        for index in range(len(ranges))
    ]
    combined = " UNION ALL ".join(branches)
    # A vector spanning multiple windows can be retrieved more than once.
    query = f"""WITH unique_hits AS (
        SELECT DISTINCT ON ({identity}) * FROM ({combined}) raw
        ORDER BY {identity},bucket
    ), ranked AS (
        SELECT *,row_number() OVER(PARTITION BY bucket ORDER BY {score} DESC,{identity}) AS pos
        FROM unique_hits
    ) SELECT * FROM (SELECT * FROM ranked
        ORDER BY (pos=1) DESC,{score} DESC,{identity} LIMIT 32) chosen
        ORDER BY {score} DESC,{identity}"""
    return query, tuple(value for window in ranges for value in parameters(window))


def expanded_text_query(hits):
    return f"""WITH hits AS MATERIALIZED ({hits}),
        anchors AS MATERIALIZED (
            SELECT h.content_hash,h.rank,m.external_id,m.source_type,m.conversation_id,
                   m.message_order,%s::timestamptz range_start,%s::timestamptz range_end
            FROM hits h
            CROSS JOIN LATERAL (SELECT h.latest_id AS id UNION SELECT h.earliest_id) ids
            JOIN source_messages m ON m.external_id=ids.id)
        SELECT a.content_hash,a.rank,a.external_id,{NEIGHBOR_FIELDS}
        FROM anchors a {nearby_sql()}
        ORDER BY a.rank DESC,a.content_hash,a.external_id,n.message_order,n.external_id"""


def group_contexts(rows):
    by_anchor = defaultdict(list)
    for digest, rank, anchor, *message in rows:
        by_anchor[digest, rank, anchor].append(message)
    groups = {}
    for (digest, rank, anchor), messages in by_anchor.items():
        context = render_context(messages, anchor)
        if not context["content"]:
            continue
        if digest not in groups or len(context["content"]) > len(groups[digest][1]["content"]):
            groups[digest] = (rank, context)
    hits = [(digest, rank) for digest, (rank, _) in groups.items()]
    expanded = [{"hash": digest, "context": groups[digest][1]} for digest, _ in hits]
    return hits, expanded


def search_candidates(connection, query, embedding, scope, interval, index_id, dimensions):
    vectors, args = candidates(
        vector_search_sql(index_id, dimensions),
        lambda window: vector_parameters(embedding, scope, window),
        interval, "similarity", "id",
    )
    vector_rows = connection.execute(vectors, args).fetchall()
    text, args = candidates(
        fulltext_sql(), lambda window: fulltext_parameters(query, scope, window),
        interval, "rank", "content_hash",
    )
    bounds = (interval.start_at, interval.end_at) if interval else (None, None)
    rows = connection.execute(expanded_text_query(text), (*args, *bounds)).fetchall()
    return vector_rows, *group_contexts(rows)
