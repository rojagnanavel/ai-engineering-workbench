import { getJson } from '../../shared/api/client'

// Mirrors backend/app/api/executions.py (GET /api/v1/executions/{id}).
export type RunStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
export type ExecutionStatus =
  'queued' | 'running' | 'completed' | 'partially_failed' | 'failed' | 'cancelled'

export interface RunError {
  code: string
  category: string | null
  message: string
  retryable: boolean | null
  retry_after_seconds: number | null
  provider_request_id: string | null
}

export interface Run {
  id: string
  position: number
  model: { id: string; display_name: string; provider: string; provider_model_id: string }
  settings: Record<string, unknown>
  status: RunStatus
  output: string | null
  finish_reason: string | null
  usage: { input_tokens: number | null; output_tokens: number | null }
  timing: {
    time_to_first_token_ms: number | null
    duration_ms: number | null
    started_at: string | null
    completed_at: string | null
  }
  error: RunError | null
}

export interface Execution {
  id: string
  experiment: { id: string; name: string }
  source_execution_id: string | null
  status: ExecutionStatus
  prompt: string
  system_prompt: string | null
  last_event_sequence: number
  created_at: string
  started_at: string | null
  completed_at: string | null
  runs: Run[]
}

export const getExecution = (id: string, signal?: AbortSignal) =>
  getJson<Execution>(`/api/v1/executions/${encodeURIComponent(id)}`, signal ? { signal } : {})

export const TERMINAL_STATUSES: ReadonlySet<ExecutionStatus> = new Set([
  'completed',
  'partially_failed',
  'failed',
  'cancelled',
])
