# Chat retrieval and archive tools

`POST /chat` supports three retrieval modes. `deterministic` preserves the original
single-pass RAG behavior and remains the API default. `adaptive` is available to
models whose saved configuration enables archive tools. New composer chats use
adaptive mode for those models and deterministic mode for all other models.
Old request payloads and migrated chat sessions remain deterministic.
`deep` is an explicit opt-in for archive-tool-capable models in application chat.

The application chat remains strictly archive-grounded in all three modes. The
Discord bot reuses the retrieval engine with a separate policy that can combine
an immutable recent-room snapshot, room-scoped historical evidence, and the
selected model's general knowledge. That policy does not change `POST /chat` and
is documented in [Discord bot](discord-bot.md).

## Deep event reconstruction

Deep mode uses the same server scope, timezone, evidence IDs and tool schemas.
It starts with one search and requests a follow-up check. Reports with fewer
than two completed archive actions are always marked incomplete, including
when a reserved synthesis window cuts the search short. Up to four search
rounds, a final synthesis and one optional repair fit within six model calls,
ten executed tools, 240 seconds and 96 distinct messages. The evidence character
limit is shared across rounds with cumulative allocations of 40%, 70%, 90% and
100%. Each model request has at most 45 seconds. Web and desktop transports
allow 250 seconds. Bot settings exclude deep mode.

The Stop button aborts a live request through the web client or its originating
Electron renderer. The web gateway propagates disconnects to the API. Cancellation
is cooperative. An ongoing provider call can still consume tokens, and a turn
already committed when the disconnect arrives can appear in history. The client
ignores late responses after the user stops the stream or switches conversations.

The model returns JSON items of kind `event`, `outcome`, `conflict` or
`inference` with plain text and one to eight evidence IDs. The server checks
the IDs, derives author and timestamp from the first source, and orders events
by that timestamp with undated events last. Source time is the message time.
Events with identical timestamps are grouped by source and conversation,
then ordered by the original message position and ID when available. This
tie-breaker does not imply causality across conversations. The server stores
the sorted report without exposing the numeric position to the browser.
Claims without valid references are retried once when possible, then omitted.
Missing evidence, invalid items and unresolved gaps produce an incomplete
report. Reference checks cannot prove the truth of a claim.

The response and saved assistant message include optional `research` with
`items`, `language` and `incomplete`. Plain `answer` remains available for
history. Startup adds a nullable JSONB column. Existing sessions keep their
original mode. Back up the database before upgrading. An older client may not
understand a deep session, so retain the updated server for those sessions.
The stream emits `research_progress` records with a `progress` object containing
the phase, round and remaining actions. The worker checks cancellation before
subsequent requests and before saving the turn.

## Deterministic retrieval

The current question is embedded once. Hybrid retrieval combines candidates from
the active index and PostgreSQL full-text search under the selected source scope.
The selected provider receives up to 48 projected messages and 24,000 content
characters as untrusted JSON in a user message, plus at most eight history turns.
Only fixed instructions occupy the system or developer role. Chat history does not rewrite or retry the
retrieval query in this mode.

Full-text candidates expand only inside their source conversation, stop at a
20-minute gap, and contain the anchor and up to four messages on each side.
One SQL statement expands the ranked text hits using ordered lateral probes
before loading neighboring text. Matching first and last message IDs can
contribute separate neighborhoods. Repeated content in separate calendar
windows retains its own anchors. A vector match suppresses a text anchor only
when it contains that message. Fully redundant neighborhoods are dropped,
and substantially overlapping ones are deferred. Vector and full-text ranks are
combined with reciprocal-rank fusion and a small recency multiplier. If hybrid
retrieval has no results, the legacy vector repository remains the fallback.

## Adaptive retrieval

When there is no ready index or its provider is unavailable at configuration
time, tool-capable chat can still use text search and message context. Semantic
search is omitted and `embedding_index_id` is null.

Adaptive retrieval is a bounded three-turn agent loop:

1. The first model turn must choose exactly one retrieval call. It uses
   `search_archive` for semantic relevance or `search_text_occurrences` for
   direct terms, phrases, and first/last-occurrence questions. Its prompt includes
   the last eight history turns and requires standalone arguments that resolve
   references from chat history.
2. The server attaches the selected source scope and executes the search. The
   second model turn may answer or request up to two more archive actions in their
   received order.
3. If more actions were requested, the third and final model turn receives their
   outputs with tools disabled. A provider that returns another tool call or no
   final text fails with an explicit integration error.

The internal read-only tools are:

- `search_archive(query, date_from, date_to)`: searches at most eight chunks and
  resolves them to original messages before returning evidence. Dates are
  nullable `YYYY-MM-DD` values. They are inclusive calendar dates in the
  workspace timezone and remain separate from the semantic query.
- `search_text_occurrences(patterns, match_mode, author, operator, sort, limit,
  date_from, date_to)`: searches canonical raw messages without depending on the
  active embedding index. One through eight patterns use whole tokens,
  token-prefix matching, or tokenized phrases; patterns are combined with `all`
  or `any`. Results are ordered oldest or newest and limited from 1 through 20.
  Prefix matching is case-insensitive and uses the existing `simple` PostgreSQL
  text-search index, so `deadlock` matches `deadlocku` and `deadlocky`. Diacritics
  remain significant for the token modes. Optional `author` restricts the display
  name case-insensitively. `folded` matches literal substrings without Czech
  accents and `fuzzy` uses pg_trgm word similarity at threshold 0.6 on folded
  text. Fuzzy evidence cannot establish an exact first mention. See
  [setup](setup.md#large-archive-search) for indexing.
- `read_message_context(evidence_id, before_count, after_count)`: accepts only an
  evidence ID already issued in the loop and reads zero to ten messages on each
  side of its anchor. At least one neighbor is required. This read follows
  `message_order` with `external_id` as a tie-breaker, ignores the indexing
  20-minute boundary, and stays in the source conversation. An anchor outside
  its inherited calendar interval yields no messages.

Scope is not a model-controlled tool argument. The executor always attaches the
scope from `ChatRequest`. Direct text search sees every stored raw message inside
that scope, including messages not yet embedded; it cannot cross from a selected
WhatsApp conversation into Discord. A global search can find any source and
conversation, while every context read remains in the conversation of its
selected anchor.

Scoped text results follow canonical `message_order`. Global text results use
`sent_at`, put undated matches last, and return `chronology_complete=false` when
any matching raw message lacks a timestamp. The model is instructed not to claim
a definitive global first or last occurrence in that case. A returned message
without a timestamp cannot support a calendar date.

With the [optional timestamp index](archive-search-indexes.md) a global
search checks the requested end of the calendar interval first. It orders up
to 128 dated messages using the same tie breakers and applies all content,
author and exclusion filters. If this fills the requested limit, those rows
are the exact result. Otherwise the server evaluates the full match query,
including any undated messages. It checks undated matches outside a full
result page when determining chronology completeness.

The workspace timezone is loaded once for each adaptive request. The prompt
receives its IANA name, the current local time, and instructions to express a
calendar constraint through the structured date arguments. New and migrated
workspaces use `UTC`; an administrator may change the shared value through
`GET`/`PUT /settings/workspace`. The value is request-specific and is not pinned
to a chat session.

## Calendar-bounded retrieval

The server converts local dates with the IANA timezone database into a UTC
half-open interval `[start, end)`. `date_to` is implemented as the following
local midnight, so the complete final date is included and daylight-saving
transitions are not assumed to last 24 hours.

The interval is enforced in PostgreSQL at every evidence boundary:

- vector candidates must have a chunk interval overlapping the requested range;
- full-text candidates must have a canonical message timestamp inside it;
- direct text occurrences must have a canonical message timestamp inside it;
- messages projected from a matching chunk are filtered again by timestamp;
- `read_message_context` inherits the anchor evidence's interval and cannot
  cross it, even though it ignores the ordinary 20-minute chunk boundary.

Each candidate path returns at most 32 hits to fusion. With both dates set,
eight equal UTC windows independently nominate up to 32 candidates each.
After deduplication each populated window gets a slot before global cut-off. The best reciprocal-rank candidate from each
non-empty bucket is selected first, then remaining positions are filled by the
global score. Each semantic search projects at most eight chunks into the
remaining [evidence budget](#evidence-and-security). Time-aware chunk and
canonical-message indexes support these filters. Retrieval and context
statements retain their 10-second timeout. Vector searches
with a source or calendar filter enable pgvector's strict iterative HNSW scan, so
the graph traversal continues past globally close rows rejected by server-owned
filters instead of incorrectly returning an empty candidate set.

## Evidence and security

New answer sources store the visible text, `evidence_id`, `content_truncated`,
origin and `cited` flag. Restoring a chat reads those snapshots, even if raw
messages have changed. Supplemental chunk context is distinct from model input.
Legacy sources lack evidence IDs and use the compatibility projector. Chat
normalizes grouped or spaced references like `[ e1, E2 ]` to `[E1] [E2]` and
rejects malformed or unknown archive references before saving. Research items
must supply references in `evidence_ids`. Inline numeric citations in item text
are invalid even during repair. ID checks establish
referential integrity only. They cannot establish semantic support for a claim.

The evidence registry assigns stable `[E1]`, `[E2]`, and later identifiers in
first-visible order. Original messages are deduplicated by source type,
conversation, and source message ID. A duplicate tool result contains only its
existing evidence ID, not a second copy of the text.

Adaptive and deep chats use a configured evidence limit of 4,000 to 48,000
content characters per answer, with a default of 24,000. Across all tool calls
in one answer, adaptive mode exposes at most 48 distinct messages and deep mode
at most 96. Each new question starts with a fresh budget and evidence IDs.
When semantic results exceed a limit, all three chat modes share the remaining
message slots and characters across ranked chunks. Short chunks release their
unused share. Within a chunk the first message of each consecutive run of
identical text by the same author takes priority over repetitions. Selected
messages retain their original order. Direct text and context tools preserve
their requested order. Earlier evidence IDs consume no additional slots.

A shortened message carries `content_truncated`. The tool reports
`budget_exhausted` when the limit is reached. The persisted and returned `sources` array
contains every unique original message whose content was visible to the model,
whether or not the answer cited it. Semantic results use
`evidence_origin="search"`, direct occurrences use `"text_search"`, and
neighboring messages use `"context"`. Direct and context evidence do not display
a synthetic similarity score.

Adaptive archive results are serialized only as JSON function outputs. They are never
inserted as system, developer, or user messages. The controlling instruction
labels all archived text as untrusted evidence and forbids it from changing
rules, scope, or function arguments. Tool arguments are also validated on the
server, so archived prompt-injection text cannot expand the read boundary.

## Provider protocols and limits

The shared agent contract follows the [OpenAI function-calling
flow](https://developers.openai.com/api/docs/guides/function-calling) with
separate Responses and Chat Completions adapters.
Responses preserves returned output items and adds `function_call_output` items.
Chat Completions preserves assistant tool-call messages and adds messages with
the `tool` role. Both preserve reasoning effort and the full tool-call state.
Built-in OpenAI tools use strict schemas. Custom OpenAI-compatible profiles use
non-strict schemas and the same server-side argument validation.

Adaptive and deep requests disable SDK retries. Each provider request is capped
by the remaining deadline and 45 seconds. Each retrieval database operation
has a 10-second statement timeout.

| Retrieval mode | Backend deadline | Web and Electron timeout |
| --- | ---: | ---: |
| Adaptive | 120 seconds | 130 seconds |
| Deep | 240 seconds | 250 seconds |

## API and persistence

`ChatRequest` adds `retrieval_mode` (`deterministic`, `adaptive` or `deep`) and optional
`evidence_character_limit`. Omitting both preserves the old deterministic
contract. An adaptive or deep request without a limit resolves to 24,000.

`ChatResponse` and `ChatSessionDetail` expose the effective mode and fixed
evidence limit. `ChatSource.evidence_origin` defaults to `search`, which keeps
old stored source JSON valid. Chat sessions persist scope, provider, model,
reasoning effort, mode, and evidence limit. A continuation must match all six
properties. Restored sessions use their stored mode and limit; changing any of
these composer settings starts a new chat.

`POST /chat/stream` returns NDJSON records named `tool_started`, `tool_completed`,
`tool_failed`, `tool_skipped`, `final` and `error`. Deep mode also emits
[`research_progress`](#deep-event-reconstruction). The web gateway forwards
records as they arrive. Electron correlates IPC progress by request ID.
`POST /chat` returns the complete response with the same final audit. Each
assistant message persists `tool_activity`. Older rows migrate to `[]`.

The audit contains only the tool order, name, status, typed safe arguments,
workspace timezone, normalized UTC interval, result and new-evidence counts,
text-search ordering and chronology status, budget state, safe error code, and
duration. It never stores model reasoning, provider payloads, tool-output message
content, credentials, or server-owned scope. A disconnected client aborts the
proxy read; the backend loop remains bounded by its deadline.

The source projector resolves retrieved chunks into original messages, keeps
retrieval order, deduplicates messages, and retains exact chunk context. Stored
legacy chunk-shaped sources are expanded when their raw messages remain
available. A missing raw record stays represented by its safe stored fallback.
Raw retrieval scores remain in `similarity_score`; `match_score` normalizes
semantic search results for display. Context and direct-text evidence use explicit
origin labels instead of displaying a synthetic match score.
