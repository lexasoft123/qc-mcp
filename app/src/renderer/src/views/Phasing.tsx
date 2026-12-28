import { useEffect, useId, useRef, useState, type CSSProperties } from 'react'
import { Button, ModalActions, SegmentedControl, Waveform, tokens } from '@singz/ui'
import type { LevelEvent, PhaseTake, Snapshot } from '@shared/types'
import { cleanError, isLinked } from '../derive.js'
import { ReferenceRiff, referenceKey, stimulus, useReference } from '../components/ReferenceRiff.js'
import { builtIn, type Track as Riff } from '../components/RiffPreview.js'
import { Dialog } from '../components/Dialog.js'
import { StartupTour } from '../components/StartupTour.js'
import { example, result, steps } from './phasingTour.js'
import { T, t } from '../i18n.js'
import { act } from '../store.js'
import './Phasing.css'

type Progress = Extract<LevelEvent, { event: 'phase' }>
type Run = 'scan' | 'apply' | 'undo'
type Take = { before: PhaseTake; after: PhaseTake | null }
const signed = (n: number, precision = 1) => (n > 0 ? '+' : '') + n.toFixed(precision)
const freq = (n: number) => n >= 1000 ? n / 1000 + 'k' : n
const message = (e: Error) => cleanError(e.message) || e.message

function DemoRiff() {
  const player = useReference(false)
  const [tracks, setTracks] = useState<Riff[]>([])
  useEffect(() => { void builtIn('Chords · Strat').then(take => setTracks([take])).catch(() => {}) }, [])
  return <ReferenceRiff player={{ ...player, track: tracks[0], tracks, presetName: example.preset }}
    busy={false} running={false} disabled onPlay={() => {}} />
}

function PhasingGuide({ onClose }: { onClose: () => void }) {
  const [index, setIndex] = useState(0)
  const { id, target, stage } = steps[index]
  const after = stage === 'result' ? result : null
  return <>
    <div className="ph-wrap ph-demo" inert>
      <header>
        <h1>{t('view.phasing')}</h1>
        <span className="mono">{example.preset} · {t('midi.scene')} H</span>
        <span className="grow" />
        <Button variant="primary">{t(after ? 'ph.finish' : stage === 'start' ? 'ph.scan' : 'ph.rescan')}</Button>
      </header>
      {id === 'riff' && <DemoRiff />}
      {stage === 'start' ? <Process run={null} progress={null} live /> :
        <div className="ph-grid">
          <Matrix before={example} after={after} />
          <div className="ph-side"><Plan before={example} after={after} /></div>
        </div>}
    </div>
    <StartupTour index={index} total={steps.length} target={'.ph-demo ' + target}
      title={t(`ph.help.${id}`)} onStep={setIndex} onFinish={onClose}>
      <T k={`ph.help.${id}.body`} />
    </StartupTour>
  </>
}

function Scope() {
  const id = useId()
  // Illustrate opposing waves on the left and alignment on the right.
  return <div className="ph-scope" aria-hidden="true">
    <svg viewBox="0 0 840 208" fill="none">
      <defs>
        <pattern id={id + 'ruler'} width="20" height="10" patternUnits="userSpaceOnUse">
          <path d="M0 0v9m10 -9v4" stroke="var(--sz-faint)" />
        </pattern>
        <radialGradient id={id + 'knob'}>
          <stop stopColor="var(--sz-line-strong)" />
          <stop offset="1" stopColor="var(--sz-panel-deep)" />
        </radialGradient>
      </defs>
      <rect x="20" y="20" width="800" height="10" fill={`url(#${id}ruler)`} opacity=".6" />
      <path d="M10 104H830" stroke="var(--sz-dim)" strokeDasharray="1 5" />
      {[0, 1].map(side => <g key={side} transform={`translate(${side ? 490 : 16} 104)`}>
        {['ph-a', 'ph-b'].map((tone, channel) =>
          <g key={tone} className={tone}>
            {Array.from({ length: 10 }, (_, j) => {
              const height = (side && channel ? 39 : 62) * (1 - j * .075)
              const direction = !side && channel ? -1 : 1
              return <path key={j} stroke="currentColor" opacity={j ? .26 - .021 * j : 1} strokeWidth={j ? 1 : 2}
                d={Array.from({ length: 168 }, (_, i) => {
                  const angle = i / 167 * Math.PI
                  const wave = Math.sin(6 * angle + j * .08) * Math.sin(angle)
                  return (i ? 'L' : 'M') + (2*i) + ' ' + (direction * height * wave).toFixed(2)
                }).join(' ')} />
            })}
          </g>)}
      </g>)}
      <g transform="translate(420 104)">
        <circle r="55" stroke="var(--sz-dim)" strokeWidth="5" strokeDasharray="1 4.4" />
        <circle r="46" fill={`url(#${id}knob)`} stroke="var(--sz-line-strong)" strokeWidth="2" />
        <path d="M-46 0a46 46 0 0 1 46 -46" stroke="var(--sz-accent)" strokeWidth="3" />
        <path d="M0 -46a46 46 0 0 1 46 46" stroke="var(--sz-success)" strokeWidth="3" />
        <circle r="16" stroke="var(--sz-text)" strokeWidth="3" />
        <path d="M-18 23L18 -23" stroke="var(--sz-text)" strokeWidth="3" />
      </g>
      <g textAnchor="middle" fill="var(--sz-dim)" fontSize="11" fontFamily="var(--sz-font-mono)">
        <text x="183" y="185">180°</text><text x="657" y="185">0°</text>
      </g>
    </svg>
  </div>
}

function Process({ run, progress, live }: { run: Run | null; progress: Progress | null; live: boolean }) {
  const step = progress?.step
  const stages: Progress['step'][] = ['routing', 'recording', 'isolating', 'checking', 'restoring']
  if (run === 'apply') stages.unshift('applying', 'comparing')
  const current = step ? stages.indexOf(step) : -1
  return <section className="ph-panel ph-process" role="status">
    <Scope />
    <div className="ph-intro">
      <span className="eyebrow">{run ? t(`ph.${run}`) : 'Phase Doctor'}</span>
      <h2>{run === 'undo' ? t('ph.undoing') : run ? (step ? t(`ph.${step}`) : t('ph.starting'))
        : t(live ? 'ph.intro' : 'ph.offline')}</h2>
      {run && progress && (progress.name || step === 'comparing') && <div className="ph-current mono">
        {progress.total && progress.index && <>{progress.index} / {progress.total}</>}{progress.name && ' · ' + progress.name}
      </div>}
      <p>{run ? t('ph.wait') : t(live ? 'ph.about' : 'ph.connect')}</p>
      {!run && live && <p className="ph-caution">{t('ph.caution')}</p>}
      {run && run !== 'undo' && <ol className="ph-passes">
        {stages.map((stage, i) => <li key={stage} className={i < current ? 'done' : i === current ? 'now' : ''}
          aria-current={i === current ? 'step' : undefined}>{t(`ph.stage.${stage}`)}</li>)}
      </ol>}
    </div>
  </section>
}

function Dial({ before, after }: { before: number | null; after?: number | null }) {
  const values = after === undefined ? [before] : [before, after]
  return <div className="ph-angle">
    <svg viewBox="-24 -24 48 48" fill="none" aria-hidden="true">
      <circle r="20" fill="var(--sz-panel-deep)" stroke="var(--sz-line-strong)" />
      <circle r="17" stroke="var(--sz-faint)" strokeWidth="2" strokeDasharray=".6 3.85" opacity=".58" />
      <path d="M0 -21v7M-19 0h3M16 0h3M0 16v3" stroke="var(--sz-dim)" />
      {values.map((angle, i) => angle === null ? null :
        <g key={i} className={i ? 'ph-b' : 'ph-a'} transform={`rotate(${angle})`}>
          <path d={i ? 'M0 0V-18' : 'M0 0V-13'} stroke="currentColor" strokeWidth="2" />
          <circle cy={i ? -18 : -13} r="2.8" fill="currentColor" />
        </g>)}
      <circle r="2.3" fill="var(--sz-text)" />
    </svg>
    <div>{values.map((v, i) => <span className={i ? 'ph-b' : 'ph-a'} key={i}
      title={v === null ? t('ph.weak') : undefined}>
      {v === null ? '—' : Math.round(v) + '°'}
    </span>)}</div>
  </div>
}

function Matrix({ before, after }: Take) {
  const labels = before.bands.slice(1).map((edge, i) => freq(before.bands[i]) + '–' + freq(edge))
  return <div className="ph-analysis">
    <section className="ph-panel ph-report">
      <div className="ph-title">
        <h2>{t('ph.relative')}</h2>
        <span className="ph-key ph-a">{t('ph.before')}</span>
        {after && <span className="ph-key ph-b">{t(after.kept ? 'ph.after' : 'ph.trial')}</span>}
        <span className="fine">{t('ph.guide')}</span>
      </div>
      <div className="ph-scroll">
        <table>
          <thead><tr>
            <th>{t('ph.pairs')}</th>
            {labels.map(label => <th key={label}>{label}</th>)}
            <th>{t('ph.corr')}</th>
          </tr></thead>
          <tbody>{before.pairs.map(({ a, b, degrees, correlation }) => {
            const next = after?.pairs.find(p => p.a === a && p.b === b)
            return <tr key={a + '-' + b}>
              <th scope="row" title={before.amps[a].name + ' × ' + before.amps[b].name}>
                R{before.amps[a].row + 1} <span>×</span> R{before.amps[b].row + 1}
              </th>
              {degrees.map((angle, k) => <td key={k}>
                <Dial before={angle} after={next?.degrees[k]} />
              </td>)}
              <td>{[correlation, next?.correlation].map((v, i) => v == null ? null :
                <div key={i} className={`ph-corr ${i ? 'ph-b' : 'ph-a'}`}>
                  {signed(v, 2)}
                  <div><i style={{ left: Math.min(50, (v + 1) * 50) + '%', width: Math.abs(v) * 50 + '%' }} /></div>
                </div>)}</td>
            </tr>
          })}</tbody>
        </table>
      </div>
    </section>
    <Spectrum before={before} after={after} />
  </div>
}

type SpectrumMode = 'phase' | 'stereo' | 'bands'
const hzAt = (i: number) => 62.5 * 2 ** (i / 12)

function Spectrum({ before, after }: Take) {
  const id = useId()
  // The guided example carries only band readings. Start on its 350–800 Hz dip.
  const bandsOnly = before.phaseSpectrum.length === 0
  const [mode, setMode] = useState<SpectrumMode>(bandsOnly ? 'bands' : after ? 'stereo' : 'phase')
  const [cursor, setCursor] = useState(bandsOnly ? 37 : 60)
  const bands = mode === 'bands'
  const stereo = mode === 'stereo'
  const series = (take: PhaseTake) => bands ? take.interaction : stereo ? take.stereoSpectrum : take.phaseSpectrum
  const lines = [{ label: t('ph.before'), tone: 'ph-a', values: series(before) }]
  if (!stereo && before.proposed.length) lines.push({ label: t('ph.prediction'), tone: 'ph-predicted',
    values: bands ? before.predicted : before.predictedSpectrum })
  if (after) lines.push({ label: t(after.kept ? 'ph.after' : 'ph.trial'), tone: 'ph-b', values: series(after) })
  const values = lines.flatMap(line => line.values).filter(v => v !== null)
  const step = stereo ? 10 : 2
  const high = Math.ceil(Math.max(stereo ? -60 : 2, ...values) / step) * step
  const low = Math.floor(Math.min(stereo ? high - 30 : -2, ...values) / step) * step
  const x = (i: number) => bands ? (i + .5) * 100 : i / 84 * 500
  const y = (v: number) => 5 + 90 * (high - v) / (high - low)
  const unit = stereo ? 'dBFS' : 'dB'
  const bandCenter = (i: number) => Math.round(12 * Math.log2(Math.sqrt(before.bands[i] * before.bands[i+1]) / 62.5))
  const index = bands ? Math.max(0, Math.min(4, before.bands.filter(edge => edge <= hzAt(cursor)).length - 1)) : cursor
  const ticks = bands ? before.bands.slice(1).map((edge, i) => freq(before.bands[i]) + '–' + freq(edge))
    : Array.from({ length: 8 }, (_, i) => freq(hzAt(i * 12)))
  const readout = (value: number | null) => value === null ? '—' : signed(value)
  const previous = series(before)[index]
  const measured = after && series(after)[index]
  const delta = measured != null && previous != null ? measured - previous : null
  const frequency = (bands ? ticks[index] : Number(hzAt(index).toFixed(1))) + ' Hz'
  const options = [
    ...(before.phaseSpectrum ? [{ value: 'phase' as const, label: t('ph.effect') }] : []),
    { value: 'bands' as const, label: t('ph.bands') },
    { value: 'stereo' as const, label: t('ph.output') }
  ]
  return <section className="ph-panel ph-sum">
    <div className="ph-title">
      <h2>{t('ph.spectrum')} <small>{unit}</small></h2>
      <SegmentedControl aria-label={t('ph.spectrum')} options={options} value={mode} onChange={setMode} />
    </div>
    <div className="ph-plot">
      <div className="ph-axis"><span>{high}</span><span>{(high+low)/2}</span><span>{low}</span></div>
      <div className="ph-field">
        <svg viewBox="0 0 500 100" preserveAspectRatio="none" fill="none" aria-hidden="true">
          <defs>
            {lines.map(({ tone }) => <linearGradient id={id + tone} key={tone} className={tone} x2="0" y2="1">
              <stop stopColor="currentColor" stopOpacity=".25" />
              <stop offset="1" stopColor="currentColor" stopOpacity="0" />
            </linearGradient>)}
          </defs>
          {ticks.map((tick, i) => <path key={tick} d={`M${x(bands ? i : i * 12)} 0v100`} stroke="var(--sz-line)" />)}
          {!stereo && <path d={`M0 ${y(0)}h500`} stroke="var(--sz-faint)" strokeDasharray="2 3" />}
          {lines.map(({ values, tone }) => {
            // Break the trace wherever a band has too little signal for a reliable ratio.
            const path = values.map((value, i) => value === null ? '' :
              (values[i-1] == null ? 'M' : 'L') + x(i) + ' ' + y(value)).join(' ')
            return <g key={tone} className={tone}>
              {!values.includes(null) && tone !== 'ph-predicted' &&
                <path d={path + ' V100 H' + x(0) + ' Z'} fill={`url(#${id + tone})`} />}
              <path d={path} stroke="currentColor" strokeWidth="1.8" vectorEffect="non-scaling-stroke"
                    strokeLinejoin="round" strokeDasharray={tone === 'ph-predicted' ? '4 4' : undefined} />
              {values.map((v, i) => v !== null && (bands || i === index) &&
                <circle key={i} cx={x(i)} cy={y(v)} r="3" fill="var(--sz-panel-deep)" stroke="currentColor" strokeWidth="2" />)}
            </g>
          })}
        </svg>
        <div className="ph-marker" style={{ left: x(index) / 5 + '%' }} />
        <input type="range" min="0" max={bands ? 4 : 84} value={index} aria-label={t('ph.frequency')}
          aria-valuetext={[frequency, ...lines.map(l => l.label + ' ' + readout(l.values[index]) + ' ' + unit),
            ...(delta == null ? [] : ['Δ ' + signed(delta) + ' dB'])].join(', ')}
          onPointerMove={event => {
            if (event.pointerType === 'mouse') {
              const box = event.currentTarget.getBoundingClientRect()
              const fraction = Math.max(0, Math.min(1, (event.clientX - box.left) / box.width))
              setCursor(bands ? bandCenter(Math.min(4, Math.floor(fraction * 5))) : Math.round(84 * fraction))
            }
          }}
          onChange={event => {
            const i = Number(event.target.value)
            setCursor(bands ? bandCenter(i) : i)
          }} />
        <div className={bands ? 'ph-ticks grouped' : 'ph-ticks'}>{ticks.map(label => <span key={label}>{label}</span>)}</div>
      </div>
    </div>
    <div className="ph-readout">
      <b>{frequency}</b>
      {lines.map(line => <span className={line.tone} key={line.tone}>
        <span className="ph-key">{line.label}</span> {readout(line.values[index])}
      </span>)}
      {delta !== null && <strong className="ph-delta">Δ {signed(delta)} dB</strong>}
    </div>
    <p className="fine">{t(stereo ? 'ph.wetGuide' : 'ph.explain')}</p>
  </section>
}

function Plan({ before, after, onRun, disabled }: Take & { disabled?: boolean; onRun?: (run: Run) => void }) {
  const available = !before.measurementOnly
  const kept = after?.kept
  return <section className="ph-panel ph-plan">
    <div className="ph-title"><h2>Phase Doctor</h2>
      <span className="eyebrow">{t(after ? (kept ? 'ph.applied' : 'ph.original') : available ? 'ph.plan' : 'ph.review')}</span>
    </div>
    <div className="ph-summary">
      <div className={`ph-gain ${kept ? 'ph-b' : 'ph-a'}`}>
        <span>{t(after ? 'ph.measured' : 'ph.level')}</span>
        <b>{after ? signed(after.measuredGain!, 2) : before.stereoLevels[0].toFixed(2)} <small>{after ? 'dB' : 'dBFS'}</small></b>
      </div>
      {after?.channelGain && <div className="ph-results mono">
        <span>L {signed(after.channelGain[0], 2)} dB</span><span>R {signed(after.channelGain[1], 2)} dB</span>
      </div>}
      {after?.trials && <details className="ph-trials fine" open={!onRun}>
        <summary>{t('ph.trials')}</summary>
        {after.trials.map(({ inverted, gain, channels }, i) => <div className="ph-results" key={i}>
          <span>{inverted.length ? 'Ø ' + inverted.map(row => 'R' + (row + 1)).join(' + ') : t('ph.allNormal')}</span>
          <span className="mono">{signed(gain, 2)} dB</span>
          <small className="mono">L {signed(channels[0], 2)} dB · R {signed(channels[1], 2)} dB</small>
        </div>)}
      </details>}
    </div>
    {before.amps.map(({ row, name, cab, db }) => {
      const insert = before.testSlots.find(p => p.row === row)
      return <div key={row} className={`ph-amp ${insert ? (kept ? 'ph-b' : 'ph-a') : ''}`}>
        <span className="mono">R{row + 1}</span>
        <div><b>{name}</b>
          <p className="fine">{cab && cab + ' · '}{db.toFixed(1)} dBFS</p>
          {insert && <strong className={kept ? 'ph-b' : 'ph-a'}>{t(!after ? 'ph.candidate' :
            after.normalRows?.includes(row) ? 'ph.normal' : 'ph.invert', { col: insert.column + 1 })}</strong>}
        </div>
      </div>
    })}
    <p className="fine">{t(after ? (kept ? 'ph.unsaved' : 'ph.reverted') :
      available ? 'ph.scope' : 'ph.measurementOnly')}</p>
    {available && (!after || kept) && <Button disabled={disabled} variant={after ? 'ghost' : 'primary'} onClick={() => onRun?.(after ? 'undo' : 'apply')}>
      {t(after ? 'ph.undo' : 'ph.apply')}</Button>}
  </section>
}

type Track = { buffer: AudioBuffer; peaks: Float32Array }

async function decode(audio: string): Promise<Track> {
  const data = atob(audio)
  const bytes = new Uint8Array(data.length)
  for (let i = 0; i < data.length; i++) bytes[i] = data.charCodeAt(i)
  const buffer = await new OfflineAudioContext(2, 1, 48000).decodeAudioData(bytes.buffer)
  const peaks = new Float32Array(800)
  for (let ch = 0; ch < buffer.numberOfChannels; ch++) {
    const samples = buffer.getChannelData(ch)
    for (let i = 0; i < samples.length; i++) {
      const bucket = Math.floor(i * peaks.length / samples.length)
      peaks[bucket] = Math.max(peaks[bucket], Math.abs(samples[i]))
    }
  }
  for (let i = 0; i < peaks.length; i++) peaks[i] = Math.sqrt(peaks[i])
  return { buffer, peaks }
}

function Recordings({ before, after, active }: Take & { active: boolean }) {
  const [tracks, setTracks] = useState<Track[]>([])
  const [error, setError] = useState(false)
  const [playing, setPlaying] = useState<number | null>(null)
  const [position, setPosition] = useState(0)
  const [volume, setVolume] = useState(25)
  const gain = useRef<GainNode | null>(null)
  const source = useRef<AudioBufferSourceNode | null>(null)
  const started = useRef(0)

  useEffect(() => {
    let gone = false
    const takes = after ? [before, after] : [before]
    void Promise.all(takes.map(take => decode(take.audio))).then(results => {
      if (!gone) setTracks(results)
    }).catch(() => { if (!gone) setError(true) })
    return () => {
      gone = true
      if (source.current) source.current.onended = null
      source.current = null
      if (gain.current) void (gain.current.context as AudioContext).close()
      gain.current = null
    }
  }, [before, after])

  function pause() {
    if (source.current) {
      source.current.onended = null
      source.current.stop()
      source.current = null
    }
    setPlaying(null)
  }

  useEffect(() => { if (!active) pause() }, [active])
  useEffect(() => {
    if (playing === null) return
    const timer = setInterval(() => {
      if (source.current) setPosition(source.current.context.currentTime - started.current)
    }, 40)
    return () => clearInterval(timer)
  }, [playing])

  function play(i: number, at: number) {
    pause()
    setError(false)
    try {
      if (!gain.current) {
        const ctx = new AudioContext()
        gain.current = ctx.createGain()
        gain.current.gain.value = volume / 100
        gain.current.connect(ctx.destination)
      }
      const ctx = gain.current.context as AudioContext
      const node = ctx.createBufferSource()
      node.buffer = tracks[i].buffer
      node.connect(gain.current)
      node.onended = () => {
        if (source.current !== node) return
        source.current = null
        setPlaying(null)
        setPosition(0)
      }
      source.current = node
      const offset = at >= node.buffer.duration ? 0 : at
      started.current = ctx.currentTime - offset
      node.start(0, offset)
      setPlaying(i)
      setPosition(offset)
      void ctx.resume().catch(() => {
        if (source.current === node) { pause(); setError(true) }
      })
    } catch { pause(); setError(true) }
  }

  return <section className="ph-panel ph-audio">
    <div className="ph-title"><h2>{t('ph.wet')}</h2>
      <span className="fine">{t(after ? 'ph.switch' : 'ph.listen')}</span>
      <label className="fine">{t('preview.volume')}
        <input className="slider" type="range" min="0" max="100" value={volume} onChange={e => {
          const n = Number(e.target.value)
          setVolume(n)
          if (gain.current) gain.current.gain.value = n / 100
        }} />
      </label>
    </div>
    {error && <p role="alert">{t('ph.audioError')}</p>}
    {tracks.map(({ buffer, peaks }, i) => {
      const name = t(i ? (after?.kept ? 'ph.after' : 'ph.trial') : 'ph.before')
      const current = playing === i
      return <div className={`ph-track ${i ? 'ph-b' : 'ph-a'}`} key={i}>
        <Button size="sm" disabled={!active} active={current} aria-label={t(current ? 'preview.pause' : 'preview.play', { name })}
                onClick={() => current ? pause() : play(i, source.current ? source.current.context.currentTime - started.current : position)}>
          <span aria-hidden="true">{current ? 'Ⅱ' : '▶'}</span>{name}
        </Button>
        <div className="rp-seek" style={{ '--p': 100 * Math.min(position / buffer.duration, 1) + '%' } as CSSProperties}>
          <Waveform peaks={peaks} buffer={null} scale={1} viewStart={0} viewEnd={1} color={i ? tokens.success : tokens.accent} />
          <input type="range" min={0} max={buffer.duration} step={0.01} value={position}
                 aria-label={t('preview.seek', { name })} onChange={e => {
                   const time = Number(e.target.value)
                   if (playing !== null) play(i, time)
                   else setPosition(time)
                 }} />
        </div>
        <span className="mono">{position.toFixed(1)} / {buffer.duration.toFixed(1)} s</span>
      </div>
    })}
  </section>
}

export function Phasing({ snap, active = true, onBusy }: {
  snap: Snapshot; active?: boolean; onBusy?: (busy: boolean) => void
}) {
  const live = isLinked(snap)
  const [before, setBefore] = useState<PhaseTake | null>(null)
  const [after, setAfter] = useState<PhaseTake | null>(null)
  const [run, setRun] = useState<Run | null>(null)
  const [progress, setProgress] = useState<Progress | null>(null)
  const [error, setError] = useState('')
  const [finishing, setFinishing] = useState(false)
  const [guide, setGuide] = useState(!snap.prefs.phasingGuideSeen)
  const bench = window.patchbay.leveling
  const player = useReference(live && active && !guide && !after)
  const { track, tracking, playing, phase, loading, analyzing, adding } = player
  const busy = !!run || tracking || !!phase || adding
  const listening = busy || playing
  const unavailable = !after && (loading || analyzing || !track)
  const source = track && referenceKey(track)
  useEffect(() => {
    if (!after) { setBefore(null); setError('') }
  }, [source])

  const guideButton = useRef<HTMLButtonElement>(null)

  function closeGuide() {
    setGuide(false)
    requestAnimationFrame(() => guideButton.current?.focus())
    if (!snap.prefs.phasingGuideSeen) {
      void act(() => window.patchbay.setPrefs({ phasingGuideSeen: true }))
        .catch((e: Error) => setError(message(e)))
    }
  }

  useEffect(() => {
    if (!live || !active || guide) return
    return bench.onEvent(e => { if (e.event === 'phase') setProgress(e) })
  }, [live, active, guide])

  async function perform(action: Run) {
    if (listening || !live || unavailable) return
    setError('')
    setProgress(null)
    setRun(action)
    onBusy?.(true)
    try {
      if (action === 'scan') {
        setBefore(null)
        player.cache.current.clear()
        player.setPosition(0)
        setBefore(await bench.phaseScan(stimulus(track)))
      } else if (action === 'apply' && before) {
        setAfter(await bench.phaseApply(before.token))
      } else if (action === 'undo' && after) {
        const result = await bench.phaseUndo(after.token)
        if (result.layoutChanged) setError(t('ph.layout'))
        setBefore(null)
        setAfter(null)
      }
    } catch (e) { setError(message(e as Error)) }
    finally { setRun(null); onBusy?.(false) }
  }

  return <main className="view phasing">
    {active && guide && <PhasingGuide onClose={closeGuide} />}
    <div className="ph-wrap" hidden={guide}>
      <header>
        <h1>{t('view.phasing')}</h1>
        <Button ref={guideButton} size="sm" variant="ghost" aria-haspopup="dialog" disabled={busy}
          onClick={() => setGuide(true)}>{t('tour.guide')}</Button>
        {before && <span className="mono">{before.preset} · {t('midi.scene')} {'ABCDEFGH'[before.scene]}</span>}
        <span className="grow" />
        {live && <>
          {after ? <Button disabled={!!run} onClick={() => {
            if (after.kept) setFinishing(true)
            else { setBefore(null); setAfter(null) }
          }}>{t('ph.finish')}</Button> :
            <Button disabled={listening || unavailable} variant={before && !before.measurementOnly ? 'ghost' : 'primary'}
                    onClick={() => void perform('scan')}>{t(before ? 'ph.rescan' : 'ph.scan')}</Button>}
        </>}
      </header>
      {live && active && !guide && !after && <>
        <ReferenceRiff player={player} busy={busy || analyzing || loading} running={!!run || adding}
          disabled={!!run || adding || tracking || unavailable || phase === 'stopping' || phase === 'restore'}
          onPlay={() => playing || phase ? player.stop() : void player.play(undefined, player.position, player.dry)} />
        {player.error && <p className="ph-error" role="alert">{player.error}</p>}
      </>}
      {error && <p className="ph-error" role="alert">{error}</p>}
      {run || !live || !before ? <Process run={run} progress={progress} live={live} /> : <>
        {(before.layoutChanged || after?.layoutChanged) && <p className="ph-error" role="status">{t('ph.cores')}</p>}
        <div className="ph-grid">
          <Matrix before={before} after={after} />
          <div className="ph-side">
            <Plan before={before} after={after} onRun={perform} disabled={listening || unavailable} />
            <Recordings before={before} after={after} active={active && !finishing && !guide && !listening} />
          </div>
        </div>
      </>}
      {finishing && <Dialog title={t('ph.finish')} onClose={() => setFinishing(false)} cardClassName="m-review">
        <div className="dialog-body"><p>{t('ph.discard')}</p></div>
        <ModalActions>
          <Button onClick={() => setFinishing(false)}>{t('ph.cancel')}</Button>
          <Button variant="primary" onClick={() => {
            setBefore(null)
            setAfter(null)
            setError('')
            setFinishing(false)
          }}>{t('ph.close')}</Button>
        </ModalActions>
      </Dialog>}
    </div>
  </main>
}
