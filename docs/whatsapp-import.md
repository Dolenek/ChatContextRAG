# WhatsApp export import

Export an individual or group chat from WhatsApp without binary media when
possible. The textual export still contains media placeholders.

1. Open **Sources and imports**, choose **WhatsApp export**, and select a UTF-8
   `.txt` or `.zip` file.
2. Review the detected message, media-placeholder, and system-event counts.
3. If the date is ambiguous, select DMY or MDY.
4. Select an existing WhatsApp conversation for an incremental re-import, or
   enter a name for a new conversation.
5. Choose **Importovat a zaindexovat**.

ZIP files with multiple text entries require a selection. The server checks
the entire export before creating a database session. Keep the application
open until the final counts appear. The progress indicator counts processed
rows, including duplicates. The final result separates new and duplicate rows.
An import can complete without an indexing job when no eligible provider is set.

## Timeouts and retries

The gateway and desktop clients allow 295 seconds for previews. They request
[streaming progress](api.md#whatsapp-import-progress) for imports. Their
295-second timer restarts when the total becomes known or a new committed
count arrives. An unchanged heartbeat keeps proxies active without extending
this timer. A server that only returns JSON must finish within the initial
timeout.

For Nginx, allow a multipart body up to 101 MiB on the two WhatsApp routes.
Disable response buffering on `/api/imports/whatsapp`. Allow sufficient time
for uploads and previews. External proxies can impose shorter deadlines.

A lost connection can leave committed batches in the archive. Retry the same
file with the same destination. If the drawer was reopened after a restart,
select the existing conversation when available. Re-import the complete export
to correct positions of messages with matching timestamps. Changed positions
can require new embeddings.

## Source identity and ordering

The WhatsApp connector imports local UTF-8 `.txt` or `.zip` exports. It supports
the common bracketed iOS and dashed Android formats, Czech and English date
ordering, 12/24-hour time, multiline messages, system events, and textual media
placeholders. The selected text entry is capped at 50 MiB and suspicious ZIP
compression ratios are rejected. Binary media, OCR, and audio transcription are
not processed.

WhatsApp exports do not contain a stable public message ID. The importer derives
a deterministic `waexp:` ID from the selected conversation, raw timestamp,
author, normalized content, and identical-message ordinal. Re-importing the same
export is idempotent. An edited export entry can appear as a new message because
there is no reliable source identity with which to match the edit.

Preview and import run in worker threads. Preview retains counts and five
samples. Import validates the decoded export before creating a session, then
replays it in batches of at most 400. An ordered export needs duplicate counters
only for the current second. Unsorted exports retain counters for earlier times
so non-contiguous duplicates still have distinct IDs. Source order uses UTC
seconds times one billion plus the within-second position. The connector
supplies this position explicitly, including zero. A changed order or timezone
updates existing rows and makes them eligible for reindexing. Identical retries
preserve their update timestamps.

Run `python -m benchmarks.whatsapp --messages 100000` to check the order and
ID digest of a synthetic Czech export. It times the coordinator with a counting
sink and measures peak Python allocations in a separate pass. Payload generation,
database writes, network transfers and embedding generation are excluded.

## Verify the import transport

With Node.js 24 and Python dependencies installed, set `POSTGRES_TEST_DSN`
to a disposable PostgreSQL test database with pgvector available. From the
repository root, run

```sh
python -m benchmarks.whatsapp_gateway --messages 20000 --retry
python -m benchmarks.whatsapp_gateway --messages 1000000
```

Each run opens temporary loopback ports for the HTTP gateway route and FastAPI,
imports synthetic text into a separate schema and removes the schema on exit.
The benchmark uses the desktop HTTP client and a temporary token. It excludes
interactive login, provider calls, background summary workers and indexing.
The million-message run can take several minutes and requires several GiB of
free database storage.

The report includes upload size, milliseconds to first progress, the longest
gap between updates including the final result, total milliseconds and row
counts. Verification checks the expected processed, new and duplicate counts,
distinct positions and per-content occurrence totals. The optional second
upload must report zero new messages.
