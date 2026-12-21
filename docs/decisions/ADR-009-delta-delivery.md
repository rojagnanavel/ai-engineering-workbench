# ADR-009 — How streaming deltas reach the API

- **Status:** Accepted (2026-12-20, Phase 0 review decision D1). Refines ADR-004 and amends
  the TDD §7 wording "stream text deltas as transient events".
- **Related requirements:** FR-07, FR-11, reliability NFR (refresh/reconnect)

## Context
The worker calls providers. The API serves SSE. They are **separate processes**,
and there is no Redis (ADR-004). A "transient" delta held in worker memory has
no path to the API process, so token streaming (FR-07) cannot work as the TDD wrote it.

## Options
1. **In-memory transient deltas.** Impossible across processes without a broker.
2. **Postgres `NOTIFY` carrying the delta payload.** Not durable: a client that
   reconnects misses deltas. Payloads are capped at 8000 bytes.
3. **Persist every token as an event row.** Durable, but write amplification is
   extreme (hundreds of rows per run).
4. **Persist coalesced delta events plus `NOTIFY` as a wake-up signal.** Chosen.

## Decision
- The worker buffers deltas per run and flushes one `model_run.delta` event about
  every 100 ms, or when the buffer reaches a size threshold. The event is written to
  `execution_events` in the same short transaction that advances the per-execution
  sequence (ADR-014).
- After commit, the worker sends `NOTIFY execution_events, '<execution_id>'`.
  The notification carries an ID only, never content.
- The API holds **one** shared `LISTEN` connection per process and fans wake-ups
  out to SSE subscribers. Each subscriber then reads `WHERE sequence > last_seen`.
  A periodic poll fallback covers missed notifications.

## Consequences
- **One code path** serves both live streaming and replay after refresh, so the
  replay path can't drift from the live one.
- Tens of rows per run instead of hundreds. Delta rows can be compacted after the
  run completes, since the final output is stored on `model_runs`.
- ~100 ms of added latency per visible update. This is acceptable for a comparison UI.
- Avoids exhausting the SSE connection pool: subscribers don't each hold a DB connection while idle.

## Implementation notes (step 3.4, 2026-12-21)
- `RunExecutor` buffers text and flushes when 100 ms have passed (`DELTA_FLUSH_INTERVAL_SECONDS`)
  or 2,048 characters have built up (`DELTA_FLUSH_MAX_CHARS`), whichever comes first. A timer also
  flushes when the provider goes quiet, so text that arrived just before a pause isn't held back.
- Each flush is one transaction: the `model_run.delta` event plus the `model_runs.output`
  checkpoint. Replaying the deltas reproduces the stored output exactly (tested).
- The timer waits on a task, not `wait_for` on the stream, so a flush never cancels the provider
  stream.
- `NOTIFY` after each commit: added in step 3.6 (below).

## Implementation notes (step 3.6, 2026-12-21)
- **NOTIFY is sent inside the event-writing transaction** (`append_event` calls
  `pg_notify('execution_events', '<execution_id>')`). Postgres delivers it only at commit and
  drops it on rollback, which is exactly "after commit", with no separate after-commit hook.
  Identical notifications within one transaction are merged.
- **Listener:** `ExecutionNotifier` holds one asyncpg connection (outside the pool), with
  per-execution subscriber sets. It reconnects with backoff, sends a `SELECT 1` health check every
  30 s to detect a silently dead connection, and wakes every subscriber after a reconnect, since
  notifications sent while it was disconnected are lost. Startup doesn't wait for the database.
- **Stream** (`GET /api/v1/executions/{id}/events`): subscribe first, then loop: read position,
  read events `> last sent` (500 per batch), send them, and stop once the execution is terminal
  and everything is delivered. Otherwise wait for a wake-up or `SSE_POLL_INTERVAL_SECONDS`.
  - The position is read *before* the events. If it already says terminal, every event, including
    `execution.completed`, is committed.
  - Each read uses its own short session, so no pooled connection is held while waiting (tested).
  - `: keep-alive` comments are sent when idle (`SSE_HEARTBEAT_SECONDS`), the stream closes after
    `SSE_MAX_DURATION_SECONDS`, and `retry: 3000` is sent first.
- **Resume:** `Last-Event-ID` (wins) or `?after=` (`last_event_sequence` from step 3.5). Ownership
  is checked before the response starts, so an unknown or foreign ID is a normal 404.
- **Error payloads** are filtered to the public fields, as in step 3.5.
- **Auth:** `EventSource` can't send an `Authorization` header, so the frontend reads the stream
  with `fetch()` (step 3.7).
- **Tests run against a real uvicorn server**, since httpx's in-process transport buffers whole
  responses.
  - With the fallback poll at 30 s, a live stream still finishes within seconds. With NOTIFY
    removed, that test and the reconnect test time out.
  - Also tested: killing the LISTEN backend (`pg_terminate_backend`) reconnects, and with the
    listener stopped the polling fallback still delivers everything.

## Implementation notes: client (step 3.7, 2026-12-21)
- `followExecutionEvents` (frontend) reads the stream with `fetch()` and a small SSE parser
  (`shared/api/sse.ts`). It reconnects with `Last-Event-ID` and `?after=` set to the last
  delivered sequence, using the server's `retry:` value with exponential backoff (max 15 s). It
  stops at `execution.completed` and gives up on 4xx.
- The page loads `GET /executions/{id}`, then streams after its `last_event_sequence`.
  `applyEvent` ignores any event at or below the loaded sequence, so a replay can never double
  text.
- Checked in the browser against the live stack: reloading mid-stream showed the saved text,
  resumed, and ended identical to the server's stored output.
