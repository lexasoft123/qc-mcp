import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Button, LanguageSwitcher, ModalActions, SegmentedControl } from '@singz/ui'
import type { CloudLane, CloudSort, CloudProduct, CloudStatus, CloudPresetDetails, LiveOutput, LevelEvent, RecordedDI, SampleState, Snapshot } from '@shared/types'
import { favorites, readStars, saveStars, useCatalog, usePresetWindow } from '../cloudBrowser.js'
import { Dialog } from '../components/Dialog.js'
import { Alert, Check, Download, PlaybackIcon, Refresh, Star } from '../components/Icons.js'
import { RiffTransport } from '../components/RiffTransport.js'
import { builtIn, decode, localDIs, type Track } from '../components/RiffPreview.js'
import { cleanError, isLinked } from '../derive.js'
import { StartupTour } from '../components/StartupTour.js'
import { T, t } from '../i18n.js'
import { guitarDIs, maxCustomDIs, useSampler } from '../sampler.js'
import { act, say } from '../store.js'

const api = window.patchbay
type Product = CloudProduct
type TransferPhase = Extract<LevelEvent, { event: 'cloudPreview' }>['phase'] | 'cancelling'
type Transfer = { product: Product; phase: TransferPhase; open: boolean }
type Phase = 'recall' | 'record' | 'live' | 'restore' | 'stopping'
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

function stimulus(track: Track): string | Float32Array[] {
  return track.riff ?? Array.from({ length: track.buffer.numberOfChannels }, (_, i) => track.buffer.getChannelData(i))
}

const symbols: Record<number, [string, string]> = {
  0: ['#ff982e', 'M2 12 5 5h4l5 14h5l3-7'],
  1: ['#ff433e', 'M2 6h20v12H2zM2 13h20M18 10h.2M5 15.5h.2m3 0h.2m3 0h.2'],
  4: ['#32adff', 'M5 3v6m0 4v8M12 3v10m0 4v4M19 3v3m0 4v11M3 11h4m3 4h4m3-7h4'],
  5: ['#43ed65', 'M2 12q5-10 10 0t10 0M15 2h5l-2.5 4zM4 22h5l-2.5-4z'],
  6: ['#19e4dd', 'M2 4c3 0 2 16 5 16s2-16 5-16 2 16 5 16M7 4c3 0 2 16 5 16s2-16 5-16 2 16 5 16'],
  7: ['#6039ff', 'M2 12c2-13 4-13 6 0s4 13 6 0q2-9 4 0t4 0'],
  8: ['#19e4dd', 'M3 9h12v12H3zM3 9l6-6h12v12l-6 6M15 9l6-6M9 3v12h12M3 21l6-6'],
  9: ['#48d95a', 'M6 3h12l-1 18H7zM10 6v11h4V6'],
  12: ['#8872ff', 'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M11 12h2M3 3h.1M21 3h.1M3 21h.1M21 21h.1'],
  13: ['#fbda63', 'M8 5h9a5 5 0 0 1 0 10h-2M16 19H7a5 5 0 0 1 0-10h2M6 6l3 3-3 3M18 12l-3 3 3 3'],
  14: ['#b8b8b8', 'M9 3h6M5 6h14M3 9h18M2 12h20M3 15h18M5 18h14M9 21h6'],
  16: ['#dad9d7', 'M4 19V9m5 10V5m6 14v-7m5 7V3'],
  18: ['#ffda27', 'M3 2v20M3 12h18M3 20C14 20 10 4 21 4'],
  24: ['#2bd06b', 'M3 19l5-13h8l5 13'],
  27: ['#ed77ab', 'M4 7h12l-3-3m7 13H8l3 3M4 7a6 6 0 0 0 0 10M20 7a6 6 0 0 1 0 10'],
  29: ['#8872ff', 'M2 12h5l2-9 4 18 2-9h7']
}
const sameSymbol: Record<number, number> = { 2: 1, 3: 0, 19: 16, 20: 14, 21: 12, 32: 12, 33: 12 }

function BlockIcon({ block }: { block: CloudLane['blocks'][number] }): React.JSX.Element {
  const cat = block.category ?? -1
  const [color, path] = cat === 16 && (block.name === 'Gain' || block.name.endsWith(' Gate'))
    ? ['#dad9d7', 'M4 20 6 4Q7 1 8 4L8 12 17 6Q20 5 18 8L12 15 20 17Q23 19 20 20ZM4 20 8 12M4 20 12 15']
    : symbols[sameSymbol[cat] ?? cat] ?? ['#b2ada7', 'M4 12h16M12 4v16']
  return <svg viewBox="0 0 36 36" width="100%" height="100%" aria-hidden>
    <title>{block.name}</title>
    <rect x="1" y="1" width="34" height="34" rx="7" stroke={color} strokeWidth="2" fill="#060606"/>
    <path d={path} transform="translate(6 6)" fill="none" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
  </svg>
}

// Port IDs from GainCalInputPortParameter / GainCalOutputPortParameter. Cloud sends labels.
const inputPorts = ['', 'In 1', 'In 2', 'In 1/2', 'Ret 1', 'Ret 2', 'Ret 1/2', 'Prev', 'USB 5', 'USB 6', 'USB 7', 'USB 8', 'USB 5/6', 'USB 7/8', 'Side']
const outputPorts = ['', 'Out 1/2', 'Out 3/4', 'Send 1/2', 'Out 1', 'Out 2', 'Out 3', 'Out 4', 'Send 1', 'Send 2',
  'USB 5', 'USB 6', 'USB 7', 'USB 8', 'USB 5/6', 'USB 7/8', 'Row 3', 'Row 4', 'Row 3/4', 'Multi', 'USB 3', 'USB 4', 'USB 3/4']

function portLabel(value: number | string, ports: string[]): string {
  if (typeof value === 'number') return ports[value] ?? ''
  return value.replace(/^USB (input|output)/i, 'USB').replace(/^Input/, 'In').replace(/^Output/, 'Out')
    .replace(/^Return/, 'Ret').replace('Previous Row', 'Prev').replace('Multiple Outputs', 'Multi')
}

// A split feeds the start of the entire lower lane. A mixer takes its far end back up.
function Junction({ column, mix = false }: { column: number; mix?: boolean }): React.JSX.Element {
  const edge = mix ? 303 : 15
  const distance = 36 * (mix ? Math.max(0, 7 - column) : Math.min(8, column))
  const turn = distance ? 'V17 q0 5 -5 5 H5 q-5 0 -5 5' : ''
  return <g transform={`translate(${edge} 0) scale(${mix ? -1 : 1} 1)`}>
    <path d={`M${distance} 0 ${turn} V39 q0 5 5 5`} fill="none" stroke="currentColor" strokeWidth="1.5"/>
    <circle cx={distance} r="2.8" fill="currentColor"/>
  </g>
}

const Grid = memo(function Grid({ lanes, details = false }: { lanes: CloudLane[]; details?: boolean }): React.JSX.Element {
  const outputs = details ? lanes.map(l => portLabel(l.output, outputPorts)) : []
  return <svg className="cs-grid" viewBox={details ? '-42 0 402 176' : '10 0 298 176'} role="img" aria-label={t('cs.grid')}>
    {lanes.map((lane, row) => {
      const parent = lanes[row - 1]?.splits
      const fromSplit = parent?.some(([split]) => split >= 0)
      const toMixer = parent?.some(([, mix]) => mix >= 0)
      const prev = row >= 2 && (outputs.includes('Row 3/4') || outputs.includes('Row ' + (row + 1)))
      const active = lane.input || lane.output || fromSplit || toMixer || lane.blocks.length || lane.splits.length
      return <g key={row} transform={`translate(0 ${row * 44 + 22})`} fontSize="12" fontWeight="500" fill="currentColor">
        {details && <>
          {!fromSplit && <text x="9" y="4" textAnchor="end">{portLabel(lane.input, inputPorts) || (prev ? 'Prev' : '')}</text>}
          {!toMixer && <text x="309" y="4">{outputs[row]}</text>}
        </>}
        <path d={`M${fromSplit ? 20 : 15} 0H${toMixer ? 298 : 303}`} stroke="currentColor" strokeWidth="1.5"
          opacity={active ? 1 : 0.3} strokeDasharray={active ? undefined : '3 3'}/>
        {row < 3 && lane.splits.map(([split, mix], i) => <g key={i}>
          {split >= 0 && <Junction column={split}/>}
          {mix >= 0 && <Junction column={mix} mix/>}
        </g>)}
        {lane.blocks.map(block => <svg key={block.slot} x={19 + block.slot * 36} y="-14" width="28" height="28">
          <BlockIcon block={block}/>
        </svg>)}
      </g>
    })}
  </svg>
})

async function recordedTrack(take: RecordedDI): Promise<Track> {
  const decoded = await decode(take.audio, take.name)
  return { ...decoded, recorded: true, takeId: take.id ?? undefined }
}

function useAudition(selectPreset: (id: string) => void) {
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

  useEffect(() => {
    let closed = false
    const saved = api.recordedDIs().then(takes => Promise.allSettled(takes.map(recordedTrack))).catch(() => {
      if (!closed) setError(t('cs.readTakes'))
      return []
    })
    Promise.all([Promise.all(guitarDIs.map(builtIn)), saved]).then(([items, takes]) => {
      if (closed) return
      for (const result of takes) {
        if (result.status === 'fulfilled') items.push(result.value)
        else setError(t('cs.readTakes'))
      }
      setTracks(items)
    }).catch(() => setError(t('cs.failed')))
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
    }
  }, [])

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
    try {
      const items = await localDIs(files, tracks.length - guitarDIs.length)
      setTracks([...tracks, ...items])
      select(tracks.length)
    } catch { setError(t('preview.invalid')) }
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
    if (pending.current || !track || (!raw && !product)) return
    stop()
    const token = generation.current
    setCurrent(product)
    if (product && !raw) selectPreset(product.productId)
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
      if (!raw && product) {
        const id = product.productId
        const cached = cache.current.get(id)
        if (cached) take = cached
        else {
          setPhase('recall')
          ownsReamp = pending.current = true
          setPosition(0)
          stopMonitor.current = monitor(ctx, gain.current, token)
          const result = await api.cloudReamp(id, stimulus(track))
          if (!result || generation.current !== token) return
          take = await decode(result.audio, product.name, undefined, 61.01)
          if (generation.current !== token) return
          // Keep memory bounded even for a playlist of minute-long stereo WAVs.
          if (cache.current.size >= 4) cache.current.delete(cache.current.keys().next().value!)
          cache.current.set(id, take)
          setGrids(prev => ({ ...prev, [id]: result.grid }))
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
      if (token === generation.current) setError(message(e))
      else say(message(e), true)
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
    const buffer = raw ? track : product && cache.current.get(product.productId)
    // An unprocessed preset cannot seek. Wait for an explicit Play before recalling the QC.
    const at = buffer ? Math.min(position, Math.max(0, buffer.buffer.duration - 0.01)) : 0
    if (playing && buffer) void play(product, at, raw)
    else { stop(); setDry(raw); setPosition(at) }
  }

  const cue = useCallback((p: Product | undefined) => {
    if (!pending.current && !source.current) { setCurrent(p); setPosition(0); setDry(false) }
  }, [])

  return { tracks, index, current, phase, position, playing, all, dry, track, error, grids, cache, setError, setGrids,
    cue, play, stop, select, add, recorded, changeMode, setPosition, loop, volume,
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


function PresetsGuide({ onClose }: { onClose: () => void }) {
  const [index, setIndex] = useState(0)
  const steps = [
    ['browse', '.cs-tools .mode-seg'],
    ['search', '.cloud-form'],
    ['details', '.cs-details-toggle'],
    ['live', '.cs-live'],
    ['riff', '.cs-reference .xport-facts'],
    ['record', '.cs-reference .rec'],
    ['play', '.cs-reference .play'],
    ['compare', '.riff-head .mode-seg'],
    ['keep', '.cs-previews']
  ] as const
  const [id, target] = steps[index]
  return <StartupTour index={index} total={steps.length} target={'.cs-view ' + target}
    title={t(`cs.help.${id}`)} onStep={setIndex} onFinish={onClose}>
    <T k={`cs.help.${id}.body`} />
  </StartupTour>
}

export function CloudSampler({ snap, status, signIn, expired }: {
  snap: Snapshot; status: CloudStatus | null; signIn: (afterLogin?: () => void) => void; expired: (message: string) => void
}): React.JSX.Element {
  const live = isLinked(snap)
  const [guide, setGuide] = useState(!snap.prefs.presetsGuideSeen)
  const guideButton = useRef<HTMLButtonElement>(null)
  const [liveMode, setLiveMode] = useState(false)
  const [output, setOutput] = useState<LiveOutput>(19)
  useEffect(() => {
    if (!liveMode) return
    return () => { void api.cloudOutput(null).catch(e => say(message(e), true)) }
  }, [liveMode])
  const [cloudSource, setCloudSource] = useState(!live)
  const online = cloudSource && !!status?.authenticated
  const [downloads, setDownloads] = useState<Product[]>([])
  const [reading, setReading] = useState(live)
  const [refresh, setRefresh] = useState(0)
  const [sort, setSort] = useState<CloudSort>('popular')
  const [query, setQuery] = useState('')
  const [starred, setStarred] = useState(false)
  const [stars, setStars] = useState(readStars)
  const [queued, setQueued] = useState<string[]>([])
  const [queueing, setQueueing] = useState(false)
  const [confirm, setConfirm] = useState<Product>()
  const [selected, setSelected] = useState<string>()
  const [showDetails, setShowDetails] = useState(false)
  const [descriptions, setDescriptions] = useState<Record<string, Exclude<CloudPresetDetails, { error: string }>>>({})
  const [tag, setTag] = useState('')
  const [failure, setFailure] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const [operation, setOperation] = useState<'opening' | 'removing' | 'keeping' | 'routing'>()
  const [transfer, setTransfer] = useState<Transfer>()
  const preparing = useRef<AbortController | null>(null)
  const [review, setReview] = useState(false)
  const [request, setRequest] = useState<{ p: Product; action: 'prepare' | 'remove' }>()
  const player = useAudition(setSelected)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  // App keys this view by device and daemon. A late reply must never play on
  // a replacement session or start audio after Stop, sign-out or navigation.
  useEffect(() => () => preparing.current?.abort(), [status?.email, status?.authenticated, live])

  function updateDownloads(rows: Product[]): void {
    const latest = new Map(rows.map(row => [row.productId, row]))
    const stale = downloads.filter(p => {
      const row = latest.get(p.productId)
      return !row || row.deviceDate !== p.deviceDate || row.name !== p.name
    })
    if (stale.length) {
      const grids = { ...player.grids }
      for (const { productId } of stale) {
        player.cache.current.delete(productId)
        delete grids[productId]
      }
      player.setGrids(grids)
    }
    setQueued(ids => ids.filter(id => !latest.has(id)))
    setDownloads(rows)
  }

  useEffect(() => api.leveling.onEvent(e => {
    if (e.event !== 'cloudCollected') return
    // The local recording still plays instantly after its QC copy is gone.
    setDownloads(rows => rows.filter(row => row.productId !== e.productId))
    setQueued(ids => ids.filter(id => id !== e.productId))
  }), [])

  // Dispatch the display-only snapshot before the meter starts reading the QC.
  useEffect(() => {
    let closed = false
    setFailure('')
    setReading(live)
    if (!live) { setDownloads([]); return }
    if (!refresh) {
      void api.cloudDownloads('snapshot').then(rows => {
        if (!closed && rows.length) setDownloads(rows)
      }).catch(() => undefined)
    }
    void api.cloudDownloads(refresh > 0).then(rows => {
      if (!closed) updateDownloads(rows)
    }).catch(e => {
      if (!closed) { setDownloads([]); setFailure(message(e)) }
    }).finally(() => {
      if (!closed) setReading(false)
      closed = true
    })
    return () => { closed = true }
  }, [live, refresh])
  const recorder = useSampler(live, player.recorded)
  const [facts, setFacts] = useState<{ track: Track; info?: SampleState }>()
  useEffect(() => {
    const track = player.track
    if (!live || !track) return
    let closed = false
    void api.cloudDIInfo(stimulus(track)).then(info => {
      if (!closed) setFacts({ track, info })
    }).catch(() => {
      // A waveform from the decoded WAV remains usable without loudness data.
      if (!closed) setFacts({ track })
    })
    return () => { closed = true }
  }, [live, player.track])
  const analyzing = live && !!player.track && facts?.track !== player.track
  const tracking = recorder.state === 'armed' || recorder.state === 'recording' || recorder.transitioning
  const full = player.tracks.length >= guitarDIs.length + maxCustomDIs
  const browsingLocked = !!operation || tracking
  const busy = browsingLocked || analyzing || !!transfer || !!player.phase
  const canPlay = live && !analyzing && !reading && !failure && !!player.track
  const browsing = online && !starred
  const catalog = useCatalog(browsing, status?.email, query, sort, tag, refresh, expired)
  const list = useMemo(() => {
    if (online) return starred ? favorites(stars, query, sort) : catalog.rows
    return downloads.filter(p => (!starred || stars.has(p.productId)) && [p.name, '@' + (p.authorUsername || '')]
      .some(field => field.toLowerCase().includes(query.trim().toLowerCase())))
  }, [online, starred, stars, query, sort, downloads, catalog.rows])
  const tags = useMemo(() => [...new Set([tag, ...list.flatMap(p => p.tags || [])])]
    .filter(value => value && (!browsing || !/[\s#\0]/.test(value))).sort(), [list, tag, browsing])
  const products = useMemo(() => browsing || !tag ? list : list.filter(p => p.tags?.includes(tag)), [browsing, list, tag])
  const total = browsing ? catalog.total ?? products.length : products.length
  const viewport = usePresetWindow(products, JSON.stringify([online, starred, query, sort, tag, refresh]), catalog)
  const synced = useMemo(() => new Map(downloads.map(p => [p.productId, p])), [downloads])
  const previews = downloads.filter(p => p.temporary)
  useEffect(() => { if (!previews.length) setReview(false) }, [previews.length])
  const ready = useMemo(() => canPlay ? products.filter(p => synced.has(p.productId)) : [], [canPlay, products, synced])
  const custom = player.index >= guitarDIs.length
  const selectedProduct = useMemo(() => products.find(p => p.productId === selected) ?? products[0], [products, selected])
  const current = transfer?.product ?? (player.current && (busy || player.playing || products.some(p => p.productId === player.current?.productId))
    ? player.current : selectedProduct)

  useEffect(() => {
    setDescriptions({})
    setQueued([])
  }, [status?.email, status?.authenticated])

  function search(text: string): void {
    if (player.all) player.stop()
    if (!busy) player.cue(undefined)
    setQuery(text)
  }

  const waiting = online ? catalog.loading && !products.length : reading && !downloads.length
  const details = showDetails && !waiting && selectedProduct ? selectedProduct : undefined
  const qcGrid = (p: Product) => player.grids[p.productId] ??
    (synced.get(p.productId)?.gridSource === 'qc' ? synced.get(p.productId)?.grid : undefined)
  const layout = (p: Product) => qcGrid(p) ?? descriptions[p.productId]?.grid ?? p.grid
  const grid = details && layout(details)
  const unlisted = grid?.flatMap(lane => lane.blocks.filter(b => b.unlistedCapture).map(b => b.name))
  const info = details && descriptions[details.productId]
  const pageRows = online ? viewport.visible : reading ? undefined : downloads
  const requests = useMemo(() => new Map<string, Promise<CloudPresetDetails>>(),
    [status?.authenticated, status?.email, refresh, online, query, sort, tag, starred, downloads])
  useEffect(() => {
    if (!status?.authenticated || !pageRows?.length) return
    let closed = false
    // One read at a time. Reprioritize the selected row without duplicating
    // requests when filters or the details panel change during a page load.
    const first = details?.productId
    const priority = new Set(viewport.visible.map(p => p.productId))
    const rank = (p: Product) => p.productId === first ? 0 : priority.has(p.productId) ? 1 : 2
    const timer = setTimeout(async () => {
      for (const p of (details ? [details, ...pageRows.filter(p => p !== details)] : [...pageRows]).sort((a, b) => rank(a) - rank(b))) {
        const id = p.productId
        if (closed) return
        if (descriptions[id] || (id !== first && p.grid && !p.gridStale)) continue
        const request = requests.get(id) ?? api.cloudPresetDetails(id)
        requests.set(id, request)
        const result = await request.catch(() => ({ error: t('cloud.detailFailed') } as CloudPresetDetails))
        if (closed) return
        if ('error' in result) {
          if (id === first) {
            if (result.signInRequired) expired(result.error)
            else say(result.error, true)
          }
          if (result.signInRequired || result.rateLimited) return
          requests.delete(id)
        } else setDescriptions(prev => ({ ...prev, [id]: result }))
      }
    }, 180)
    return () => { closed = true; clearTimeout(timer) }
  }, [requests, details?.productId, pageRows])

  function closeGuide(): void {
    setGuide(false)
    requestAnimationFrame(() => guideButton.current?.focus())
    if (!snap.prefs.presetsGuideSeen) {
      void act(() => api.setPrefs({ presetsGuideSeen: true })).catch(e => player.setError(message(e)))
    }
  }

  function selectPreset(p: Product): void {
    if (liveMode) {
      void openOnQC(p)
      return
    }
    setSelected(p.productId)
    setShowDetails(true)
    if (!busy && !reading) player.cue(p)
  }

  async function changeOutput(value: LiveOutput): Promise<void> {
    if (busy || value === output) return
    setOperation('routing')
    player.setError('')
    try {
      await api.cloudOutput(value)
      setOutput(value)
    } catch (e) { player.setError(message(e)) }
    finally { setOperation(undefined) }
  }

  function toggleLive(): void {
    setLiveMode(!liveMode)
    if (!liveMode && selectedProduct) void openOnQC(selectedProduct, true)
    else player.stop()
  }

  async function openOnQC(p: Product, inLiveMode = liveMode): Promise<void> {
    if (busy || reading || failure || !live) return
    if (!synced.has(p.productId)) {
      if (inLiveMode) await prepare(p, true, output)
      else setRequest({ p, action: 'prepare' })
      return
    }
    player.stop()
    player.cue(p)
    player.setError('')
    setSelected(p.productId)
    await recall(p, inLiveMode ? output : undefined)
  }

  async function recall(p: Product, port?: LiveOutput): Promise<void> {
    setOperation('opening')
    try {
      const lanes = await api.cloudOpen(p.productId, port)
      player.setGrids(prev => ({ ...prev, [p.productId]: lanes }))
      say(t('cs.opened', { name: p.name }))
    } catch (e) { player.setError(message(e)) }
    finally { setOperation(undefined) }
  }

  function markQueued(id: string): void {
    setQueued(ids => ids.includes(id) ? ids : [...ids, id])
  }

  async function prepare(p: Product, open = false, port?: LiveOutput): Promise<void> {
    if (!online || !live || failure || reading || (!open && !canPlay) || busy || preparing.current) return
    setRequest(undefined)
    player.stop()
    player.cue(p)
    player.setError('')
    setSelected(p.productId)
    const controller = new AbortController()
    preparing.current = controller
    const { signal } = controller
    const show = (phase: TransferPhase): void => setTransfer({ product: p, phase, open })
    show('checking')
    const off = api.leveling.onEvent(e => {
      if (e.event !== 'cloudPreview' || e.productId !== p.productId || signal.aborted) return
      show(e.phase)
      // Stop only cancels the audition. The QC can still finish a submitted transfer.
      if (e.phase === 'syncing' || e.phase === 'waiting') markQueued(p.productId)
    })
    signal.onabort = () => {
      show('cancelling')
      void api.cloudCancel().catch(e => say(message(e), true))
    }
    try {
      const rows = await api.cloudManage(p.productId, open ? 'prepareOpen' : 'prepare', true)
      if (!mounted.current || signal.aborted) return
      updateDownloads(rows)
      const copy = rows.find(row => row.productId === p.productId)
      if (!copy) {
        markQueued(p.productId)
        player.setError(t('cs.progress', { name: p.name }))
      } else if (open) void recall(copy, port)
      else void player.play(copy)
    } catch (e) {
      if (!signal.aborted) player.setError(message(e))
    } finally {
      off()
      preparing.current = null
      setTransfer(undefined)
    }
  }

  async function manage(p: Product, action: 'keep' | 'remove'): Promise<void> {
    if (busy || reading) return
    setRequest(undefined)
    setReview(false)
    if (action === 'remove') player.stop()
    player.setError('')
    setOperation(action === 'keep' ? 'keeping' : 'removing')
    try {
      const rows = await api.cloudManage(p.productId, action, true)
      if (!mounted.current) return
      updateDownloads(rows)
      if (action === 'remove') {
        if (current?.productId === p.productId) player.cue(undefined)
        setQueued(ids => ids.filter(id => id !== p.productId))
      }
    } catch (e) { player.setError(message(e)) }
    finally { setOperation(undefined) }
  }

  function revision(p: Product) {
    const id = p.productId
    const copy = synced.get(id)
    const updated = Date.parse(descriptions[id]?.updated ?? p.updated ?? '')
    const state = descriptions[id]?.downloadState ?? p.downloadState
    const queuedHere = !copy && (queued.includes(id) || state === 'marked_as_download')
    const newer = copy?.deviceDate && Number.isFinite(updated)
      ? Math.floor(updated / 1000) > Math.floor(copy.deviceDate / 1000) : undefined
    const label = transfer?.product.productId === id ? `cs.${transfer.phase}` as const
      : reading && copy ? 'cs.checking' : copy ? (copy.temporary ? 'cs.temporary' : 'cs.device')
      : queuedHere ? 'cs.queued' : state === 'downloaded' ? 'cs.downloaded'
        : state === 'in_download_history' ? 'cs.history' : 'cs.notLocal'
    return { copy, updated, queuedHere, newer, label: t(label) }
  }

  async function enqueue(p: Product): Promise<void> {
    setQueueing(true)
    try {
      const response = await api.cloudQueue(p.productId)
      if ('error' in response) say(response.error, true)
      else { markQueued(p.productId); say(t('cs.sync')) }
    } catch (e) { say(message(e), true) }
    finally { setConfirm(undefined); setQueueing(false) }
  }

  const { phase, playing, dry, track, position } = player
  const local = !!current && synced.has(current.productId)
  const cached = current && player.cache.current.get(current.productId)
  const active = dry ? track : cached
  const needsDownload = !dry && current && !local && !cached
  const disabled = transfer ? transfer.phase === 'cancelling' : tracking || analyzing || !!operation || !track || phase === 'stopping' || phase === 'restore' ||
    (!playing && !phase && !dry && (!current || !canPlay || (!local && !online)))
  const action = phase || transfer ? t('lvl.tp.stop') : playing ? t('cs.pause')
    : position > 0 && active ? t('cs.resume') : dry ? t('cs.playDry') : cached ? t('cs.replay') : t('cs.playQC')
  const toggle = (): void => {
    if (disabled) return
    if (transfer) preparing.current?.abort()
    else if (playing || phase) player.stop()
    else if (needsDownload) void prepare(current)
    else void player.play(current, position, dry)
  }
  const step = (delta: number): void => {
    const index = ready.findIndex(p => p.productId === current?.productId)
    const next = index < 0 ? 0 : (index + delta + ready.length) % ready.length
    void player.play(ready[next])
  }
  const duration = track?.buffer.duration ?? 0
  const mode = <SegmentedControl aria-label={t('cs.monitor')} disabled={busy || !track} value={dry ? 'dry' : 'preset'}
    options={[{ value: 'dry', label: t('cs.dry') }, { value: 'preset', label: t('cs.preset') }]}
    onChange={v => player.changeMode(v === 'dry', current)} />
  const phaseLabel = transfer ? t(`cs.${transfer.phase}`) : operation ? t(`cs.${operation}`) : phase ? t(`cs.${phase}`) : ''
  const preset = dry ? '' : current?.name ?? t('cs.choose')
  const header = <div className="riff-head">
    <span className="eyebrow">{t('msd.riff')}</span>
    {mode}
    <strong title={preset}>{preset}</strong>
    {phaseLabel && <span className="cs-phase" role="status" title={phaseLabel}>{phaseLabel}{transfer && <Elapsed/>}</span>}
    {!transfer && <span className="mono">{time(Math.min(position, duration))} / {time(duration)}</span>}
    <Button icon size="sm" aria-label={t('cloud.previous')} disabled={busy || !ready.length} onClick={() => step(-1)}>◀</Button>
    <Button icon size="sm" aria-label={t('cloud.next')} disabled={busy || !ready.length} onClick={() => step(1)}>▶</Button>
    <Button icon size="sm" aria-label={t('cs.loop')} title={t('cs.loop')} active={player.loop}
      disabled={busy || player.all} onClick={player.toggleLoop}>↻</Button>
    <input type="range" className="slider" value={player.volume} aria-label={t('preview.volume')}
      title={t('preview.volume') + ' ' + player.volume + '%'} onChange={e => player.setVolume(+e.target.value)} />
  </div>

  const error = player.error || failure
  const revisionInfo = details && revision(details)
  // The UIKit picker builds every option even while closed. Keep it out of playback updates.
  const { cue, all } = player
  const tagPicker = useMemo(() => tags.length > 0 && <LanguageSwitcher className="cs-picker" align={online ? 'end' : 'start'} size="sm" aria-label={t('cloud.captureTags')}
    value={tag} disabled={browsingLocked || all}
    options={[{ value: '', label: t('cs.tags') }, ...tags.map(value => ({ value, label: value }))]}
    onChange={value => { if (!busy) cue(undefined); setTag(value) }}/>,
  [tags, online, tag, browsingLocked, all, busy, cue, snap.locale])
  return <section className="view cs-view">
    {guide && <PresetsGuide onClose={closeGuide} />}
    <div className="cs-tools">
      <h2>{t('cs.title')}</h2>
      <Button ref={guideButton} className="cs-guide" size="sm" aria-haspopup="dialog"
        disabled={browsingLocked || !!transfer || !!player.phase || player.playing}
        onClick={() => setGuide(true)}>{t('tour.guide')}</Button>
      <SegmentedControl aria-label={t('cs.source')} value={online ? 'cloud' : 'device'} disabled={browsingLocked || player.all}
        options={[{ value: 'device', label: t('cs.device') }, { value: 'cloud', label: t('cloud.button') }]}
        onChange={v => {
          const changeSource = (): void => { setCloudSource(v === 'cloud'); setTag(''); setStarred(false); search('') }
          if (v === 'cloud' && !status?.authenticated) signIn(changeSource)
          else changeSource()
        }}/>
      <Button className="cs-live" size="sm" active={liveMode} title={t('cs.liveHint')} disabled={!live || busy || reading || !!failure}
        onClick={toggleLive}>{t('cs.liveMode')}</Button>
      <form className="cloud-form" onSubmit={e => e.preventDefault()}>
        <input type="search" maxLength={120} value={query} disabled={browsingLocked} onChange={e => search(e.target.value)}
          aria-label={t('cs.search')} placeholder={t(online ? 'cs.cloudSearch' : 'cs.search')}/>
      </form>
      {!online && tagPicker}
      {(guide || !!previews.length) && <Button className="cs-previews" size="sm" disabled={guide || busy || reading} title={t('cs.previews')}
        aria-label={t('cs.previews')} onClick={() => setReview(true)}>◷ {previews.length}</Button>}
      <Button icon size="sm" active={starred} aria-label={t('cs.stars')} title={t('cs.stars')} disabled={browsingLocked || player.all}
        onClick={() => { if (!busy) player.cue(undefined); setStarred(!starred); setTag('') }}><Star filled={starred}/></Button>
      <Button icon size="sm" aria-label={t('cs.refresh')} title={t('cs.refresh')} disabled={!live || busy || reading || player.all}
        onClick={() => { player.stop(); player.cue(undefined); player.cache.current.clear(); player.setGrids({}); setDescriptions({}); player.setError(''); setRefresh(v => v + 1) }}><Refresh/></Button>
      <Button className="cs-details-toggle" icon size="sm" active={showDetails} aria-label={t('cs.details')} aria-expanded={showDetails}
        title={t('cs.details')} onClick={() => setShowDetails(!showDetails)}>
        <svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden>
          <rect x="1.5" y="3" width="17" height="14" rx="2.5"/><path d="M12 3v14"/><path d="M14 5h3v10h-3z" fill="currentColor" stroke="none"/>
        </svg>
      </Button>
      <Button size="sm" disabled={!player.all && (busy || !ready.length)}
        title={t('cs.playSynced')} onClick={() => {
          if (player.all) player.stop()
          else void player.play(ready[0], 0, false, ready.slice(1))
        }}><PlaybackIcon state={player.all ? 'stop' : 'play'} />{t(player.all ? 'preview.stop' : 'preview.all')}</Button>
    </div>
    {error && <div role="alert" className="cloud-error">{error}</div>}
    {!live && <p className="cs-note">{t('cs.connect')}</p>}
    {(online || liveMode) && <div className="cs-pages">
      <span>{!online ? t('cs.liveLocal') : reading ? t('cs.reading') : transfer?.phase === 'cancelling'
        ? t('cs.cancelHint') : transfer ? t(transfer.open ? 'cs.autoOpen' : 'cs.autoPlay') : t(liveMode ? 'cs.liveCloud' : 'cs.playHint')}</span>
      {liveMode && <>
        <label>{t('cs.output')}</label>
        <LanguageSwitcher className="cs-picker cs-output" align="end" size="sm" aria-label={t('cs.output')}
          value={String(output)} disabled={busy || reading || !live}
          options={[{ value: '19', label: t('cs.multi') }, { value: '1', label: t('cs.out12') },
            { value: '2', label: t('cs.out34') }, { value: '0', label: t('cs.nativeOutput') }]}
          onChange={value => void changeOutput(Number(value) as LiveOutput)}/>
      </>}
      {online && tagPicker}
      {online && <LanguageSwitcher className="cs-picker" align="end" size="sm" aria-label={t('cs.sort')} value={sort}
        disabled={browsingLocked || player.all}
        options={(['popular', 'recent', 'name', 'author'] as const).map(value => ({ value, label: t(`cs.${value}`) }))}
        onChange={value => setSort(value as CloudSort)}/>}
    </div>}
    <div className="cs-browser">
    <div className="cs-list" ref={viewport.ref} tabIndex={-1} aria-label={t('cs.title')}>
      {waiting ? <p role="status">{t(online ? 'cloud.searching' : 'cs.reading')}</p>
        : !products.length ? !catalog.error && <p>{t(starred ? 'cs.noStars' : !online && !downloads.length ? 'cs.empty' : 'cloud.searchEmpty')}</p> : <>
        <div className="cs-row cs-head"><span/><span>{t('cloud.presets')} · {total.toLocaleString()}</span>
          <span>{t('cs.details')}</span><span>{t('cs.status')}</span><span/></div>
        <div aria-hidden style={{ height: viewport.above }}/>
        {viewport.visible.map(p => {
          const id = p.productId
          const local = synced.has(id)
          const chosen = current?.productId === id && !player.dry
          const playing = chosen && player.playing
          const preparingRow = transfer?.product.productId === id
          const rendering = preparingRow || (chosen && !!player.phase)
          const lanes = layout(p)
          const blocks = lanes?.flatMap(l => l.blocks.map(b => b.name)) ?? descriptions[id]?.blocks ?? []
          const saved = stars.has(id)
          const rev = revision(p)
          const { queuedHere } = rev
          const temporary = rev.copy?.temporary
          const downloadLabel = temporary ? t('cs.keepDownload') : queuedHere ? rev.label : t('cs.queue')
          const label = rendering ? t('cloud.cancel')
            : t(playing ? 'preview.pause' : 'preview.play', { name: p.name })
          return <div key={id} className={'cs-row' + (selectedProduct === p ? ' chosen' : '')}
            onClick={e => {
              if ((e.target as Element).closest('button:not(.cs-name, .cs-chain)')) return
              if (e.detail <= 1) selectPreset(p)
              else if (e.detail === 2 && !liveMode) void openOnQC(p)
            }}>
            <Button icon size="sm" className="round-ghost" aria-label={label} title={local || rendering ? label : t('cs.playHint')} variant={playing || rendering ? 'primary' : 'ghost'}
              disabled={rendering ? disabled : (!local && !online) || !canPlay || busy} onClick={() => {
                if (preparingRow) preparing.current?.abort()
                else if (rendering || playing) player.stop()
                else if (!local && !player.cache.current.has(id)) void prepare(p)
                else void player.play(p, chosen ? player.position : 0)
              }}>
              <PlaybackIcon state={rendering ? 'stop' : playing ? 'pause' : 'play'} />
            </Button>
            <div className="rp-name">
              <button className="cs-name" title={p.name + ' · ' + t(liveMode ? 'cs.liveHint' : 'cs.dbl')} aria-pressed={selectedProduct === p}>{p.name}</button>
              {p.authorUsername && <button className="cs-author" disabled={browsingLocked} title={'@' + p.authorUsername}
                onClick={() => search('@' + p.authorUsername)}>@{p.authorUsername}</button>}
            </div>
            <button className="cs-chain" title={blocks.join(' → ') || p.name}>
              {lanes ? <Grid lanes={lanes}/> : blocks.length ? <em>{blocks.join(' → ')}</em>
                : <em>{p.tags?.join(' · ') || (p.creatorVersion ? 'CorOS ' + p.creatorVersion : t('cloud.presetBlocks'))}</em>}
            </button>
            <span className={preparingRow ? 'cs-state transferring' : 'cs-state'}>
              {local && !reading && <i/>}{rev.label}
              {!reading && (rev.newer ? <strong>{t('cs.newer')}</strong> : player.cache.current.has(id) && <small>{t('cs.cached')}</small>)}
            </span>
            <div className="cs-actions">
              <Button icon size="sm" className="round-ghost" aria-label={t('cs.star', { name: p.name })} title={t('cs.stars')} active={saved}
                onClick={() => {
                  const next = new Map(stars)
                  if (saved) next.delete(id)
                  else next.set(id, p)
                  try { saveStars(next); setStars(next) }
                  catch { say(t('cs.favoriteFailed'), true) }
                }}><Star filled={saved}/></Button>
              {(!local || temporary) && <Button icon size="sm" className="round-ghost" disabled={busy || reading || queuedHere}
                title={downloadLabel} aria-label={downloadLabel + ' ' + p.name}
                onClick={() => temporary ? void manage(p, 'keep') : setConfirm(p)}>{queuedHere ? <Check/> : <Download/>}</Button>}
            </div>
          </div>
        })}
        <div aria-hidden style={{ height: viewport.below }}/>
        {catalog.loading && <p role="status">{t('cloud.searching')}</p>}
      </>}
      {catalog.error && <p role="alert">{catalog.error} <Button size="sm" onClick={() => catalog.next.current()}>{t('cs.retry')}</Button></p>}
    </div>
    {details && <aside key={details.productId} className="cs-panel cs-details" aria-label={t('cs.details')}>
      <div className="cs-panel-head">
        <span className="eyebrow">{t('cs.details')}</span>
        <Button size="sm" icon aria-label={t('notes.close')} onClick={() => setShowDetails(false)}>×</Button>
      </div>
      <h3>{details.name}</h3>
      <div className="cs-meta">{[details.authorUsername && '@' + details.authorUsername,
        details.creatorVersion && 'v' + details.creatorVersion,
        details.downloads != null && '↓ ' + details.downloads.toLocaleString()].filter(Boolean).join(' · ')}</div>
      {revisionInfo && <div className="cs-info">
        <span>{revisionInfo.label}</span>
        {revisionInfo.copy && !status?.authenticated && <button className="cs-author" onClick={() => signIn()}>{t('cs.signInUpdates')}</button>}
        {!reading && revisionInfo.copy && status?.authenticated && <span>{t(revisionInfo.newer === undefined ? 'cs.unknown' : revisionInfo.newer ? 'cs.newer' : 'cs.latest')}</span>}
        {live && <Button size="sm" disabled={busy || reading || !!failure} title={t(liveMode ? 'cs.liveHint' : 'cs.dbl')}
          onClick={() => void openOnQC(details)}>{t(revisionInfo.copy ? 'cs.openQC' : 'cs.prepareOpen')}</Button>}
        {revisionInfo.copy?.temporary && <Button size="sm" disabled={busy || reading} onClick={() => void manage(details, 'keep')}>
          <Download/>{t('cs.keepDownload')}
        </Button>}
      </div>}
      {grid ? <>
        <div className="cs-meta">{t(qcGrid(details) ? 'cs.qcLayout' : 'cs.cloudLayout')}</div>
        <Grid lanes={grid} details/>
        {!!unlisted?.length && <div role="status" className="cs-unlisted">
          <Alert/><span>{t('cs.unlistedCapture')}<strong>{[...new Set(unlisted)].join(', ')}</strong></span>
        </div>}
        {grid.map((lane, i) => <div key={i} className="cs-lane">
          <span>{i + 1}</span>
          <div>{lane.blocks.length ? lane.blocks.map(block =>
            <div className="cs-block" key={block.slot}><BlockIcon block={block}/><span>{block.name}</span></div>
          ) : '—'}</div>
        </div>)}
      </> : <>
        {info?.blocks.length ? <p><b>{t('cloud.presetBlocks')}</b><br/>{info.blocks.join(' · ')}</p> : null}
        <p className="cs-meta">{t(liveMode ? 'cs.liveHint' : synced.has(details.productId) ? 'cs.explain' : 'cs.playHint')}</p>
      </>}
      {details.description && <p>{details.description}</p>}
      {details.tags?.length ? <p>{details.tags.join(' · ')}</p> : null}
      {info?.scenes.length ? <p><b>{t('cloud.presetScenes')}</b><br/>{info.scenes.join(' · ')}</p> : null}
      {info?.compatibility.length ? <p>{t('cloud.compatibility')} · {info.compatibility.join(', ')}</p> : null}
      {!!revisionInfo?.copy?.deviceDate && <p className="cs-meta">{t('cs.localDate', { date: new Date(revisionInfo.copy.deviceDate).toLocaleDateString() })}</p>}
      {revisionInfo && Number.isFinite(revisionInfo.updated) && <p className="cs-meta">{t('cs.cloudDate', { date: new Date(revisionInfo.updated).toLocaleDateString() })}</p>}
      {details.createdAt && <p className="cs-meta">{t('cloud.captureDate')} · {details.createdAt.slice(0, 10)}</p>}
      <p className="cs-meta">{t('cloud.captureId')} · {details.productId}</p>
      {!reading && (!synced.has(details.productId) || (revisionInfo?.newer && !revisionInfo.copy?.temporary)) &&
        <Button size="sm" disabled={busy || queueing || revisionInfo?.queuedHere} onClick={() => setConfirm(details)}>
          {t(queued.includes(details.productId) ? 'cs.queued' : 'cs.queue')}
        </Button>}
    </aside>}
    </div>
    <footer>
      <RiffTransport sampler={recorder} playing={playing}
        primary={live && !player.track?.recorded && !player.playing && !busy && !full}
        running={!!operation || !!player.phase || !!transfer}
        onPlay={toggle}
        reference={{
          tracks: player.tracks, index: player.index, select: player.select,
          info: facts?.track === player.track ? facts?.info : undefined,
          header, position, playTitle: action, playDisabled: disabled,
          seek: active && !busy ? at => {
            if (playing) void player.play(current, at, dry)
            else player.setPosition(at)
          } : undefined,
          rename: player.rename, remove: player.remove,
          full, editingDisabled: busy || player.playing,
          canRecord: live && !!player.track && !player.playing && !reading && !analyzing,
          actions: <>
            {custom && !player.track?.takeId && <Button size="sm" icon disabled={busy} aria-label={t('preview.remove', { name: player.track.name })}
                  onClick={player.remove}>×</Button>}
            <Button icon size="sm" aria-label={t('preview.add')} title={t(full ? 'cs.full' : 'preview.add')}
              disabled={busy || !player.track || full} onClick={() => input.current?.click()}>＋</Button>
            <input ref={input} hidden type="file" accept=".wav" multiple onChange={e => {
              void player.add(Array.from(e.target.files ?? [])); e.target.value = ''
            }}/>
          </>
        }}
      />
    </footer>
    {review && !!previews.length && <Dialog title={t('cs.previews')} onClose={() => setReview(false)}>
      <div className="dialog-body cs-details">
        {previews.map(p => <div key={p.productId} className="cs-review">
          <strong>{p.name}</strong>
          <Button size="sm" onClick={() => void manage(p, 'keep')}>{t('cs.keep')}</Button>
          <Button size="sm" onClick={() => { setReview(false); setRequest({ p, action: 'remove' }) }}>{t('cs.remove')}</Button>
        </div>)}
      </div>
    </Dialog>}
    {request && <Dialog title={request.p.name} onClose={() => setRequest(undefined)}>
      <div className="dialog-body cs-details">{t(request.action === 'prepare' ? 'cs.prepareText' : 'cs.cleanup')}</div>
      <ModalActions>
        <Button onClick={() => setRequest(undefined)}>{t('cloud.cancel')}</Button>
        <Button variant="primary" onClick={() => request.action === 'prepare' ? void prepare(request.p, true) : void manage(request.p, 'remove')}>
          {t(request.action === 'prepare' ? 'cs.prepareOpen' : 'cs.remove')}
        </Button>
      </ModalActions>
    </Dialog>}
    {confirm && <Dialog title={t('cs.queue')} busy={queueing} onClose={() => setConfirm(undefined)}>
      <div className="dialog-body cs-details"><p>{confirm.name}</p><p>{t('cs.confirm')}</p></div>
      <ModalActions>
        <Button disabled={queueing} onClick={() => setConfirm(undefined)}>{t('cloud.cancel')}</Button>
        <Button variant="primary" disabled={queueing} onClick={() => void enqueue(confirm)}>{t('cs.queue')}</Button>
      </ModalActions>
    </Dialog>}
  </section>
}
