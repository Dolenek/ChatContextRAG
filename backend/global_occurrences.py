"""Search a bounded chronological prefix, falling back to all matching rows."""
from backend.occurrence_index import available


def ordering(sort, dated_only=False):
    direction = "ASC" if sort == "oldest" else "DESC"
    nulls = "" if dated_only else " NULLS LAST"
    return (
        f"m.sent_at {direction}{nulls},m.source_type {direction},"
        f"m.conversation_id {direction},m.message_order {direction},"
        f"m.external_id {direction}"
    )


def full_query(columns, conditions, sort):
    # Keep LIMIT above a planner boundary. A rare or absent term must not make
    # PostgreSQL walk the entire timestamp index looking for content matches.
    return f"""SELECT * FROM (
        SELECT {columns} FROM source_messages m {conditions} OFFSET 0
    ) m ORDER BY {ordering(sort)} LIMIT %s"""


def probe(connection, columns, conditions, parameters, sort, limit, interval, cutoff):
    if not available(connection):
        return []
    start = interval.start_at if interval else None
    end = interval.end_at if interval else None
    # Only the time range restricts the ordered scan. Other filters must be
    # evaluated after the bounded limit, so a rare author is cheap to miss.
    query = f"""SELECT {columns} FROM (
        SELECT * FROM source_messages m WHERE m.sent_at IS NOT NULL
          AND (%s::timestamptz IS NULL OR m.sent_at>=%s)
          AND (%s::timestamptz IS NULL OR m.sent_at<%s)
          AND (%s::timestamptz IS NULL OR m.sent_at<%s)
        ORDER BY {ordering(sort, dated_only=True)} LIMIT 128
    ) m {conditions}
    ORDER BY {ordering(sort)} LIMIT %s"""
    args = (start, start, end, end, cutoff, cutoff, *parameters, limit)
    return connection.execute(query, args).fetchall()
