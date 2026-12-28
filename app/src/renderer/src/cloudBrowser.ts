import { useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { CloudProduct, CloudProductPage, CloudSort } from '@shared/types'
import { t } from './i18n.js'

const favoritesKey = 'patchbay.presetFavorites'

export function readStars(): Map<string, CloudProduct> {
  const stars = new Map<string, CloudProduct>()
  try {
    for (const p of JSON.parse(localStorage.getItem(favoritesKey) || '[]')) {
      if (typeof p?.productId === 'string' && typeof p.name === 'string'
          && [p.authorUsername, p.createdAt].every(s => s == null || typeof s === 'string')
          && (!p.tags || (Array.isArray(p.tags) && p.tags.every((s: unknown) => typeof s === 'string')))) {
        stars.set(p.productId, p)
      }
    }
  } catch { /* Corrupt or unavailable storage must not block browsing. */ }
  return stars
}

export function saveStars(stars: Map<string, CloudProduct>): void {
  // Retain searchable metadata only. Device state and grids are resolved live.
  localStorage.setItem(favoritesKey, JSON.stringify([...stars.values()].map(
    ({ productId, name, authorUsername, downloads, createdAt, tags }) =>
      ({ productId, name, authorUsername, downloads, createdAt, tags }))))
}

export function favorites(stars: Map<string, CloudProduct>, query: string, sort: CloudSort): CloudProduct[] {
  const [text, ...tags] = query.toLowerCase().split('#').map(s => s.trim())
  return [...stars.values()].filter(p =>
    (text.startsWith('@') ? p.authorUsername?.toLowerCase() === text.slice(1) : p.name.toLowerCase().includes(text))
    && (!tags.length || p.tags?.some(tag => tags.includes(tag.toLowerCase()))))
    .sort((a, b) => {
      switch (sort) {
        case 'popular': return (b.downloads ?? 0) - (a.downloads ?? 0)
        case 'recent': return (b.createdAt ?? '').localeCompare(a.createdAt ?? '')
        case 'author': return (a.authorUsername ?? '').localeCompare(b.authorUsername ?? '')
        case 'name': return a.name.localeCompare(b.name)
      }
    })
}

type Catalog = { rows: CloudProduct[]; total?: number; loading?: boolean; more?: boolean; error?: string }

export function useCatalog(enabled: boolean, email: string | undefined, query: string, sort: CloudSort,
  tag: string, refresh: number, expired: (message: string) => void) {
  const [catalog, setCatalog] = useState<Catalog>({ rows: [] })
  const next = useRef<() => void>(() => {})
  const signIn = useEffectEvent(expired)
  useLayoutEffect(() => {
    setCatalog({ rows: [], loading: enabled })
    if (!enabled) return
    const seen = new Set<string>()
    let closed = false, loading = false, page = 0
    let buffer: Promise<CloudProductPage> | undefined
    const fetchPage = () => window.patchbay.cloudSearch('presets', query.trim(), page, sort, tag)
      .catch((): CloudProductPage => ({ error: t('cloud.searchFailed') }))
    const load = async () => {
      if (closed || loading) return
      loading = true
      clearTimeout(timer)
      setCatalog(prev => ({ ...prev, loading: true, error: undefined }))
      const result = await (buffer ?? fetchPage())
      buffer = undefined
      if (closed) return
      loading = false
      if ('error' in result) {
        setCatalog(prev => ({ ...prev, loading: false, error: page ? t('cs.moreFailed') : result.error }))
        if (result.signInRequired) signIn(result.error)
        return
      }
      const rows = result.products.filter(p => {
        if (seen.has(p.productId)) return false
        seen.add(p.productId)
        return true
      })
      // A repeated page keeps the viewport at the loading threshold. Wait for a manual retry.
      if (!rows.length && result.hasNext) {
        setCatalog(prev => ({ ...prev, loading: false, error: t('cs.moreFailed') }))
        return
      }
      setCatalog(prev => ({ rows: prev.rows.concat(rows), total: result.total, more: result.hasNext }))
      page++
      // Keep exactly one speculative page, scoped to this search and account.
      if (result.hasNext) timer = setTimeout(() => { buffer = fetchPage() }, 250)
      else next.current = () => {}
    }
    let timer = setTimeout(load, query ? 300 : 0)
    next.current = load
    return () => { closed = true; clearTimeout(timer); next.current = () => {} }
  }, [enabled, email, query, sort, tag, refresh])
  return { ...catalog, next }
}

// Bound the number of grids in the DOM even after scrolling thousands of presets.
export function usePresetWindow(products: CloudProduct[], reset: string, catalog: ReturnType<typeof useCatalog>) {
  const ref = useRef<HTMLDivElement>(null)
  const [range, setRange] = useState({ start: 0, end: 50, height: 50 })
  const { more, loading, error, next } = catalog
  useLayoutEffect(() => { ref.current!.scrollTop = 0 }, [reset])
  useLayoutEffect(() => {
    const list = ref.current!
    const measure = () => {
      const height = parseInt(getComputedStyle(list).getPropertyValue('--preset-height'))
      const first = Math.floor(list.scrollTop / height)
      const last = first + Math.ceil(list.clientHeight / height)
      const start = Math.max(0, Math.floor(first / 10) * 10 - 10)
      const end = Math.ceil(last / 10) * 10 + 10
      setRange(old => old.start === start && old.end === end && old.height === height ? old : { start, end, height })
      if (more && !loading && !error && last >= products.length - 12) next.current()
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(list)
    list.addEventListener('scroll', measure)
    return () => { observer.disconnect(); list.removeEventListener('scroll', measure) }
  }, [reset, products.length, more, loading, error, next])
  const { start, end, height } = range
  const visible = useMemo(() => products.slice(start, end), [products, start, end])
  return { ref, visible, above: start * height, below: Math.max(0, products.length - end) * height }
}
