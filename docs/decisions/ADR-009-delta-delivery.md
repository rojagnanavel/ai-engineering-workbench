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
- `NOTIFY` after each commit is still to come, with the SSE endpoint in step 3.6.
