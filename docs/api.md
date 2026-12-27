# Public API

The routes below describe FastAPI's workspace contract. Except for `/health`,
FastAPI requires the `X-Chat-Context-Token` internal token. The web gateway exposes
login, logout, session metadata, runtime capabilities, and `/api/events`.
Browser calls use a session and CSRF token; Electron Remote uses a bearer token.
The gateway exposes an explicit allowlist rather than every FastAPI route:

- Chat, database, indexing-job, ingestion creation/import/finish, and WhatsApp
  import routes use the `/api` prefix.
- Discord bot operations use `/api/discord-bot`; settings use `/api/settings`
  through the gateway's settings coordinator.
- WhatsApp conversation discovery uses `/api/whatsapp/conversations`.
- Session lookup/deferred indexing and synchronization-state routes are internal
  connector operations. Desktop migration accesses them through the bearer-only
  `/api/migrations` contract, not a direct `/api/ingestion` or `/api/integrations` proxy.

- `POST /ingestion/sessions` starts a source-neutral raw ingestion session.
- `POST /messages/import` stores up to 400 normalized source messages. Required
  external IDs must remain nonempty after trimming and content after NFKC and
  whitespace normalization. Invalid messages return `422` before ingestion starts.
  Repeated external IDs keep the latest message in the batch; re-imports update
  that occurrence rather than creating a duplicate.
- `POST /ingestion/sessions/{id}/finish` normally queues per-index jobs and
  returns the compatible first job ID plus all job IDs. Internal migration
  completion may explicitly defer that work.
- `GET /ingestion/sessions/{id}` reports durable session state and
  `POST /ingestion/sessions/{id}/index` explicitly queues deferred jobs.
  Missing sessions return `404` consistently for lookup, import, finish, and
  deferred indexing. Existing sessions in an incompatible state return `409`.
- `GET /ingestion/conversations` lists raw conversations for a source.
- `GET /integrations/sync-states` and `POST /integrations/sync-state` persist
  connector cursors.
- `/integrations/discord-bot` persists the bot model, strict guild permissions,
  answer generation and delivery audit, and paginated history. Its complete
  contract is documented in [Discord bot](discord-bot.md).
- `POST /imports/whatsapp/preview` validates and previews a multipart export.
- `POST /imports/whatsapp` validates a multipart export before writing batches.
  Eligible indexes are queued on success. A storage failure stops the session
  without queuing a partial job. Previously committed batches remain in the
  archive and can be retried with the same conversation ID. Clients can request
  [streaming progress](#whatsapp-import-progress).
- `GET /indexing/jobs?status=active` returns every queued and running job in one
  bounded query. `GET /indexing/jobs/{id}`, retry, cancel, and pending endpoints
  manage individual jobs. Job views include source type plus conversation and
  container labels.
- `GET /chat/scopes` lists stored source conversations with raw message counts
  from the archive projection, including conversations waiting for embeddings.
- `POST /chat` performs source-scoped deterministic, adaptive or deep RAG with an
  optional provider, model, reasoning effort, mode, evidence limit, and
  `session_id`. Adaptive models choose between semantic active-index retrieval
  and direct occurrence search over canonical raw messages inside the server-owned
  scope; the complete tool contract is documented in
  [Chat retrieval and archive tools](chat-retrieval.md).
- `POST /chat/stream` performs the same operation and emits NDJSON tool activity
  and deep-mode `research_progress` before the complete final response. Direct-search activity includes patterns,
  match mode, boolean operator, ordering, result limit, and chronology status.
- `GET /chat/sessions?limit=N` lists recent session summaries.
- `GET /chat/sessions/{id}` returns context, ordered messages, and grounding
  sources. `PATCH` renames and `DELETE` removes one chat. Unknown IDs return
  `404`; continuation with changed context returns `409`.
- `/settings/providers` lists redacted provider metadata and model suggestions.
- `/settings/embedding-indexes` manages independent vector indexes, activation,
  synchronization, rebuild, and deletion.
- `GET` and `PUT /settings/workspace` manage the validated IANA timezone.
- `GET /database/resume-point` remains the local Discord scanner resume endpoint.
- `GET /database/status` combines live database size and jobs with persistent
  projections. `fresh=true` queues active refresh work and returns immediately.
- `POST /database/read-model/refresh` queues an immediate `active` or `all`
  projection refresh without waiting.
- `GET /database/breakdowns/{dimension}?limit=N&offset=N` pages exact raw-message
  counts by conversation or author, or embedding-model counts for the active
  index, with limits from 1 through 200.
- `GET /database/breakdowns` retains the combined counts for compatibility.
- `GET /database/chunks?limit=N&cursor=...` returns active-index chunks with an
  opaque keyset cursor.
- `GET /database/overview` retains the combined offset-paginated response for
  compatibility.
- `DELETE /database` requires `confirmation: "VYMAZAT"`. The optional boolean
  `delete_chat_history` defaults to false. True clears chats and their saved
  evidence in the same transaction as the archive. Bot history remains separate.

The projection tables, invalidation rules, metadata, bootstrap, and failure
recovery are documented in [Persistent UI read model](ui-read-model.md).

`/api/migrations` and its children are bearer-only gateway routes used by
Electron Local. Browser sessions receive `403` even with valid CSRF.
`/internal/migration-exports` requires the internal token and is absent from the
gateway allowlist.

## WhatsApp import progress

`POST /imports/whatsapp` and the gateway route `POST /api/imports/whatsapp`
accept the same multipart fields with or without progress. The default response
is JSON. Send `Accept: application/x-ndjson` to opt in to one JSON record per
line after upload. The preview endpoint always returns JSON. Check HTTP status
first because authentication, file size and form validation can fail before
the stream starts.

- `progress` reports `processed_count` and `total_count`. The latter is null
  until validation succeeds. Samples include duplicates from committed batches
  and can repeat about once per second or skip intermediate counts.
- `final` contains the complete JSON result in `response`. This is the only
  success signal. The processed count alone cannot confirm session completion.
- `error` has a safe `detail` and a code of `invalid_export` or `import_failed`.
  Treat a truncated stream without a terminal record as an unknown outcome.

Disconnection requests a cooperative stop at validation or batch boundaries.
Committed batches remain. Stopped sessions skip automatic indexing. The session
can still complete if disconnection occurs during finalization. Follow the
[retry procedure](whatsapp-import.md#timeouts-and-retries) in either case.
