import { useQuery } from '@tanstack/react-query'

import { listProviders, PROVIDERS_QUERY_KEY } from './api'
import { ProviderCard } from './ProviderCard'

/** Connect, replace and remove provider API keys (FR-02, FR-03). */
export function ProviderKeysPage() {
  const providers = useQuery({
    queryKey: PROVIDERS_QUERY_KEY,
    queryFn: ({ signal }) => listProviders(signal),
  })

  return (
    <section aria-labelledby="keys-heading" className="provider-keys">
      <h2 id="keys-heading">Provider keys</h2>
      <p className="muted">
        Your key is checked with the provider, then stored encrypted. It can't be viewed again, only
        replaced or removed.
      </p>
      {providers.isPending && <p>Loading providers…</p>}
      {providers.error && (
        <p role="alert" className="error-text">
          Couldn't load your providers: {providers.error.message}
        </p>
      )}
      {providers.data?.providers.length === 0 && <p>No providers are enabled on this server.</p>}
      {providers.data?.providers.map((info) => (
        <ProviderCard key={info.provider} info={info} />
      ))}
    </section>
  )
}
