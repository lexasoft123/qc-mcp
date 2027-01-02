import { useState } from 'react'
import { Button, Chip } from '@singz/ui'
import type { AutoResult, AutoStep, Measurement, PresetState } from '@shared/types'
import { t } from '../i18n.js'
import { Knob } from './Knob.js'

const SCENES = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
const MIN_DB = -40
const MAX_DB = 12

const show = (db: number): string => `${db > 0 ? '+' : ''}${db.toFixed(1)}`
const fmt = (v: number | null | undefined): string =>
  v === null || v === undefined ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(1)}`

export function RowDrawer({
  preset, level, busy, onLevel, onCommit, onTrim, onScene, tools
}: {
  preset: PresetState
  level: number
  busy: boolean
  onLevel: (db: number, commit: boolean) => void
  onCommit: (db: number) => void
  onTrim: (row: number, delta: number) => void
  onScene: (index: number) => void
  tools: {
    target: number
    step: AutoStep | null
    ready: boolean
    hasRiff: boolean
    onBusy: (busy: boolean) => void
    onTrimmed: () => Promise<void>
  }
}): React.JSX.Element {
  const lanes = preset.lanes.filter(l => l.physical)
  const linked = t('lvl.linked')
  const steps = (out: string, value: number, change: (delta: number) => void, off: boolean) =>
    <span className="drw-steps">
      <Chip disabled={off || busy || value <= MIN_DB} onClick={() => change(-0.5)}
            aria-label={t('lvl.down', { out })}>−</Chip>
      <b>{off ? '—' : show(value)}</b>
      <Chip disabled={off || busy || value >= MAX_DB} onClick={() => change(0.5)}
            aria-label={t('lvl.up', { out })}>+</Chip>
    </span>
  return (
    <div className="drw">
      <div className="drw-heading"><strong>{preset.name}</strong><span>{t('lvl.drawer.byEar')}</span></div>
      <div className="drw-scenes">
        {SCENES.map((s, i) => {
          const label = preset.sceneLabels?.[i]
          return <Chip key={s} active={preset.scene === i} disabled={busy}
                  aria-label={label ? s + ' ' + label : t('lvl.scene', { s })} title={label || t('lvl.scene', { s })} onClick={() => onScene(i)}>
            {s}{label && <span>{label}</span>}
          </Chip>
        })}
      </div>
      <div className="drw-link">
        <Knob db={level} min={MIN_DB} max={MAX_DB} size={52} disabled={!lanes.length || busy}
          onChange={v => onLevel(v, false)} onCommit={onCommit} label={linked} />
        <div><strong>{linked} · dB</strong><small>{t('lvl.linkHint', { n: lanes.length })}</small></div>
        {steps(linked, level, delta => onCommit(level + delta), !lanes.length)}
      </div>
      {preset.lanes.map(l => {
        const label = t('lvl.lane', { n: l.row + 1, out: l.out })
        return <div key={l.row} className="drw-lane">
          <span>{label}{!l.active && ' · ' + t('lvl.silent')}</span>
          {steps(label, l.db, delta => onTrim(l.row, delta), !l.active)}
        </div>
      })}
      <PresetTools {...tools} />
    </div>
  )
}

function PresetTools({ target, step, ready, hasRiff, onBusy, onTrimmed }: {
  target: number
  step: AutoStep | null
  ready: boolean
  hasRiff: boolean
  onBusy: (busy: boolean) => void
  onTrimmed: () => Promise<void>
}): React.JSX.Element {
  const [reading, setReading] = useState<Measurement | null>(null)
  const [result, setResult] = useState<AutoResult | null>(null)
  const [busy, setBusy] = useState<'measure' | 'auto' | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const measure = async (): Promise<void> => {
    onBusy(true)
    setBusy('measure'); setErr(null); setResult(null)
    try {
      const m = await window.patchbay.leveling.measure()
      setReading(m)
      if (m.error) setErr(m.error)
    } catch (e) { setErr((e as Error).message) } finally { setBusy(null); onBusy(false) }
  }
  const run = async (dryRun: boolean): Promise<void> => {
    onBusy(true)
    setBusy('auto'); setErr(null); setReading(null)
    try {
      const r = await window.patchbay.leveling.autolevel({ target, dryRun })
      setResult(r)
      if (r.error) setErr(r.error)
      if (r.written) await onTrimmed()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(null); onBusy(false) }
  }

  const running = busy === 'auto'
  const shown = running ? step : result?.iterations.at(-1) ?? null

  // One line, always present, whatever it has to say.
  const line = ((): string => {
    if (err) return err
    if (reading && !reading.error) {
      return [
        `${fmt(reading.lufs_integrated)} LUFS`,
        t('lvl.tools.truePeak', { db: fmt(reading.true_peak_dbtp) }),
        t('lvl.tools.needs', { db: fmt(target - (reading.lufs_integrated ?? 0)) })
      ].join(' · ')
    }
    if (shown) {
      const parts = [
        t('lvl.tools.pass', { n: String(shown.n) }),
        `${fmt(shown.measured)} LUFS`,
        t('lvl.tools.offBy', { db: fmt(shown.delta_db) })
      ]
      if (shown.wrote_db !== null) parts.push(t('lvl.tools.trim', { db: fmt(shown.wrote_db) }))
      if (shown.limited_by === 'true_peak') parts.push(t('lvl.tools.held', { db: fmt(shown.backed_off_to_db) }))
      if (result && !running) {
        parts.push(result.suggested_db !== undefined
          ? t('lvl.tools.suggestion')
          : result.converged
            ? t('lvl.tools.landed', { db: Math.abs(result.final_delta_db ?? 0).toFixed(1) })
            : t('lvl.tools.notSettled', { db: fmt(result.final_delta_db) }))
      }
      return parts.join(' · ')
    }
    return hasRiff ? '' : t('lvl.tools.needRiff')
  })()

  return (
    <div className="drw-row drw-tools">
      <Button size="sm" disabled={busy !== null || !ready} onClick={() => void measure()}>
        {busy === 'measure' ? t('msd.measuring') : t('msd.measure')}
      </Button>
      <Button size="sm" disabled={busy !== null || !ready} onClick={() => void run(true)}>
        {t('msd.suggest')}
      </Button>
      <Button size="sm" disabled={busy !== null || !ready} onClick={() => void run(false)}>
        {running ? t('msd.levelling') : t('msd.levelTo')}
      </Button>
      <span className={`drw-out${err ? ' bad' : ''}`} role="status" title={line}>{line}</span>
    </div>
  )
}
