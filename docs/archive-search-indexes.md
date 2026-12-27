# Large archive search indexes

## Czech text matching

The API initializes PostgreSQL's trusted pg_trgm extension in the public schema
for typo-tolerant search. If the application role cannot create extensions,
have the database owner install vector and pg_trgm before startup. The supplied
pgvector image includes both extensions.

For large archives run `python -m backend.czech_search` with the application's
`POSTGRES_DSN` in the environment after schema initialization. It builds the
optional expression GIN index concurrently. Allow disk space and time for a
scan of distinct texts. Exact token searches continue to use the regular text
index. Missing trigram indexes can cause broad approximate searches to hit
the statement timeout. Inspect interrupted builds in pg_index. To roll back
the optional index, run `DROP INDEX CONCURRENTLY IF EXISTS message_contents_fuzzy_gin`
outside a transaction. Keep shared extensions installed.

## Global first and last occurrences

To accelerate unscoped searches for common words, run
`python -m backend.occurrence_index` after the API initializes the schema.
Use the same `POSTGRES_DSN` and schema as the API. This command builds
`source_messages_time` on `source_messages(sent_at)` concurrently and checks
that PostgreSQL considers it usable. Run both index commands outside a
transaction and one at a time. The timestamp index requires extra storage and
write work proportional to the message count. Allow space for both the index
and temporary build files. Indexes do not change source or embedding data.

Verify index health and disk usage in the application schema with

```sql
SELECT indexrelid::regclass, indisvalid, indisready,
       pg_size_pretty(pg_relation_size(indexrelid))
FROM pg_index
WHERE indexrelid IN (to_regclass('source_messages_time'),
                     to_regclass('message_contents_fuzzy_gin'));
```

If a concurrent build fails, inspect the index before dropping and retrying.
To remove the chronological index use
`DROP INDEX CONCURRENTLY IF EXISTS source_messages_time` outside a transaction.
The API falls back to the full match query. Drop the timestamp index before
switching to an API without the bounded occurrence lookup. For rare or absent
terms PostgreSQL can otherwise scan the entire archive in timestamp order. See
[retrieval](chat-retrieval.md#adaptive-retrieval) for ordering and
[evaluation](evaluation.md#global-first-and-last-occurrences) for benchmarking.
