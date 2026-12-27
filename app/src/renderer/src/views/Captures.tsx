import { useEffect, useRef, useState } from 'react'
import { Button } from '@singz/ui'
import type { CloudProduct, CloudStatus } from '@shared/types'
import { t } from '../i18n.js'

const words = (label: string | undefined): string | undefined => label?.replaceAll('_', ' ')

function ProductDetails({ product }: { product: CloudProduct }): React.JSX.Element {
  const version = product.version?.replace(/^v/i, '')
  const summary = [product.authorUsername, version && 'V' + version, words(product.deviceType)]
  const facts = [
    [t('cloud.captureVersion'), version ? 'V' + version : undefined],
    [t('cloud.captureInstrument'), words(product.instrumentType)],
    [t('cloud.captureGear'), words(product.deviceType)],
    [t('cloud.captureGain'), product.gainType],
    [t('cloud.captureDate'), product.createdAt?.slice(0, 10)],
    [t('cloud.captureDownloads'), product.downloads],
    [t('cloud.captureTags'), product.tags?.join(', ')],
    [t('cloud.captureId'), product.productId],
    [t('cloud.captureHash'), product.hash],
  ]
  return (
    <details className="cloud-capture" onToggle={(event) => {
      if (event.currentTarget.open) {
        event.currentTarget.scrollIntoView({ block: 'nearest' })
      }
    }}>
      <summary>
        <span className="cloud-capture-name">{product.name}</span>
        <span className="cloud-capture-summary">{summary.filter(Boolean).join(' · ')}</span>
      </summary>
      {product.description && <p className="cloud-capture-description">{product.description}</p>}
      <dl className="cloud-capture-facts">
        {facts.filter(([, value]) => value !== undefined && value !== '').map(([label, value]) => (
          <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
        ))}
      </dl>
    </details>
  )
}

export function Captures({ status, signIn, expired }: {
  status: CloudStatus | null
  signIn: () => void
  expired: (message: string) => void
}): React.JSX.Element {
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const active = useRef(false)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])

  const [results, setResults] = useState<{
    query: string
    page: number
    products: CloudProduct[]
    hasNext: boolean
  } | null>(null)

  async function search(text: string, page: number): Promise<void> {
    if (!text.trim() || loading) return
    setLoading(true)
    setError('')
    try {
      const result = await window.patchbay.cloudSearch('captures', text.trim(), page)
      if ('error' in result) {
        if (result.signInRequired && active.current) expired(result.error)
        else setError(result.error)
        return
      }
      setResults({ query: text.trim(), page, ...result })
    } catch {
      setError(t('cloud.searchFailed'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <section className="view cloud-capture-search" aria-labelledby="cloud-capture-title">
      <h2 id="cloud-capture-title">{t('cloud.captures')}</h2>
      {!status?.authenticated ? <div className="capture-login">
        <p>{t(status ? 'cloud.captureLogin' : 'cloud.checking')}</p>
        {status && <Button variant="primary" onClick={signIn}>{t('cloud.signIn')}</Button>}
      </div> : <>
        <form className="cloud-form cloud-search-form" onSubmit={(event) => {
          event.preventDefault()
          void search(query, 0)
        }}>
          <label className="cloud-search-label" htmlFor="cloud-capture-query">{t('cloud.captureQuery')}</label>
          <input id="cloud-capture-query" type="search" value={query} maxLength={120} required
            placeholder={t('cloud.capturePlaceholder')}
            onChange={(event) => setQuery(event.target.value)} />
          <Button type="submit" variant="primary" disabled={loading || !query.trim()}>{t('cloud.search')}</Button>
        </form>
        {loading && <p className="cloud-message" role="status">{t('cloud.searching')}</p>}
        {error && <p className="cloud-error" role="alert">{error}</p>}
        {!loading && !error && results && (
          <>
            {results.products.length ? (
              <div className="cloud-capture-results" key={results.query + ':' + results.page}>
                {results.products.map((product) => <ProductDetails key={product.productId} product={product} />)}
              </div>
            ) : <p className="cloud-message" role="status">{t('cloud.searchEmpty')}</p>}
            {(results.page > 0 || results.hasNext) && (
              <div className="cloud-capture-pagination">
                <Button size="sm" disabled={!results.page}
                  onClick={() => { void search(results.query, results.page - 1) }}>{t('cloud.previous')}</Button>
                <span>{t('cloud.page', { page: results.page + 1 })}</span>
                <Button size="sm" disabled={!results.hasNext}
                  onClick={() => { void search(results.query, results.page + 1) }}>{t('cloud.next')}</Button>
              </div>
            )}
          </>
        )}
      </>}
    </section>
  )
}
