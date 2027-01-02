import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Button, Chip, StatusDot } from '@singz/ui'
import { safeTrim, type Reading } from '../bench.js'
import { t } from '../i18n.js'

const STEP_DB = 0.5

const fmt = (v: number | null | undefined, digits = 1): string =>
  v === null || v === undefined ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(digits)}`

/**
 * The proposal, as a thing you can argue with.
 *
 * Deliberately NOT `<input type="number">`: the browser renders those in the
 * viewer's locale, so a decimal comma turned up in a table where every other
 * number — LUFS, true peak, the target — is written with a point, and in that
 * locale typing a point is then refused. A text field parsed here shows one
 * kind of number and accepts both.
 */
function Proposal({ db, edited, disabled, onChange, onNudge, onReset }: {
  db: number | null | undefined
  edited: boolean
  disabled: boolean
  /** An absolute value — what was typed. */
  onChange: (db: number) => void
  /**
   * A RELATIVE step. The buttons cannot send an absolute one: `db` is a prop,
   * so two clicks in the same tick both compute from the value before either of
   * them, and one of the two is silently lost. Sending the step and letting the
   * owner apply it to whatever it currently holds is the only version that
   * survives somebody leaning on the button.
   */
  onNudge: (by: number) => void
  onReset: () => void
}): React.JSX.Element {
  const [draft, setDraft] = useState<string | null>(null)
  const nudge = (by: number): void => {
    setDraft(null)
    onNudge(by)
  }
  const commit = (text: string): void => {
    const v = Number(text.trim().replace(',', '.').replace('−', '-'))
    setDraft(null)
    if (text.trim() && Number.isFinite(v)) onChange(Math.round(v * 10) / 10)
  }
  // No early return to a different node: an unmeasured row draws the same
  // field, disabled, so the column cannot change shape as results arrive.
  const empty = db === null || db === undefined
  return (
    <span className={`prop${edited ? ' edited' : ''}${empty ? ' muted' : ''}`}>
      <Chip className="nudge" disabled={disabled || empty}
              onClick={() => nudge(-STEP_DB)} aria-label={t('rep.quieter')}>−</Chip>
      <input
        type="text" inputMode="decimal" spellCheck={false} disabled={disabled || empty}
        value={empty ? '—' : draft ?? db.toFixed(1)}
        aria-label={t('rep.propAria')}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={(e) => commit(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { commit((e.target as HTMLInputElement).value); return }
          if (e.key === 'Escape') { setDraft(null); return }
          // arrows nudge, the way a fader does
          if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
            e.preventDefault()
            nudge(e.key === 'ArrowUp' ? STEP_DB : -STEP_DB)
          }
        }}
      />
      <Chip className="nudge" disabled={disabled || empty}
              onClick={() => nudge(STEP_DB)} aria-label={t('rep.louder')}>+</Chip>
      {/* always mounted: only visible once the value differs from the measurement */}
      <Chip className="undo" disabled={disabled} onClick={onReset}
              title={t('rep.resetHint')} style={{ visibility: edited ? 'visible' : 'hidden' }}>↺</Chip>
    </span>
  )
}

export interface BenchItem {
  id: string
  code: string
  name: string
  subtitle: string
  active: boolean
  conflict?: boolean
  selected: boolean
  pending: boolean
  saved: boolean
  reading?: Reading
  proposal?: number
}

function tick(label: string, checked: boolean, disabled: boolean, toggle: () => void, mixed = false) {
  return <Chip className="selbox" active={checked} aria-label={label}
               disabled={disabled} onClick={toggle}>
    {mixed ? '−' : checked ? '✓' : ''}
  </Chip>
}

const percent = (db: number) => Math.min(100, Math.max(0, (db + 32) / 22 * 100)) + '%'

export function BenchTable({
  items, manual, scenes, locked, loading, staged, target, editor, empty, onSelect, onEdit, onRemove, onLoad, onRetry
}: {
  items: BenchItem[]
  manual: boolean
  scenes: boolean
  staged: boolean
  locked: boolean
  loading: boolean
  target: number
  editor: ReactNode
  empty: ReactNode
  onSelect: (ids: string[]) => void
  onEdit: (id: string, db?: number, relative?: boolean) => void
  onRemove: (index: number) => void
  onLoad: (index: number) => void
  onRetry: (id: string) => void
}): React.JSX.Element {
  const body = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const scroller = body.current
    if (!scroller) return
    // Resizing can hide a live editor on a different row from the loaded preset.
    // Scroll only the table, leaving room for the sticky labels and focus ring.
    const observer = new ResizeObserver(() => {
      const focused = document.activeElement
      if (!focused || focused === scroller || !scroller.contains(focused)) return
      const box = focused.getBoundingClientRect()
      const viewport = scroller.getBoundingClientRect()
      const top = scroller.querySelector('.bt-colhead')?.getBoundingClientRect().bottom ?? viewport.top
      const ring = 5 // 2px outline, 2px offset and fractional scroll rounding
      const dy = Math.min(0, box.top - ring - top) ||
        Math.max(0, box.bottom + ring - viewport.top - scroller.clientHeight)
      const dx = Math.min(0, box.left - ring - viewport.left) ||
        Math.max(0, box.right + ring - viewport.left - scroller.clientWidth)
      if (dx || dy) scroller.scrollBy(dx, dy)
    })
    observer.observe(scroller)
    return () => observer.disconnect()
  }, [])

  const active = items.find(i => i.pending)?.id ?? items.find(i => i.active)?.id
  useLayoutEffect(() => {
    const pane = body.current
    if (!pane || pane.contains(document.activeElement)) return
    const row = pane.querySelector('.bt-row.now') ?? pane.querySelector('.bt-row.on')
    const bounds = pane.getBoundingClientRect()
    const top = pane.querySelector('.bt-colhead')?.getBoundingClientRect().bottom ?? bounds.top
    const box = row?.getBoundingClientRect()
    if (box && (box.bottom > bounds.bottom || box.top < top)) {
      // Following the device must only scroll the list, never the surrounding view.
      pane.scrollBy(0, box.top - top - 4)
    }
  }, [active, manual, scenes])

  const selectable = items.filter(i => !i.conflict)
  const ids = selectable.filter(i => i.selected).map(i => i.id)
  const all = ids.length === selectable.length && !!ids.length
  return (
    <div className={`bt-work${manual ? ' manual' : ''}${scenes ? ' scenes' : ''}`}>
      <div className="bt-body" ref={body}>
        {!items.length ? empty : <>
          {!manual && <div className="bt-cols bt-colhead">
            {tick(t('lvl.includeAll'), all, locked || !selectable.length,
              () => onSelect(all ? [] : selectable.map(i => i.id)), !all && !!ids.length)}
            <span>{scenes ? t('lvl.sceneCol') : t('lvl.presetCol')}</span>
            <span className="num"><span>{t('lvl.measured')} </span>LUFS</span>
            <span className="num"><span>{t('lvl.peak')} </span>dBTP</span>
            <span className="bt-trim">{t('lvl.trim')} dB</span>
            <span className="num">{items.some(i => i.reading?.verified) ? t('lvl.result') : t('lvl.est')} <span>LUFS</span></span>
          </div>}
          {items.map((item, index) => {
            const { id, name, reading: r, selected, conflict, pending, proposal } = item
            const measured = r?.before ?? r?.measured
            const db = r?.applied ?? (r && !r.verified ? safeTrim(r, proposal) : undefined)
            const limited = r?.true_peak != null && db != null && db + r.true_peak > -1.1
            const result = measured == null ? null : r?.verified ? r.measured : db == null ? null : measured + db
            const note = r?.verified ? t('lvl.verified') : r?.applied != null
              ? item.saved ? t('rep.saved') : t('lvl.unsaved') : limited ? t('lvl.limit') : ''
            const subtitle = conflict ? t('lvl.changed') : pending ? t('lvl.drawer.loading')
              : item.active ? t('lvl.live') : item.subtitle
            return (
              <div key={id} className={`bt-cols bt-row${item.active ? ' on' : ''}${pending ? ' now' : ''}`}
                   aria-busy={pending || loading}>
                {!manual && tick(t('rep.include', { name }), selected, locked || !!conflict,
                  () => onSelect(selected ? ids.filter(k => k !== id) : [...ids, id]))}
                <div className="bt-name">
                  {item.code && <b className="bt-code">{item.code}</b>}
                  <div>
                    <strong title={name}>{name}</strong>
                    <small title={r?.error || subtitle} className={r?.error || conflict ? 'warn' : ''}>
                      {item.active && !r?.error && <StatusDot tone="ok" />}{r?.error || subtitle}
                    </small>
                  </div>
                </div>
                {manual ? (
                  <span>{!item.active && !conflict &&
                    <Button size="sm" disabled={locked || loading} onClick={() => onLoad(index)}
                            aria-label={t('lvl.loadName', { name })}>{t('lvl.load')}</Button>}</span>
                ) : <>
                  <span className="bt-measure num">
                    {pending || loading && measured == null ? <i className="bt-placeholder" /> : measured == null ? '—' :
                      <><span className="bt-bar" aria-hidden>
                        <i style={{ width: percent(measured), background: measured > target ? 'var(--sz-accent)' : 'var(--sz-success)' }} />
                        <b style={{ left: percent(target) }} />
                      </span>{measured.toFixed(1)}</>}
                  </span>
                  <span className="num">{r?.true_peak?.toFixed(1) ?? '—'}</span>
                  {r?.error && r.applied == null ?
                    <Button size="sm" className="bt-retry" disabled={locked || loading} onClick={() => onRetry(id)}>{t('cs.retry')}</Button>
                    : db == null || !selected || r?.applied != null || r?.verified ?
                      <span className="bt-trim num">{fmt(db)}</span> :
                      <Proposal db={db} edited={proposal != null} disabled={locked || loading}
                                onChange={v => onEdit(id, v)} onNudge={v => onEdit(id, v, true)}
                                onReset={() => onEdit(id)} />}
                  <span className="num">{result?.toFixed(1) ?? '—'}
                    {note && <small className={item.saved || r?.verified ? 'ok' : ''}>{note}</small>}
                  </span>
                </>}
                {!scenes && <Button size="sm" className="bt-remove" disabled={locked || staged}
                    aria-label={t('lvl.remove', { name })} title={t('lvl.remove', { name })}
                    onClick={() => onRemove(index)}><span aria-hidden>⊖</span> {t('lvl.removeShort')}</Button>}
              </div>
            )
          })}
        </>}
      </div>
      {manual && editor}
    </div>
  )
}
