import { getJson, postJson } from '../../shared/api/client'

// Mirrors backend/app/api/models.py (GET /api/v1/models).
export interface CatalogueModel {
  id: string
  provider: string
  provider_model_id: string
  display_name: string
  description: string | null
  status: 'active' | 'deprecated' | 'retired'
  context_window: number | null
  max_output_tokens: number | null
  capabilities: { streaming: boolean; system_prompt: boolean }
}

export const listModels = (signal?: AbortSignal) =>
  getJson<{ items: CatalogueModel[] }>('/api/v1/models', signal ? { signal } : {})

// Mirrors backend/app/api/experiments.py (POST /api/v1/experiments).
export interface CreateExperimentRequest {
  name?: string
  prompt: string
  system_prompt?: string
  models: { model_id: string }[]
  run: true
}

export interface SelectionIssue {
  model_id: string | null
  code: string
  field: string | null
  message: string
}

export interface CreateExperimentResponse {
  experiment: { id: string; name: string }
  execution: {
    id: string
    status: string
    runs: { id: string; model_id: string; position: number; status: string }[]
  } | null
  warnings: SelectionIssue[]
}

export const createExperiment = (request: CreateExperimentRequest, idempotencyKey: string) =>
  postJson<CreateExperimentResponse>('/api/v1/experiments', request, {
    headers: { 'Idempotency-Key': idempotencyKey },
  })
