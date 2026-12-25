import { useState } from 'react'
import { Button } from '@singz/ui'
import { DspMonitor } from '../modals/DspMonitor.js'
import type { MeterOutput } from '@shared/types'
import { FLOOR, CEIL, toDb } from './Meter.js'
import { t } from '../i18n.js'

/**
 * Every output at a glance, docked under the bench.
 *
 * The per-preset meters answer "how loud is this one". This answers the other
 * question — is anything reaching the outputs at all, and is any of it hitting
 * the limiter — which is the one you need when a preset sounds wrong and you do
 * not yet know whether the fault is the preset or the output stage.
 *
 * The device sends a dB scale (1 + dB/40); `toDb` reads it as dB on the -40..+12
 * scale the QC's own OUT LEVEL readout uses.
 */

const PORTS: [string, string][] = [
  ['xlr_1', 'XLR 1'], ['xlr_2', 'XLR 2'],
  ['out_3', 'Out 3'], ['out_4', 'Out 4'],
  ['hp_l', 'HP L'], ['hp_r', 'HP R']
]

const HP = new Set(['hp_l', 'hp_r'])

const pct = (db: number): number =>
  Math.max(0, Math.min(1, (db - FLOOR) / (CEIL - FLOOR))) * 100

export function Dock({
  outputs, disabled, run
}: {
  /** Whatever the device last streamed, or null when nothing is arriving. */
  outputs: Record<string, MeterOutput> | null
  disabled: boolean
  /** A run you can watch and stop — measuring, listening. Its cell is always
   *  there; five presets used to be seventy-five seconds of nothing you could
   *  do, with a name as the only sign of life. */
  run?: { text: string; onStop: () => void } | null
}): React.JSX.Element {
  const [showDsp, setShowDsp] = useState(false)
  const heard = PORTS.some(([k]) => outputs?.[k]?.reduction_db != null)
  const reduced = (k: string): boolean => (outputs?.[k]?.reduction_db ?? 0) > 0
  const limiting = PORTS.some(([k]) => reduced(k))

  return (
    <div className={`dock${limiting ? ' bad' : ''}`}>
      <span className="eyebrow">{t('dock.outputs')}</span>
      {PORTS.map(([key, label]) => {
        const o = outputs?.[key]
        const db = o ? toDb(o.level) : null
        const lim = reduced(key)
        return (
          <span key={key} className={`dp${lim ? ' lim' : ''}${HP.has(key) ? ' hp' : ''}`}>
            <i>{label}</i>
            <span className="lvl">
              <span className="fill" style={{ width: `${db === null ? 0 : pct(db)}%` }} />
            </span>
            <b>{db === null ? '—' : `${db > 0 ? '+' : '−'}${Math.abs(db).toFixed(1)}`}</b>
          </span>
        )
      })}
      <span className="grow" />
      {!run && <Button size="sm" disabled={disabled} onClick={() => setShowDsp(true)}>DSP</Button>}
      {showDsp && <DspMonitor onClose={() => setShowDsp(false)} />}
      <span className="dock-run">
        {run && (
          <span className="lvl-run">
            <span className="lvl-run-dot" />
            <span className="lvl-run-text" title={run.text}>{run.text}</span>
            <button type="button" onClick={run.onStop}>{t('lvl.stop')}</button>
          </span>
        )}
      </span>
      {/* "No reading" is a resting state: the QC sends frames only while audio is
          actually moving, so silence here is not a fault. */}
      <span className={`dock-state${limiting ? ' bad' : heard ? ' ok' : ''}`}>
        {limiting
          ? t('dock.limiting')
          : heard ? t('dock.clear') : t('dock.noReading')}
      </span>
    </div>
  )
}
