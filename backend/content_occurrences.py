"""Transactional content accounting for an external-ID-locked message batch."""
from collections import Counter


class ContentOccurrences:
    def __init__(self, messages, hashes, previous) -> None:
        self.contents = {digest: message.content for digest, message in zip(hashes, messages)}
        changes = Counter(hashes)
        changes.subtract(digest for digest, _order in previous.values())
        self.deltas = {digest: count for digest, count in changes.items() if count}
        self.inserted = set()

    def prepare(self, connection) -> int:
        if not self.deltas:
            return 0
        # Always acquire content locks after external IDs, including old content
        # replaced by edits. Separate the lock keys with a different hash seed.
        connection.execute(
            """SELECT pg_advisory_xact_lock(hashtextextended(digest, 1))
               FROM (SELECT unnest(%s::text[]) AS digest ORDER BY digest) ordered""",
            (list(self.deltas),),
        )
        additions = [digest for digest, count in self.deltas.items() if count > 0]
        if additions:
            rows = connection.execute(
                """INSERT INTO message_contents(content_hash,content,occurrence_count)
                   SELECT * FROM unnest(%s::text[],%s::text[],%s::bigint[])
                   ON CONFLICT(content_hash) DO NOTHING RETURNING content_hash""",
                (additions, [self.contents[key] for key in additions],
                 [self.deltas[key] for key in additions]),
            ).fetchall()
            self.inserted = {row[0] for row in rows}
        return len(self.inserted)

    def apply(self, connection) -> None:
        existing = [digest for digest in self.deltas if digest not in self.inserted]
        if not existing:
            return
        connection.execute(
            """UPDATE message_contents c SET occurrence_count=CASE
                 WHEN c.occurrence_count=0 OR c.occurrence_count+d.delta<=0 THEN
                   (SELECT count(*) FROM source_messages m WHERE m.content_hash=c.content_hash)
                 ELSE c.occurrence_count+d.delta END
               FROM unnest(%s::text[],%s::bigint[]) AS d(digest,delta)
               WHERE c.content_hash=d.digest""",
            (existing, [self.deltas[key] for key in existing]),
        )
        removed = [digest for digest, count in self.deltas.items() if count < 0]
        if removed:
            connection.execute(
                """DELETE FROM message_contents c WHERE c.content_hash=ANY(%s)
                   AND NOT EXISTS (SELECT 1 FROM source_messages m
                                   WHERE m.content_hash=c.content_hash)""",
                (removed,),
            )
