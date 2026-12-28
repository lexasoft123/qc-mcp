import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, SegmentedControl } from '@singz/ui'
import type { CloudLane, CloudProduct as Product, RecordedDI, SampleState } from '@shared/types'
import { cleanError } from '../derive.js'
import { t } from '../i18n.js'
import { say } from '../store.js'
import { RiffTransport } from './RiffTransport.js'
import { builtIn, decode, localDIs, names as allRiffs, type Track } from './RiffPreview.js'
import { guitarDIs, maxCustomDIs, useSampler } from '../sampler.js'

type Phase = 'recall' | 'record' | 'live' | 'restore' | 'stopping'
const api = window.patchbay
const message = (e: unknown): string => cleanError(String(e)) || t('cs.failed')
const time = (s: number): string => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0')
function Elapsed(): React.JSX.Element {
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const start = performance.now()
    const timer = setInterval(() => setSeconds((performance.now() - start) / 1000), 1000)
    return () => clearInterval(timer)
  }, [])
  return <span aria-hidden className="mono"> · {time(seconds)}</span>
}

export function stimulus(track: Track): string | Float32Array[] {
  if (track.riff && guitarDIs.some(r => r === track.riff)) return track.riff
  return Array.from({ length: track.buffer.numberOfChannels }, (_, i) => track.buffer.getChannelData(i))
}

// Same keys as Leveling. Local files can share a name, so identify those by buffer.
export function referenceKey(track: Track): string | AudioBuffer {
  if (track.takeId) return 'di:' + track.takeId
  return track.legacy ? '' : track.riff ?? track.buffer
}

async function recordedTrack(take: RecordedDI): Promise<Track> {
  const decoded = await decode(take.audio, take.name)
  return { ...decoded, recorded: true, takeId: take.id ?? undefined }
}

export function useReference(live: boolean, selectPreset?: (id: string) => void) {
  const [tracks, setTracks] = useState<Track[]>([])
  const [index, setIndex] = useState(0)
  const [current, setCurrent] = useState<Product>()
  const [dry, setDry] = useState(false)
  const [phase, setPhase] = useState<Phase>()
  const [playing, setPlaying] = useState(false)
  const [all, setAll] = useState(false)
  const [loop, setLoop] = useState(false)
  const [volume, setVolume] = useState(30)
  const [position, setPosition] = useState(0)
  const [error, setError] = useState('')
  const [grids, setGrids] = useState<Record<string, CloudLane[]>>({})
  const cache = useRef(new Map<string, Track>())
  const pending = useRef(false)
  const stopMonitor = useRef<(() => void) | null>(null)
  const generation = useRef(0)
  const gain = useRef<GainNode | null>(null)
  const source = useRef<AudioBufferSourceNode | null>(null)
  const started = useRef(0)
  const track = tracks[index]
  const phasing = !selectPreset
  const [presetName, setPresetName] = useState('')
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const enabled = !phasing || live

  useEffect(() => {
    let closed = false
    if (!enabled) return
    setLoading(true)
    const saved = api.recordedDIs().then(takes => Promise.allSettled(takes.map(recordedTrack))).catch(() => {
      if (!closed) setError(t('cs.readTakes'))
      return []
    })
    const list = phasing ? api.leveling.riffs(true).catch(() => {
      if (!closed) setError(t('cs.readTakes'))
    }) : undefined
    const preset = phasing ? api.leveling.state().catch(() => undefined) : undefined
    const bundled = Promise.all((phasing ? allRiffs : guitarDIs).map(builtIn))
    Promise.all([bundled, saved, list, preset]).then(async ([items, takes, refs, state]) => {
      if (closed) return
      for (const result of takes) {
        if (result.status === 'fulfilled') items.push(result.value)
        else setError(t('cs.readTakes'))
      }
      if (refs?.legacyAudio) {
        try {
          const bytes = Uint8Array.from(atob(refs.legacyAudio), c => c.charCodeAt(0))
          items.push({ ...await decode(bytes.buffer, t('lvl.tp.yourTake')), legacy: true })
        } catch { if (!closed) setError(t('cs.readTakes')) }
      }
      if (closed) return
      if (phasing) {
        setPresetName(state?.name ?? '')
        // Refresh saved takes on return without dropping local WAVs or changing the scan source.
        const key = track ? referenceKey(track) : refs?.loaded ?? ''
        items.push(...tracks.filter(tr => !tr.riff && !tr.takeId && !tr.legacy))
        const i = items.findIndex(tr => referenceKey(tr) === key)
        setIndex(Math.max(0, i))
      }
      setTracks(items)
    }).catch(() => { if (!closed) setError(t('cs.failed')) }).finally(() => { if (!closed) setLoading(false) })
    const off = api.leveling.onEvent(e => {
      if (e.event === 'reamp' && pending.current) setPhase(prev => prev === 'stopping' ? prev : e.phase)
    })
    return () => {
      closed = true
      off()
      generation.current++
      stopMonitor.current?.()
      if (pending.current) void api.cloudCancel()
      if (source.current) source.current.onended = null
      if (gain.current) void (gain.current.context as AudioContext).close()
      gain.current = source.current = null
      cache.current.clear()
      setLoading(true)
      setPlaying(false)
      setPosition(0)
    }
  }, [phasing, enabled])

  useEffect(() => {
    if (!playing && phase !== 'live') return
    const id = setInterval(() => {
      if (phase === 'live' && gain.current) {
        setPosition(Math.max(0, gain.current.context.currentTime - started.current))
        return
      }
      const node = source.current
      if (node?.buffer) setPosition((node.context.currentTime - started.current) % node.buffer.duration)
    }, 60)
    return () => clearInterval(id)
  }, [playing, phase])

  function stop(): void {
    generation.current++
    if (source.current) {
      const node = source.current
      if (node.buffer) setPosition((node.context.currentTime - started.current) % node.buffer.duration)
      source.current.onended = null
      source.current.stop()
      source.current = null
    }
    if (pending.current) {
      stopMonitor.current?.()
      setPosition(0)
      setPhase('stopping')
      void api.cloudCancel()
    }
    setPlaying(false)
    setAll(false)
  }

  function select(i: number): void {
    stop()
    setIndex(i)
    setPosition(0)
    cache.current.clear()
    setError('')
  }

  async function recorded(take: RecordedDI): Promise<void> {
    const item = await recordedTrack(take)
    setTracks([...tracks, item])
    select(tracks.length)
    if (!take.id) setError(t('cs.saveFailed'))
    setDry(false)
  }

  async function add(files: File[]): Promise<void> {
    if (!files.length) return
    setAdding(true)
    try {
      const items = await localDIs(files, customCount)
      setTracks([...tracks, ...items])
      select(tracks.length)
    } catch { setError(t('preview.invalid')) }
    finally { setAdding(false) }
  }

  // Schedule stereo USB blocks on one clock. Only the last audible block releases the QC.
  function monitor(ctx: AudioContext, output: GainNode, token: number): () => void {
    const scheduled = new Set<AudioBufferSourceNode>()
    let next = 0
    const off = api.leveling.onEvent(e => {
      if (e.event !== 'reampAudio' || generation.current !== token) return
      try {
        const bytes = atob(e.pcm)
        if (!bytes.length || bytes.length % 8) throw Error(t('preview.invalid'))
        const pcm = new Float32Array(Uint8Array.from(bytes, c => c.charCodeAt(0)).buffer)
        const buffer = ctx.createBuffer(2, pcm.length / 2, 48000)
        const left = buffer.getChannelData(0), right = buffer.getChannelData(1)
        for (let i = 0; i < buffer.length; i++) {
          left[i] = pcm[2 * i]
          right[i] = pcm[2 * i + 1]
        }
        const node = ctx.createBufferSource()
        node.buffer = buffer
        node.connect(output)
        node.onended = () => {
          scheduled.delete(node)
          if (e.last && generation.current === token) {
            setPhase('restore')
            api.cloudPlayed(e.request)
          }
        }
        if (!next) {
          started.current = ctx.currentTime + 0.12
          setPhase('live')
        }
        if (next <= ctx.currentTime) next = ctx.currentTime + 0.12
        node.start(next)
        scheduled.add(node)
        next += buffer.duration
      } catch (e) {
        stop()
        setError(message(e))
      }
    })
    return () => {
      off()
      for (const node of scheduled) {
        node.onended = null
        node.stop()
      }
      scheduled.clear()
    }
  }

  async function play(product: Product | undefined, at = 0, raw = false, queue?: Product[]): Promise<void> {
    if (pending.current || !track || (!raw && !product && !phasing)) return
    stop()
    const token = generation.current
    // Reserve playback across AudioContext.resume() so a scan cannot start in the gap.
    if (phasing) setPlaying(true)
    setCurrent(product)
    if (product && !raw) selectPreset?.(product.productId)
    setDry(raw)
    setAll(!!queue)
    setError('')
    if (queue) setLoop(false)
    const finish = (): void => {
      setPosition(0)
      if (queue?.length) void play(queue[0], 0, false, queue.slice(1))
      else { setPlaying(false); setAll(false) }
    }
    let ownsReamp = false
    try {
      if (!gain.current) {
        const ctx = new AudioContext({ sampleRate: 48000 })
        gain.current = ctx.createGain()
        gain.current.gain.value = volume / 100
        gain.current.connect(ctx.destination)
      }
      const ctx = gain.current.context as AudioContext
      await ctx.resume()
      if (generation.current !== token) return
      let take = track
      if (!raw) {
        const id = product?.productId ?? ''
        if (phasing && !at) cache.current.clear()
        const cached = cache.current.get(id)
        if (cached) take = cached
        else {
          if (phasing) setPlaying(false)
          setPhase(phasing ? 'record' : 'recall')
          ownsReamp = pending.current = true
          setPosition(0)
          stopMonitor.current = monitor(ctx, gain.current, token)
          const result = await api.cloudReamp(product?.productId ?? null, stimulus(track))
          if (!result || generation.current !== token) return
          take = await decode(result.audio, product?.name ?? presetName, undefined, 61.01)
          if (generation.current !== token) return
          // Keep memory bounded even for a playlist of minute-long stereo WAVs.
          if (cache.current.size >= 4) cache.current.delete(cache.current.keys().next().value!)
          cache.current.set(id, take)
          if (product) setGrids(prev => ({ ...prev, [id]: result.grid }))
          // The first pass was already heard. A loop continues from the cached recording.
          if (queue || !loop) {
            release()
            finish()
            return
          }
          at = 0
        }
      }
      const node = ctx.createBufferSource()
      node.buffer = take.buffer
      node.loop = !queue && loop
      node.connect(gain.current)
      node.onended = () => {
        if (source.current !== node) return
        source.current = null
        finish()
      }
      const offset = at < take.buffer.duration ? at : 0
      started.current = ctx.currentTime - offset
      source.current = node
      node.start(0, offset)
      setPosition(offset)
      setPlaying(true)
    } catch (e) {
      if (token === generation.current) {
        setPlaying(false)
        setError(message(e))
      } else say(message(e), true)
      setAll(false)
    } finally {
      if (ownsReamp) release()
    }

    function release(): void {
      stopMonitor.current?.()
      stopMonitor.current = null
      ownsReamp = pending.current = false
      setPhase(undefined)
      if (!source.current) setPosition(0)
    }
  }

  function changeMode(raw: boolean, product?: Product): void {
    if (pending.current || raw === dry) return
    const buffer = raw ? track : cache.current.get(product?.productId ?? '')
    // An unprocessed preset cannot seek. Wait for an explicit Play before recalling the QC.
    const at = buffer ? Math.min(position, Math.max(0, buffer.buffer.duration - 0.01)) : 0
    if (playing && buffer) void play(product, at, raw)
    else { stop(); setDry(raw); setPosition(at) }
  }

  const cue = useCallback((p: Product | undefined) => {
    if (!pending.current && !source.current) { setCurrent(p); setPosition(0); setDry(false) }
  }, [])

  const recorder = useSampler(live, recorded)
  const [facts, setFacts] = useState<{ track: Track; info?: SampleState }>()
  useEffect(() => {
    if (!live || !track || loading) return
    let closed = false
    void api.cloudDIInfo(stimulus(track)).then(info => {
      if (!closed) setFacts({ track, info })
    }).catch(() => {
      // A waveform from the decoded WAV remains usable without loudness data.
      if (!closed) setFacts({ track })
    })
    return () => { closed = true }
  }, [live, track, loading])
  const analyzing = live && !!track && facts?.track !== track
  const tracking = recorder.state === 'armed' || recorder.state === 'recording' || recorder.transitioning
  const customCount = tracks.filter(tr => !tr.riff && !tr.legacy).length
  const full = customCount >= maxCustomDIs

  return { recorder, facts, analyzing, tracking, live, phasing, presetName, loading, adding, full,
    tracks, index, current, phase, position, playing, all, dry, track, error, grids, cache, setError, setGrids,
    cue, play, stop, select, add, changeMode, setPosition, loop, volume,
    toggleLoop() {
      if (source.current) source.current.loop = !loop
      setLoop(!loop)
    },
    setVolume(value: number) {
      setVolume(value)
      if (gain.current) gain.current.gain.value = value / 100
    },
    rename: (name: string) => setTracks(tracks.map(tr => tr === track ? { ...tr, name } : tr)),
    remove: () => { select(0); setTracks(tracks.filter((_, i) => i !== index)) } }
}

export function ReferenceRiff({ player, current, reading = false, busy, running, disabled, onPlay,
  phaseLabel, transfer, step }: {
  player: ReturnType<typeof useReference>
  current?: Product
  reading?: boolean
  busy: boolean
  running: boolean
  disabled: boolean
  onPlay: () => void
  phaseLabel?: string
  transfer?: boolean
  step?: (delta: number) => void
}) {
  const input = useRef<HTMLInputElement>(null)
  const { track, position, dry, playing, phase, recorder, facts, live, analyzing, full, phasing } = player
  const active = dry ? track : player.cache.current.get(current?.productId ?? '')
  const action = phase || transfer ? t('lvl.tp.stop') : playing ? t('cs.pause')
    : position > 0 && active ? t('cs.resume') : dry ? t('cs.playDry') : active && !phasing ? t('cs.replay') : t('cs.playQC')
  phaseLabel ||= phase ? t(`cs.${phase}`) : ''
  const duration = track?.buffer.duration ?? 0
  const mode = <SegmentedControl aria-label={t('cs.monitor')} disabled={busy || !track} value={dry ? 'dry' : 'preset'}
    options={[{ value: 'dry', label: t('cs.dry') }, { value: 'preset', label: t('cs.preset') }]}
    onChange={v => player.changeMode(v === 'dry', current)} />
  const preset = dry ? '' : current?.name ?? (phasing ? player.presetName || t('ph.current') : t('cs.choose'))
  const header = <div className="riff-head">
    <span className="eyebrow">{t('msd.riff')}</span>
    {mode}
    <strong title={preset}>{preset}</strong>
    {phaseLabel && <span className="cs-phase" role="status" title={phaseLabel}>{phaseLabel}{transfer && <Elapsed/>}</span>}
    {!transfer && <span className="mono">{time(Math.min(position, duration))} / {time(duration)}</span>}
    {!phasing && <>
      <Button icon size="sm" aria-label={t('cloud.previous')} disabled={busy || !step} onClick={() => step?.(-1)}>◀</Button>
      <Button icon size="sm" aria-label={t('cloud.next')} disabled={busy || !step} onClick={() => step?.(1)}>▶</Button>
    </>}
    <Button icon size="sm" aria-label={t('cs.loop')} title={t('cs.loop')} active={player.loop}
      disabled={busy || player.all} onClick={player.toggleLoop}>↻</Button>
    <input type="range" className="slider" value={player.volume} aria-label={t('preview.volume')}
      title={t('preview.volume') + ' ' + player.volume + '%'} onChange={e => player.setVolume(+e.target.value)} />
  </div>

  return <RiffTransport sampler={recorder} playing={playing}
    primary={live && !track?.recorded && !playing && !busy && !full}
    running={running || !!phase}
    onPlay={onPlay}
    reference={{
      placement: phasing ? 'bottom' : 'top',
      tracks: player.tracks, index: player.index, select: player.select,
      info: facts?.track === track ? facts?.info : undefined,
      header, position, playTitle: action, playDisabled: disabled,
      seek: active && !busy ? at => {
        if (playing) void player.play(current, at, dry)
        else player.setPosition(at)
      } : undefined,
      rename: player.rename, remove: player.remove,
      full, editingDisabled: busy || playing,
      canRecord: live && !!track && !playing && !reading && !analyzing && !player.loading,
      actions: <>
        {track && !track.riff && !track.takeId && !track.legacy && <Button size="sm" icon disabled={busy} aria-label={t('preview.remove', { name: track.name })}
              onClick={player.remove}>×</Button>}
        <Button icon size="sm" aria-label={t('preview.add')} title={t(full ? 'cs.full' : 'preview.add')}
          disabled={busy || !track || full} onClick={() => input.current?.click()}>＋</Button>
        <input ref={input} hidden type="file" accept=".wav" multiple onChange={e => {
          void player.add(Array.from(e.target.files ?? [])); e.target.value = ''
        }}/>
      </>
    }}
  />
}
