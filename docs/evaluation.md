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
proposals on day one compete with seven lower-ranked updates. Two additional
cases reuse one confirmation text on all eight days. One has a vector for the
first occurrence and one has only text. Both check exact message IDs across
time and source boundaries. Run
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

## Stored vector comparison

In the same dedicated benchmark database, run:

```sh
python -m benchmarks.vector_probe --initialize --vectors 100000 --dimensions 384
python -m benchmarks.vector_probe --vectors 100000 --dimensions 384
```

Initialization creates a separate `vectors_<count>_<dimensions>` schema with
one synthetic message per chunk, deterministic clustered half-precision vectors
and the application HNSW index. Omit `--initialize` on both revisions to compare
the same rows and graph. Use a disposable database with enough disk and memory
for the selected dimension. Index construction allows up to 512 MiB of
maintenance memory and uses one worker.

The vector-only probes compare the first eight chunk IDs to exhaustive cosine
ranking globally and in a single conversation. The combined probes search for
a Czech term with matching text and vectors, globally and over eight days in a
single conversation. They check scope and calendar boundaries and report
calendar coverage for the latter. Latency includes a fresh connection per query
and excludes fixture setup, query vector generation and the exact reference
search. The `hnsw` flag reports whether the unfiltered vector plan used the
index. Synthetic cluster recall does not estimate model or answer accuracy.

## Global first and last occurrences

Run `python -m benchmarks.occurrences` after the scale run with at least
10,000 synthetic messages. Repeat with `--index-time` to build the optional
timestamp index concurrently in the benchmark schema. The index remains
installed for later runs. Use a fresh fixture for the unindexed baseline.

Each variant checks exact IDs and chronology flags for a very common word,
a less common word, a rare project and an absent term, in both directions.
The output includes connection setup in p50 and p95 for successful searches.
Compare timeout counts separately. The default is 20 repetitions per case.
