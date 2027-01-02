import { useEffect } from 'react'
import { Button, LanguageSwitcher, ModalActions } from '@singz/ui'
import { Knob } from './Knob.js'
import { Dialog } from './Dialog.js'
import type { SampleState } from '@shared/types'
import type { Track } from './RiffPreview.js'
import { matches, shortcut, shortcutBlocked } from '../keys.js'
import { t } from '../i18n.js'
import { RecordedDIActions } from './RecordedDIActions.js'
import { guitarDIs, maxCustomDIs, type Sampler } from '../sampler.js'

/**
 * The reference riff, as a looper.
 *
 * Two big buttons and a tape strip, because that is the gesture: REC arms,
 * your first note starts the take, the silence after ends it, PLAY auditions
 * the reference. The state lives in the buttons' faces —
 * "Rec", "Listening", "Stop" — rather than in a paragraph beside
 * them, and `space` is REC in every state.
 *
 * The waveform and input meter share a cell so arming doesn't resize the
 * panel. The duration, peak and loudness stay above the source selector.
 */

const fmt = (v: number | null | undefined): string =>
  v === null || v === undefined ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(1)}`

const gain = (db: number): string => `${db > 0 ? '+' : ''}${db} dB`

/** Input level as a fraction of the meter, which runs -60..0 dBFS. */
const pos = (dbfs: number | null): number =>
  dbfs === null ? 0 : Math.max(0, Math.min(1, (dbfs + 60) / 60))

/** Presets decodes the same saved DIs for dry playback and also accepts temporary WAVs. */
interface Reference {
  placement: 'top' | 'bottom'
  tracks: Track[]
  index: number
  select: (index: number) => void
  info?: SampleState
  header: React.ReactNode
  position: number
  seek?: (position: number) => void
  playTitle: string
  playDisabled: boolean
  canRecord: boolean
  full: boolean
  editingDisabled: boolean
  rename: (name: string) => void
  remove: () => void
  actions: React.ReactNode
}

export function RiffTransport({
  sampler, playing, onPlay, presetName, running, primary, reference, disabled, readOnly
}: {
  sampler: Sampler
  disabled?: boolean
  readOnly?: boolean
  reference?: Reference
  playing: boolean
  onPlay: () => void
  presetName?: string | null
  /** A measurement or audition owns the device: nothing here may start. */
  running: boolean
  /** REC is the screen's one accented control right now (no riff yet). */
  primary: boolean
}): React.JSX.Element {
  const { audio, riffs, state, silenceLeft, loadingRiff, error } = sampler
  const noAudio = audio !== null && !audio.available
  const recording = state === 'recording'
  const armed = state === 'armed'
  const input = armed || recording
  const track = reference?.tracks[reference.index]
  const sample = reference && !input ? reference.info : sampler.sample
  const hasTake = !input && (reference ? !!track : !!sample?.path)
  const ready = reference ? hasTake : sampler.ready
  const peaks = sample?.peaks ?? (hasTake && track ? Array.from(track.peaks) : [])
  const duration = sample?.duration_s ?? track?.buffer.duration ?? 0
  const recLabel = recording ? t('lvl.tp.stop') : armed ? t('lvl.tp.listening') : t('lvl.tp.rec')
  const takes = riffs?.takes ?? []
  const full = reference?.full ?? (takes.length >= maxCustomDIs)
  const selected = reference ? track && { id: track.takeId, name: track.name }
    : takes.find(take => 'di:' + take.id === riffs?.loaded)
  const savedOption = (value: string, label: string) => ({ value, label, hint: t('cs.savedHere') })

  const face: 'empty' | 'armed' | 'recording' | 'recorded' | 'playing' | 'running' =
    running ? 'running' : playing ? 'playing' : recording ? 'recording' : armed ? 'armed'
      : hasTake ? 'recorded' : 'empty'

  const locked = !!disabled || noAudio || running || sampler.transitioning || loadingRiff !== null
  const recDisabled = locked || readOnly || playing || (!input && (full || reference?.canRecord === false))
  const playDisabled = reference ? reference.playDisabled : locked || !ready
  const record = (): void => sampler.foot()
  const stopping = playing || (!!reference && running)
  const playLabel = stopping ? t('lvl.tp.stop') : t('lvl.tp.play')
  const position = Math.min(duration, reference?.position ?? 0)
  const { gainDb, actualDb, confirmDb, confirmGain } = sampler
  const currentDb = input ? gainDb : actualDb

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (confirmDb !== null || shortcutBlocked(e)) return
      if (!recDisabled && matches(e, shortcut('keys.record'))) {
        e.preventDefault()
        record()
      } else if (!playDisabled && matches(e, shortcut('keys.play'))) {
        e.preventDefault()
        onPlay()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  // Pickup output and playing dynamics are part of the DI, not a measurement error.
  const bundled = guitarDIs.some(name => name === (track?.riff ?? riffs?.loaded))
  const peak = sample?.peak_dbfs
  const verdict = !hasTake || peak === undefined ? null
    : peak === null ? { good: false, text: t('msd.verdict.silent') }
    : { good: true, text: t(bundled ? 'msd.verdict.di' : 'msd.verdict.original', { peak: peak.toFixed(1) }) }
  const warning = error || (noAudio ? `${t('lvl.tp.needsAudio')} ${audio?.hint ?? ''}` : null)

  const source = <>
    <span>{t('lvl.tp.source')}</span>
    <LanguageSwitcher className="cs-picker" placement={reference?.placement ?? 'bottom'}
      aria-label={t('lvl.tp.source')} disabled={locked || readOnly || input || (reference ? !track : !riffs)}
      value={reference ? String(reference.index) : riffs?.loaded ?? ''}
      options={reference
        ? reference.tracks.map((tr, i) => tr.takeId ? savedOption(String(i), tr.name) : { value: String(i), label: tr.name })
        : [
            ...(!riffs?.loaded || riffs.recorded
              ? [{ value: '', label: riffs?.recorded ? t('lvl.tp.yourTake') : t('lvl.tp.noTake') }] : []),
            ...(riffs?.riffs ?? []).map(r => ({
              value: r.name, hint: r.why,
              label: loadingRiff === r.name ? t('lvl.tp.loading', { name: r.name }) : `${r.name} ${r.seconds.toFixed(1)}s`
            })),
            ...takes.map(take => savedOption('di:' + take.id, take.name))
          ]}
      onChange={value => {
        // Return Space to the recorder after a source selection.
        if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
        if (reference) reference.select(Number(value))
        else if (value || riffs?.recorded) void sampler.pick(value)
      }} />
    {selected?.id && <RecordedDIActions key={selected.id} id={selected.id} name={selected.name}
      disabled={locked || readOnly || input || playing || !!reference?.editingDisabled}
      onRename={reference ? reference.rename : () => void sampler.refresh()}
      onDelete={reference ? reference.remove : () => void sampler.refresh()} />}
    {reference?.actions}
  </>
  return (
    <div className={reference ? 'cs-reference' : 'lvl-reference'} role="group" aria-label={t('msd.riff')}>
      <div className={`xport is-${face}`}>
        {reference?.header ?? <span className="eyebrow xport-lab">{t('msd.riff')}</span>}

        <button type="button"
                className={`xport-btn rec${armed || recording || primary ? ' hot' : ''}${armed ? ' pulse' : ''}`}
                aria-keyshortcuts="Space" title={full ? t('cs.full') : t('lvl.tp.keysHint')} disabled={recDisabled} onClick={record} aria-label={recLabel}>
          <span className="g">{recording ? '■' : '●'}</span>
          <span className="c">{recLabel}</span>
        </button>
        <button type="button" className={`xport-btn play${stopping ? ' hot' : ''}`}
                aria-keyshortcuts="P" title={reference?.playTitle ?? t('lvl.tp.keys')} disabled={playDisabled} onClick={onPlay}
                aria-label={playLabel}>
          <span className="g">{stopping ? '■' : '▶'}</span>
          <span className="c">{playLabel}</span>
        </button>

        <div className="xport-gain" title={t('lvl.tp.gainHint')}>
          <Knob db={gainDb} min={-12} max={60} size={48} label={t('lvl.tp.gainLabel')}
            disabled={locked || playing || input || reference?.canRecord === false}
            onChange={db => sampler.setGainDb(Math.round(db * 10) / 10)} />
          <div>
            <span className="eyebrow">{t('lvl.tp.gain')}</span>
            <b>{gain(gainDb)}</b>
            <span>QC {currentDb === null ? '—' : gain(currentDb)}</span>
          </div>
        </div>
        {confirmDb !== null && <Dialog title={t('lvl.tp.gainLabel')} onClose={() => confirmGain('cancel')}>
          <div className="dialog-body">
            <p>{t('lvl.tp.gainConfirm', { current: gain(confirmDb), target: gain(gainDb) })}</p>
          </div>
          <ModalActions>
            <Button onClick={() => confirmGain('cancel')}>{t('cloud.cancel')}</Button>
            <Button onClick={() => confirmGain('keep')}>{t('lvl.tp.gainKeep', { db: gain(confirmDb) })}</Button>
            <Button variant="primary" onClick={() => confirmGain('apply')}>{t('lvl.tp.gainUse', { db: gain(gainDb) })}</Button>
          </ModalActions>
        </Dialog>}

        <div className={`xport-tape${!reference && running ? ' dim' : ''}`}>
          <span className={`tape-empty${face === 'empty' ? ' on' : ''}`}>{t('lvl.tp.noRiff')}</span>
          <Wave peaks={peaks} live={recording} on={hasTake || recording} />
          <InputMeter dbfs={sample?.input_dbfs ?? null} thresholdDbfs={sample?.threshold_dbfs ?? -40} on={armed} />
          {reference
            ? <span className="playhead" hidden={input || !position}
                style={{ animation: 'none', left: `min(calc(100% - 2px), ${100 * position / (duration || 1)}%)` }} />
            : <span className="playhead" hidden={!playing} style={{ animationDuration: `${duration || 5}s` }} />}
          {reference?.seek && track && !input && <input type="range" min={0} max={duration} step={0.01} value={position}
            aria-label={t('preview.seek', { name: track.name })} onChange={e => reference.seek?.(e.target.valueAsNumber)} />}
        </div>

        {/* the facts: line one is the take, line two is what is happening now.
            Each line is a stack of alternatives sized by the widest. */}
        <div className="xport-facts">
          <div className="xport-alts">
            <span className={`row${['recorded', 'playing', 'running'].includes(face) ? ' on' : ''}`}>
              <b>{duration.toFixed(1)} s</b>
              <b>{fmt(sample?.peak_dbfs)} dBFS</b>
              <b>{fmt(sample?.lufs)} LUFS</b>
              <span className={`dot${verdict ? (verdict.good ? ' good' : ' warn') : ''}`}
                    title={verdict?.text ?? ''} />
            </span>
            <span className={`row${face === 'recording' ? ' on' : ''}`}>
              <b>{(sample?.seconds_recorded ?? 0).toFixed(1)} s</b>
              <span>{t('msd.ofMax', { max: (sample?.max_seconds ?? 30).toFixed(0) })}</span>
            </span>
            <span className={`row${face === 'armed' ? ' on' : ''}`}><b>{t('lvl.tp.playToStart')}</b></span>
          </div>
          <div className="xport-alts">
            <div className={`row${(reference ? !input : face === 'recorded' || face === 'empty') ? ' on' : ''}`}>
              {source}
            </div>
            {/* exactly one of these four is `on`: the face decides, never two flags */}
            <span className={`row${face === 'armed' || face === 'recording' ? ' on' : ''}`}>
              <span>{t('msd.inDbfs', { db: fmt(sample?.input_dbfs) })}</span>
              <span className="warn" style={{ visibility: recording && silenceLeft !== null && silenceLeft > 0 ? 'visible' : 'hidden' }}>
                {t('msd.stopsIn', { s: Math.max(0, silenceLeft ?? 0).toFixed(1) })}
              </span>
            </span>
            <span className={`row${!reference && face === 'playing' ? ' on' : ''}`}>
              <span>{t('lvl.tp.through', { name: presetName ?? '' })}</span>
            </span>
            <span className={`row${!reference && face === 'running' ? ' on' : ''}`}>
              <span>{t('lvl.tp.running')}</span>
            </span>
          </div>
        </div>
      </div>

      {warning && <div className="xport-error" role="alert">
        <span>{warning}</span>
        {error && <button type="button" className="bt-foot-x" onClick={sampler.dismiss}
                aria-label={t('lvl.dismiss')}>×</button>}
      </div>}
    </div>
  )
}

/** Live input level with the start threshold marked, so "why has it not started" is visible. */
function InputMeter({ dbfs, thresholdDbfs, on }: {
  dbfs: number | null
  thresholdDbfs: number
  on: boolean
}): React.JSX.Element {
  return (
    <div className={`inmeter${on ? ' on' : ''}`} aria-hidden={!on}>
      <div className="inmeter-bar">
        <span className="fill" style={{ width: `${pos(dbfs) * 100}%` }} />
        <span className="thr" style={{ left: `${pos(thresholdDbfs) * 100}%` }} />
      </div>
    </div>
  )
}

/**
 * The take, drawn from the peak envelope the service sends.
 *
 * Not the audio: that is tens of megabytes and this crosses a JSON socket on
 * every poll while recording, so the service downsamples to a few hundred peaks
 * and this draws those.
 */
function Wave({ peaks, live, on }: {
  peaks: number[]
  /** Recording: the take grows to the right edge and the head sits there. */
  live: boolean
  on: boolean
}): React.JSX.Element {
  const n = Math.max(peaks.length, 1)
  const w = 100 / n
  const norm = Math.max(0.05, ...peaks)          // scale to the take, not to full scale
  return (
    <div className={`wave${on ? ' on' : ''}`} aria-hidden={!on}>
      <svg viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden>
        {peaks.map((p, i) => {
          const h = Math.max(0.6, (p / norm) * 38)
          return (
            <rect key={i} x={i * w} y={(40 - h) / 2}
                  width={Math.max(w * 0.62, 0.12)} height={h} rx={0.08} />
          )
        })}
      </svg>
      <span className="head" style={{ visibility: live ? 'visible' : 'hidden' }} />
      <span className="wave-empty" style={{ visibility: live && peaks.length === 0 ? 'visible' : 'hidden' }}>
        {t('lvl.tp.waiting')}
      </span>
    </div>
  )
}
