import { useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useId, useState } from 'react'

import { ApiError } from '../../shared/api/errors'
import { PROVIDERS_QUERY_KEY, type ProviderInfo, removeProviderKey, saveProviderKey } from './api'

type Panel = 'none' | 'edit' | 'confirmRemove'

/** Same rules as the API (SaveKeyIn), so an obvious typo needs no round trip. */
function keyProblem(key: string): string | null {
  if (/\s/.test(key)) return "An API key can't contain spaces."
  if (key.length < 8) return 'That looks too short to be an API key.'
  return null
}

export function ProviderCard({ info }: { info: ProviderInfo }) {
  const { provider, display_name: name, connection } = info
  const queryClient = useQueryClient()
  const inputId = useId()
  const headingId = useId()
  const [panel, setPanel] = useState<Panel>('none')
  // The key lives only here, while it is being typed. Requests are plain calls
  // rather than useMutation, which would keep the key in the query library's
  // mutation cache for minutes after the save.
  const [apiKey, setApiKey] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)

  function open(next: Panel) {
    setPanel(next)
    setApiKey('')
    setError(null)
    setDone(null)
  }

  async function run(action: () => Promise<string>, onError: (error: unknown) => string) {
    setPending(true)
    setError(null)
    try {
      const message = await action()
      await queryClient.invalidateQueries({ queryKey: PROVIDERS_QUERY_KEY })
      open('none')
      setDone(message)
    } catch (caught) {
      setError(onError(caught))
    } finally {
      setPending(false)
    }
  }

  const messageOf = (caught: unknown) =>
    caught instanceof ApiError ? caught.message : 'Something went wrong. Please try again.'

  function save(event: FormEvent) {
    event.preventDefault()
    if (pending) return
    const key = apiKey.trim() // pasted keys often carry a newline
    const problem = keyProblem(key)
    if (problem) {
      setError(problem)
      return
    }
    void run(
      async () => {
        const saved = await saveProviderKey(provider, key)
        return saved.replaced ? `${name} key replaced.` : `${name} connected.`
      },
      (caught) => {
        // The server never replaces a working key with one it couldn't verify.
        const kept =
          caught instanceof ApiError &&
          (caught.code === 'provider_key_invalid' || caught.code === 'provider_key_check_failed') &&
          connection?.status === 'active'
        return messageOf(caught) + (kept ? ' Your current key is unchanged and still in use.' : '')
      },
    )
  }

  function remove() {
    void run(
      async () => {
        try {
          await removeProviderKey(provider)
        } catch (caught) {
          // Already gone (e.g. removed in another tab): that's what was asked for.
          if (!(caught instanceof ApiError && caught.code === 'not_connected')) throw caught
        }
        return `${name} key removed.`
      },
      (caught) => messageOf(caught),
    )
  }

  return (
    <article className="card provider-card" aria-labelledby={headingId}>
      <div className="provider-header">
        <h3 id={headingId}>{name}</h3>
        <ConnectionBadge info={info} />
      </div>

      {connection ? (
        <p className="provider-detail">
          {connection.key_hint ? (
            <>
              Key ending <code>{connection.key_hint}</code>
            </>
          ) : (
            'Key saved'
          )}
          <span className="muted">
            {' '}
            · checked{' '}
            {new Date(connection.validated_at).toLocaleDateString(undefined, {
              dateStyle: 'medium',
            })}
          </span>
        </p>
      ) : (
        <p className="provider-detail muted">
          {info.key_required
            ? `Add your own ${name} API key to run its models.`
            : 'Runs without a key. You can add one to try out this page.'}
        </p>
      )}
      {connection?.status === 'invalid' && (
        <p className="error-text">{name} no longer accepts this key. Replace it to run models.</p>
      )}

      {panel === 'none' && (
        <div className="provider-actions">
          <button type="button" className="button" onClick={() => open('edit')}>
            {connection ? 'Replace key' : 'Connect'}
          </button>
          {connection && (
            <button type="button" className="link-button" onClick={() => open('confirmRemove')}>
              Remove
            </button>
          )}
        </div>
      )}

      {panel === 'edit' && (
        <form onSubmit={save} className="key-form" noValidate>
          <label htmlFor={inputId}>{connection ? 'New API key' : 'API key'}</label>
          <input
            id={inputId}
            type="password"
            // Not a login: ask browsers not to save it or fill in a password.
            autoComplete="off"
            spellCheck={false}
            maxLength={512}
            autoFocus
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
          />
          <div className="provider-actions">
            <button type="submit" className="button" disabled={pending || apiKey.trim() === ''}>
              {pending ? 'Checking key…' : 'Check and save'}
            </button>
            <button
              type="button"
              className="link-button"
              disabled={pending}
              onClick={() => open('none')}
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      {panel === 'confirmRemove' && (
        <div className="key-form">
          <p>
            Remove your {name} key?
            {info.key_required && ` You won't be able to run ${name} models until you add one.`}
          </p>
          <div className="provider-actions">
            <button type="button" className="button" disabled={pending} onClick={remove}>
              {pending ? 'Removing…' : 'Remove key'}
            </button>
            <button
              type="button"
              className="link-button"
              disabled={pending}
              onClick={() => open('none')}
            >
              Keep key
            </button>
          </div>
        </div>
      )}

      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      <p role="status" className="done-text">
        {done}
      </p>
    </article>
  )
}

function ConnectionBadge({ info }: { info: ProviderInfo }) {
  if (!info.connection) {
    return <span className="muted">{info.key_required ? 'Not connected' : 'Optional'}</span>
  }
  return info.connection.status === 'active' ? (
    <span className="badge badge-ok">Connected</span>
  ) : (
    <span className="badge badge-bad">Needs a new key</span>
  )
}
