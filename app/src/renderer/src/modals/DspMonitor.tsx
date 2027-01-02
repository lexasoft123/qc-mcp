import { useEffect, useState } from 'react'
import { Button, ModalActions } from '@singz/ui'
import type { DspReading } from '@shared/types'
import { Dialog } from '../components/Dialog.js'
import { t } from '../i18n.js'

export function DspMonitor({ onClose }: { onClose: () => void }): React.JSX.Element {
  const [reading, setReading] = useState<DspReading | null>(null)
  const [live, setLive] = useState<DspReading['meters']>([])
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let closed = false
    const off = window.patchbay.leveling.onEvent((e) => {
      if (e.event === 'reduction') setLive(e.meters)
    })
    const start = window.setTimeout(() => {
      window.patchbay.leveling.dsp().then(
        (data) => { if (!closed) setReading(data) },
        (e: Error) => { if (!closed) setError(e.message) }
      )
    }, 0)
    return () => { closed = true; off(); window.clearTimeout(start) }
  }, [attempt])
  const status = (flag?: boolean): string =>
    flag === undefined ? t('dsp.missing') : flag ? t('dsp.inhibited') : t('dsp.available')
  return (
    <Dialog title={t('dsp.title')} onClose={onClose}>
      <div className="dialog-body dsp-readings">
        {!reading && <p role="status">{error || t('dsp.play')}</p>}
        {reading && <>
          {reading.cores.length === 0 && <p>{t('dsp.missing')}</p>}
          {reading.cores.map((c) => <div key={c.core}>
            <span>{t('dsp.core', { n: String(c.core) })}</span>
            <meter min={0} max={100} value={c.percent} aria-label={t('dsp.core', { n: String(c.core) })} />
            <b>{c.percent.toFixed(1)}%</b>
            <span>{t('dsp.peak')} {c.max_percent.toFixed(1)}%</span>
          </div>)}
          <div>{t('dsp.gate')} <b>{status(reading.inhibited?.global_gate)}</b></div>
          <div>{t('dsp.eq')} <b>{status(reading.inhibited?.global_eq)}</b></div>
          <h3>{t('dsp.reduction')}</h3>
          {reading.shared_meter_stream && reading.meters.length > 0 && <p className="fine">{t('dsp.shared')}</p>}
          {!reading.meters.length && <p className="fine">{t('dsp.none')}</p>}
        </>}
        {!error && (reading?.meters ?? live).map((m) => {
          const db = reading ? m.peak_reduction_db : m.last_reduction_db
          return <div key={[m.row, m.col].join('-')}>
            <span>{m.row + 1} × {m.col + 1} · {m.name}</span>
            <b>{db === null ? '—' : db.toFixed(1) + ' dB'}</b>
          </div>
        })}
      </div>
      <ModalActions>
        <Button disabled={!reading && !error} onClick={() => {
          setReading(null)
          setLive([])
          setError('')
          setAttempt(attempt + 1)
        }}>{t('dsp.again')}</Button>
      </ModalActions>
    </Dialog>
  )
}
