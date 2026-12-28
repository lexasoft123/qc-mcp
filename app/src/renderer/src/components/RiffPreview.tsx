import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { Button, Waveform } from '@singz/ui'
import { PlaybackIcon } from './Icons.js'
import { guitarDIs, maxCustomDIs } from '../sampler.js'
import { t } from '../i18n.js'

const synthetic = ['chords', 'chug', 'dynamics', 'lead', 'sweep'] as const
export const names = [...guitarDIs, ...synthetic]
const assets = import.meta.glob<string>('../generated-riffs/*.wav', { query: '?url&no-inline', import: 'default' })
export type Track = { name: string; legacy?: boolean; recorded?: boolean; takeId?: string; riff?: typeof names[number]; buffer: AudioBuffer; peaks: Float32Array }

export async function decode(bytes: ArrayBuffer, name: string, riff?: Track['riff'], maxSeconds = 60): Promise<Track> {
  const view = new DataView(bytes)
  if (view.getUint32(0) !== 0x52494646 || view.getUint32(8) !== 0x57415645) throw Error('WAV')
  const buffer = await new OfflineAudioContext(2, 1, 48000).decodeAudioData(bytes)
  if (buffer.duration > maxSeconds || buffer.numberOfChannels > 2) throw Error('DI')
  const peaks = new Float32Array(800)
  for (let ch = 0; ch < buffer.numberOfChannels; ch++) {
    const data = buffer.getChannelData(ch)
    for (let i = 0; i < data.length; i++) {
      const bucket = Math.floor(i * peaks.length / data.length)
      peaks[bucket] = Math.max(peaks[bucket], Math.abs(data[i]))
    }
  }
  // Use one −54…0 dB scale for the drawings. Playback always uses the untouched buffer.
  for (let i = 0; i < peaks.length; i++) {
    peaks[i] = Math.max(0, 1 + 20 * Math.log10(peaks[i]) / 54)
  }
  return { name, riff, buffer, peaks }
}

function detail(riff: Track['riff']): string {
  if (!riff) return t('preview.local')
  for (const kind of synthetic) {
    if (riff === kind) return t(`preview.${kind}`)
  }
  return riff.endsWith('Strat') ? t('preview.Strat') : t('preview.Les Paul')
}

export async function builtIn(riff: typeof names[number]): Promise<Track> {
  const url = await assets[`../generated-riffs/${riff}.wav`]()
  const response = await fetch(url)
  if (!response.ok) throw Error('WAV')
  return decode(await response.arrayBuffer(), riff[0].toUpperCase() + riff.slice(1), riff)
}

export async function localDIs(files: File[], existing: number): Promise<Track[]> {
  if (files.length + existing > maxCustomDIs) throw Error('limit')
  const added: Track[] = []
  for (const file of files) {
    if (file.size > 24 * 1024 * 1024) throw Error('size')
    added.push(await decode(await file.arrayBuffer(), file.name))
  }
  return added
}

export function RiffPreview(): React.JSX.Element {
  const [tracks, setTracks] = useState<Track[]>([])
  const [error, setError] = useState('')
  const [volume, setVolume] = useState(30)
  const [current, setCurrent] = useState(0)
  const [position, setPosition] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [queue, setQueue] = useState(false)
  const [loading, setLoading] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const gain = useRef<GainNode | null>(null)
  const source = useRef<AudioBufferSourceNode | null>(null)
  const started = useRef(0)

  useEffect(() => {
    let closed = false
    void Promise.all(names.map(builtIn)).then(items => {
      if (!closed) setTracks(items)
    }).catch(() => { if (!closed) setError(t('preview.unavailable')) })
    return () => {
      closed = true
      if (source.current) source.current.onended = null
      source.current = null
      if (gain.current) void (gain.current.context as AudioContext).close()
      gain.current = null
    }
  }, [])

  useEffect(() => {
    if (!playing) return
    const clock = setInterval(() => {
      if (source.current) setPosition(source.current.context.currentTime - started.current)
    }, 40)
    return () => clearInterval(clock)
  }, [playing])

  function pause(): void {
    if (source.current) {
      source.current.onended = null
      source.current.stop()
      source.current = null
    }
    setPlaying(false)
    setQueue(false)
  }

  function play(index: number, offset = 0, all = false): void {
    pause()
    setError('')
    try {
      if (!gain.current) {
        const ctx = new AudioContext()
        gain.current = ctx.createGain()
        gain.current.gain.value = volume / 100
        gain.current.connect(ctx.destination)
      }
      const ctx = gain.current.context as AudioContext
      const node = ctx.createBufferSource()
      node.buffer = tracks[index].buffer
      node.connect(gain.current)
      node.onended = () => {
        if (source.current !== node) return
        source.current = null
        if (all && index + 1 < tracks.length) play(index + 1, 0, true)
        else { pause(); setPosition(0) }
      }
      source.current = node
      started.current = ctx.currentTime - offset
      node.start(0, offset)
      setCurrent(index)
      setPosition(offset)
      setQueue(all)
      setPlaying(true)
      void ctx.resume().catch(() => {
        if (source.current === node) { pause(); setError(t('preview.unavailable')) }
      })
    } catch { pause(); setError(t('preview.unavailable')) }
  }

  async function add(files: File[]): Promise<void> {
    setLoading(true)
    setError('')
    try {
      const added = await localDIs(files, tracks.length - names.length)
      setTracks([...tracks, ...added])
    } catch { setError(t('preview.invalid')) }
    finally { setLoading(false) }
  }

  return (
    <section className="riff-preview" aria-label={t('preview.title')}>
      <div className="rp-tools">
        <Button size="sm" variant="primary" disabled={!tracks.length}
                onClick={() => {
                  if (queue) { pause(); setPosition(0) }
                  else play(0, 0, true)
                }}>
          <PlaybackIcon state={queue ? 'stop' : 'play'} />
          {t(queue ? 'preview.stop' : 'preview.all')}
        </Button>
        <Button size="sm" onClick={() => input.current?.click()} disabled={!tracks.length || loading || queue}>
          {t('preview.add')}
        </Button>
        <input hidden ref={input} type="file" accept=".wav" multiple onChange={e => {
          void add(Array.from(e.target.files ?? []))
          e.target.value = ''
        }}/>
        <span className="grow" />
        <label>{t('preview.volume')}
          <input type="range" className="slider" value={volume} aria-label={t('preview.volume')}
                 onChange={e => {
                   const value = Number(e.target.value)
                   setVolume(value)
                   if (gain.current) gain.current.gain.value = value / 100
                 }}/>
          <span className="mono">{volume}%</span>
        </label>
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="rp-list">
        {tracks.map(({ name, riff, peaks, buffer }, i) => {
          const active = current === i && playing
          const at = i === current ? position : 0
          const label = t(active ? 'preview.pause' : 'preview.play', { name })
          return (
            <div className={'rp-row' + (active ? ' active' : '')} key={i}>
              <Button icon size="sm" aria-label={label} title={label} variant={active ? 'primary' : 'ghost'}
                      onClick={() => active ? pause() : play(i, at)}><PlaybackIcon state={active ? 'pause' : 'play'} /></Button>
              <div className="rp-name">
                <strong title={name}>{name}</strong>
                <span>{detail(riff)}</span>
              </div>
              <div className="rp-seek" style={{ '--p': 100 * at / buffer.duration + '%' } as CSSProperties}>
                <Waveform peaks={peaks} buffer={null} scale={1} viewStart={0} viewEnd={1} color="#ffab49" />
                <input type="range" min={0} max={buffer.duration} step={0.01} value={at}
                       aria-label={t('preview.seek', { name })} onChange={e => {
                         const time = Number(e.target.value)
                         if (active) play(i, time, queue)
                         else { pause(); setCurrent(i); setPosition(time) }
                       }}/>
              </div>
              <span className="mono">{buffer.duration.toFixed(1)} s</span>
              {!riff && <Button icon size="sm" aria-label={t('preview.remove', { name })} onClick={() => {
                pause()
                setCurrent(0)
                setPosition(0)
                setTracks(tracks.filter((_, n) => n !== i))
              }}>×</Button>}
            </div>
          )
        })}
      </div>
      <p className="fine">{t('preview.note')}</p>
    </section>
  )
}
