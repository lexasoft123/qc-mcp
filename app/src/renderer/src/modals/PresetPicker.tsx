import { Dialog } from '../components/Dialog.js'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Badge, Button, ModalActions } from '@singz/ui'
import type { BenchSlot, PresetFolder, PresetRef } from '@shared/types'
import { slotCode } from '../bench.js'
import { cleanError, slotId } from '../derive.js'
import { t, tn } from '../i18n.js'

/**
 * Pick presets to park on the bench.
 *
 * The listing comes from the device's own DIRECTORY. Reading it live costs
 * about twelve seconds of streamed `File` messages, so the bench prefers the
 * on-disk snapshot and only pulls a fresh one when asked — the first run on a
 * machine with no snapshot is the slow one.
 */
export function PresetPicker({
  onClose, onAdd, slots, mini, disabled
}: {
  slots: BenchSlot[]
  mini: boolean
  disabled: boolean
  onClose: () => void
  onAdd: (slots: BenchSlot[]) => void
}): React.JSX.Element {
  const [folders, setFolders] = useState<PresetFolder[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const reading = useRef(false)
  const busy = folders === null && error === null
  const [query, setQuery] = useState('')
  const [picked, setPicked] = useState<BenchSlot[]>([])

  const load = (refresh: boolean): void => {
    if (reading.current) return
    reading.current = true
    setFolders(null)
    setError(null)
    window.patchbay.leveling
      .folders(refresh)
      .then(next => {
        // A refresh can put a different preset in a selected slot.
        setPicked(slots => slots.filter(s => next.some(f =>
          f.key === s.folderKey && f.isFactory === s.isFactory && f.presets.some(p =>
            p.position === s.position && p.cloudId === s.cloudId && p.name === s.name
          )
        )))
        setFolders(next)
      })
      .catch((e: Error) => setError(cleanError(e.message) || t('pick.failed')))
      .finally(() => { reading.current = false })
  }

  useEffect(() => { load(false) }, [])

  const hits = useMemo(() => {
    if (!folders) return []
    const q = query.trim().toLowerCase()
    return folders
      .map((f) => ({
        ...f,
        presets: q
          ? f.presets.filter((p) => [p.name, f.name, slotCode({ ...p, folderKey: f.key, scene: null }, mini)].join(' ').toLowerCase().includes(q))
          : f.presets
      }))
      .filter((f) => f.presets.length > 0)
      .slice(0, q ? 40 : 400)
  }, [folders, query, mini])

  const slotFor = (folder: PresetFolder, p: PresetRef): BenchSlot => ({
    folderKey: folder.key, position: p.position, name: p.name,
    cloudId: p.cloudId, isFactory: folder.isFactory, scene: null
  })

  const existing = new Set(slots.map(slotId))
  const has = (id: string): boolean => picked.some((p) => slotId(p) === id)

  const toggle = (folder: PresetFolder, p: PresetRef): void => {
    const slot = slotFor(folder, p)
    const id = slotId(slot)
    setPicked((cur) => (has(id) ? cur.filter((x) => slotId(x) !== id) : [...cur, slot]))
  }

  return (
    <Dialog onClose={onClose} cardClassName="picker-card" title={t('pick.title')}>
      <p className="fine">{t('pick.intro')}</p>

      <div className="pick-tools">
        <input
          className="pick-search"
          aria-label={t('pick.search')}
          placeholder={t('pick.search')}
          value={query}
          autoFocus
          onChange={(e) => setQuery(e.target.value)}
        />
        <Button size="sm" onClick={() => load(true)} disabled={busy}>
          {busy ? t('pick.reading') : error ? t('cs.retry') : t('pick.reread')}
        </Button>
      </div>

      <div className="pick-list" aria-busy={busy}>
        {busy && <>
          <div className="fine" role="status">{t('pick.readingDir')}</div>
          <div className="pick-grid pick-skeleton" aria-hidden="true">
            {Array.from({ length: 48 }, (_, i) => <span className="pick" key={i} />)}
          </div>
        </>}
        {error && <div className="strip bad" role="alert">{error}</div>}
        {folders && hits.length === 0 && (
          <div className="fine" role="status">{folders.length ? t('pick.noMatch', { q: query }) : t('pick.empty')}</div>
        )}
        {hits.map((f) => (
          <section key={f.key}>
            <h3>
              {f.name}
              {f.isFactory && <Badge className="off">{t('pick.factory')}</Badge>}
            </h3>
            <div className="pick-grid">
              {f.presets.map(p => {
                const slot = slotFor(f, p)
                const id = slotId(slot)
                const added = existing.has(id)
                return (
                  <Button size="sm" key={id} className="pick" disabled={added}
                          active={added || has(id)} title={p.name} onClick={() => toggle(f, p)}>
                    {!f.isDownloads && <span className="mono">{slotCode(slot, mini)}</span>}
                    <span className="pick-name">{p.name}</span>
                    {added && <span>{t('lvl.added')}</span>}
                  </Button>
                )
              })}
            </div>
          </section>
        ))}
      </div>

      <ModalActions>
        <Button onClick={onClose}>{t('pick.cancel')}</Button>
        <Button
          variant="primary"
          disabled={disabled || !folders || picked.length === 0}
          onClick={() => onAdd(picked)}
        >
          {folders && picked.length ? tn('pick.add', picked.length) : t('pick.addNone')}
        </Button>
      </ModalActions>
    </Dialog>
  )
}
