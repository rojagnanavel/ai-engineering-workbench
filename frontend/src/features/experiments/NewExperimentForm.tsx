import { useMutation, useQuery } from '@tanstack/react-query'
import { type FormEvent, useRef, useState } from 'react'

import { ApiError } from '../../shared/api/errors'
import {
  createExperiment,
  type CreateExperimentRequest,
  listModels,
  type SelectionIssue,
} from './api'

interface Props {
  onStarted: (executionId: string) => void
  /** Shown when a run is refused because a provider key is missing or rejected. */
  onOpenKeys: () => void
}

const KEY_ISSUES = new Set(['provider_not_connected', 'provider_key_invalid'])

export function NewExperimentForm({ onStarted, onOpenKeys }: Props) {
  const models = useQuery({ queryKey: ['models'], queryFn: ({ signal }) => listModels(signal) })
  const [prompt, setPrompt] = useState('')
  const [systemPrompt, setSystemPrompt] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  // Reused while the same request is retried (e.g. after a timeout whose
  // request actually reached the server), so a retry can't start a second
  // execution. A changed request gets a new key (ADR-010).
  const attempt = useRef<{ body: string; key: string } | null>(null)

  const start = useMutation({
    mutationFn: ({ request, key }: { request: CreateExperimentRequest; key: string }) =>
      createExperiment(request, key),
    onSuccess: (response) => {
      attempt.current = null
      if (response.execution) onStarted(response.execution.id)
    },
  })

  const issues: SelectionIssue[] =
    start.error instanceof ApiError && Array.isArray(start.error.details)
      ? (start.error.details as SelectionIssue[])
      : []
  const nameOf = (id: string | null) =>
    models.data?.items.find((m) => m.id === id)?.display_name ?? 'Request'

  function toggle(id: string) {
    setSelected((current) =>
      current.includes(id) ? current.filter((x) => x !== id) : [...current, id],
    )
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    if (start.isPending) return
    const request: CreateExperimentRequest = {
      prompt,
      ...(systemPrompt.trim() ? { system_prompt: systemPrompt } : {}),
      // Keep the catalogue's order, so columns appear in a stable order.
      models: (models.data?.items ?? [])
        .filter((m) => selected.includes(m.id))
        .map((m) => ({ model_id: m.id })),
      run: true,
    }
    const body = JSON.stringify(request)
    if (attempt.current?.body !== body) attempt.current = { body, key: crypto.randomUUID() }
    start.mutate({ request, key: attempt.current.key })
  }

  const canSubmit = prompt.trim() !== '' && selected.length > 0 && !start.isPending

  return (
    <form className="card experiment-form" onSubmit={submit} aria-labelledby="form-heading">
      <h2 id="form-heading">New experiment</h2>

      <label htmlFor="prompt">Prompt</label>
      <textarea
        id="prompt"
        rows={4}
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        placeholder="Ask something to compare across models"
      />

      <label htmlFor="system-prompt">
        System prompt <span className="muted">(optional)</span>
      </label>
      <textarea
        id="system-prompt"
        rows={2}
        value={systemPrompt}
        onChange={(e) => setSystemPrompt(e.target.value)}
      />

      <fieldset>
        <legend>Models</legend>
        {models.isPending && <p>Loading models…</p>}
        {models.error && (
          <p role="alert" className="error-text">
            Couldn't load models: {models.error.message}
          </p>
        )}
        {models.data?.items.length === 0 && <p>No models are available.</p>}
        <div className="model-options">
          {models.data?.items.map((model) => (
            <label key={model.id} className="model-option">
              <input
                type="checkbox"
                checked={selected.includes(model.id)}
                onChange={() => toggle(model.id)}
              />
              <span>
                <strong>{model.display_name}</strong>
                {model.status === 'deprecated' && <span className="muted"> · deprecated</span>}
                {model.description && (
                  <span className="model-description">{model.description}</span>
                )}
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      {start.error && (
        <div role="alert" className="error-text">
          <p>{start.error.message}</p>
          {issues.length > 0 && (
            <ul>
              {issues.map((issue, i) => (
                <li key={i}>
                  {issue.model_id ? `${nameOf(issue.model_id)}: ` : ''}
                  {issue.message}
                </li>
              ))}
            </ul>
          )}
          {issues.some((issue) => KEY_ISSUES.has(issue.code)) && (
            <button type="button" className="link-button" onClick={onOpenKeys}>
              Open provider keys
            </button>
          )}
        </div>
      )}

      <button type="submit" disabled={!canSubmit}>
        {start.isPending ? 'Starting…' : 'Run'}
      </button>
    </form>
  )
}
