# Offline archive evaluation

Run `python -m pytest backend/test_archive_evaluation.py` from the checkout.
Set `POSTGRES_TEST_DSN` for the PostgreSQL test. It creates a private schema
inside a transaction and rolls it back. The fixtures in `benchmarks/scenarios.py`
contain invented Czech Discord and WhatsApp conversations about proposals,
corrections, decisions, slang, repeated confirmations and missing information.
The expected message IDs are hand-labelled. Queries use fixed tool arguments,
so model behaviour and the truth of generated answers are outside this metric.

## Scale run

Use an empty dedicated PostgreSQL 16 database with pgvector available and a
database name ending in `_bench`. Install PostgreSQL contrib for pg_trgm. Set `POSTGRES_BENCH_DSN` privately. Run:

```sh
python -m benchmarks.archive --initialize --index-fuzzy --sizes 100000 1000000 5000000
```

Initialization creates the extension and a new `archive_benchmark` schema.
The benchmark keeps its synthetic rows. Omit `--initialize` to repeat the
current size or grow it. Recreate the disposable database to start smaller.
No production credentials, model calls or chat exports are needed.

Each JSON line reports mean Recall@8 and reciprocal rank on positive queries,
the fraction of multi-message cases with every milestone in the first eight,
and the fraction of negative queries that returned no evidence. The text
sample includes connection setup. The hybrid sample exercises full-text context
expansion in the absence of vector candidates with a fixed three-dimensional
query. Query counts exclude pgvector adapter setup. The p50 and p95 are in
milliseconds. Python peak allocations exclude PostgreSQL and native memory.
Compare the same fixture size, host and repeat count. Scale runs are manual.

Use `python -m benchmarks.chronology` with `POSTGRES_TEST_DSN` to measure
the share of eight days represented by eight results when 40 high-scoring
proposals on day one compete with seven lower-ranked updates. Run
`python -m benchmarks.query_plans` against the generated benchmark database
for read-only EXPLAIN ANALYZE with buffer counts. The typo cases explicitly
request fuzzy mode. Author questions use their labelled author filter.

## Original message context

After the scale run, `python -m benchmarks.message_context` reads ten messages
on both sides of the middle synthetic message in its own conversation. Each
sample checks the exact 21 IDs in order. The JSON reports SQL and row fetching
time on fresh connections, excluding connection setup. The execution plan
includes index scan rows and shared buffers. This is the `read_message_context`
tool query, independent of the smaller full-text expansion window.
