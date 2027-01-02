import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react'
import { Button, Chip, LanguageSwitcher, ModalActions, SegmentedControl, StatusDot } from '@singz/ui'
import type {
  AutoStep, BenchSlot, LevelEvent, MeterOutput, PresetFolder, PresetState, Snapshot
} from '@shared/types'
import { cleanError, isLinked } from '../derive.js'
import {
  activeSlot, attribute, appliedIds, applyPlan, focusIndex, forget, isDirty, leave, levelFeedback, markSaved,
  matchesPreset, movedSlots, nextStep, note, noteApply, presetLabel, safeTrim, slotCode, savePlan, saveTrim, slotId, unsavedIds
} from '../bench.js'
import type { Reading, Written, WrittenMap } from '../bench.js'
import { matches, shortcut, shortcutBlocked } from '../keys.js'
import { act, say } from '../store.js'
import { t } from '../i18n.js'
import { loudest } from '../components/Meter.js'
import { PresetPicker } from '../modals/PresetPicker.js'
import { Dialog } from '../components/Dialog.js'
import { RiffPreview } from '../components/RiffPreview.js'
import { RiffTransport } from '../components/RiffTransport.js'
import { useSampler } from '../sampler.js'
import { DeviceIcon } from '../components/DeviceSelector.js'
import { BenchTable, type BenchItem } from '../components/BenchTable.js'
import { RowDrawer } from '../components/RowDrawer.js'
import { InputRail } from '../components/InputRail.js'
import { Dock } from '../components/Dock.js'
import { LevelingHelp } from '../modals/LevelingHelp.js'

/** The last useful sentence of whatever went wrong, never the traceback. */
const cleanish = (m: string): string => cleanError(m) ?? m

const SCENES = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
const TARGETS = [-14, -16, -18, -20, -23]
/** The lane output range, calibrated against Cortex Control. */
const MIN_DB = -40
const MAX_DB = 12
/** While dragging, write no faster than this — you level by ear, so the device
 *  has to follow the knob, but every pointermove would flood the session. */
const WRITE_MS = 80

const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v))

const isFactory = (slot: BenchSlot): boolean =>
  slot.isFactory ?? slot.folderKey.startsWith('/opt/neuraldsp/')

interface Run { kind: 'measure' | 'apply' | 'save' | 'undo' | 'audition'; at?: string }
/**
 * The lanes that carry the preset out of the box.
 *
 * Only these are levelled together: a merge bus is a lane too, and trimming it
 * alongside the row it feeds would apply the same change twice.
 */
const outs = (p: PresetState | null): PresetState['lanes'] =>
  p ? p.lanes.filter((l) => l.physical) : []

/** One number for a preset's loudness: the mean of its live output lanes. */
function levelOf(p: PresetState | null): number {
  const l = outs(p)
  return l.length ? l.reduce((a, x) => a + x.db, 0) / l.length : 0
}

export function Leveling({ snap, onLock, leaveRef }: {
  snap: Snapshot
  onLock?: (locked: boolean) => void
  leaveRef?: React.RefObject<((next: () => void) => void) | null>
}): React.JSX.Element {
  const [mode, setMode] = useState<'manual' | 'auto'>('auto')
  const [scope, setScope] = useState<'presets' | 'scenes'>('presets')
  const manual = mode === 'manual'
  const byScene = !manual && scope === 'scenes'
  const [confirm, setConfirm] = useState<'apply' | 'revert' | 'leave' | null>(null)
  const afterLeave = useRef<(() => void) | null>(null)
  const [removed, setRemoved] = useState<{ slot: BenchSlot; index: number; selected: boolean } | null>(null)
  const verifying = useRef<Record<string, Reading> | null>(null)
  const bench = snap.prefs.bench
  const autoSave = snap.prefs.benchAutoSave

  // Undefined while attaching. A failed read must leave the bench usable for a fresh recall.
  const [loaded, setLoaded] = useState<PresetState | null>()
  const at = loaded ? focusIndex(bench, activeSlot(loaded)) : -1
  const conflict = at >= 0 && loaded && !matchesPreset(bench[at], loaded) ? bench[at] : null
  const focus = conflict ? -1 : at
  const focusId = focus >= 0 ? slotId(bench[focus]) : null
  const preset = focusId && loaded ? loaded : null
  const focusRef = useRef(focusId)
  useLayoutEffect(() => { focusRef.current = focusId }, [focusId])
  const [revision, refresh] = useState(0)
  const [checking, setChecking] = useState(false)
  const [meter, setMeter] = useState<Record<string, MeterOutput> | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  /**
   * Everything this session wrote to the device that a preset file does not
   * hold yet, by slot id — the by-ear knob, an Apply, a scene pass. One record,
   * one yellow dot: `dirty`, `applied` and `saved` used to be three states that
   * meant overlapping things and were never reconciled.
   */
  const [written, setWritten] = useState<WrittenMap>({})
  /** …and as a ref: auto-save fires from inside the same gesture that sets it,
   *  so a closure would still be reading the pre-change value. */
  const writtenRef = useRef<WrittenMap>({})
  const putWritten = useCallback((f: (w: WrittenMap) => WrittenMap): void => {
    writtenRef.current = f(writtenRef.current)
    setWritten(writtenRef.current)
  }, [])
  /** The loaded preset now differs from its file — or, `false`, was just saved. */
  const mark = useCallback((v: boolean, source: Written['source'] = 'ear'): void => {
    const id = focusRef.current
    if (id === null) return
    putWritten((w) => (v ? note(w, id, null, source) : markSaved(w, id)))
  }, [putWritten])
  const dirtyNow = (): boolean => isDirty(writtenRef.current, focusRef.current)
  const dirty = isDirty(written, focusId)
  const [picking, setPicking] = useState(false)
  const [error, setError] = useState<string | null>(null)
  /** A recall in flight, and towards which slot — its row shows a skeleton. */
  const [pendingId, setPendingId] = useState<string | null>(null)
  /** The newest pass of a measured run, so the strip can be watched rather than
   *  sat in front of: every pass replays the whole riff. */
  const [autoStep, setAutoStep] = useState<AutoStep | null>(null)
  const [target, setTarget] = useState(-18)
  /** One report at a time, keyed by preset slot or scene index. */
  const [rows, setRows] = useState<Record<string, Reading>>({})
  /** What the running measurement was sent, and which index it is on: the
   *  service names a row only by position, and Downloads all have position 0. */
  const sent = useRef<BenchSlot[]>([])
  const runIndex = useRef<number | null>(null)
  const [measuring, setMeasuring] = useState<string | null>(null)
  /** What will be written, by slot id — seeded from the measurement and
   *  overwritten the moment somebody disagrees with it. What actually reached
   *  the device is `written`. */
  const [proposals, setProposals] = useState<Record<string, number>>({})
  const [chosen, setChosen] = useState<string[] | null>(null)
  const [preview, setPreview] = useState(false)
  const [helping, setHelping] = useState(false)
  const [sceneBusy, setSceneBusy] = useState(false)
  const [sceneAt, setSceneAt] = useState<number | null>(null)
  const [sceneSel, setSceneSel] = useState(SCENES.map((_, i) => i))
  /** Set by Stop; the run checks it between presets. A run used to be five
   *  presets of nothing you could do, and realising at the second that the
   *  riff was wrong meant waiting out three more. */
  const abort = useRef(false)
  const [runAt, setRunAt] = useState<{ n: number; total: number } | null>(null)
  /** The one long-running thing, if any. `at` is the slot an audition is on. */
  const [run, setRun] = useState<Run | null>(null)
  const loading = loaded === undefined || checking || pendingId !== null
  const running = sceneBusy || (run !== null && run.kind !== 'audition')
  const busyAll = loading || running
  const auditing = run?.kind === 'audition' ? run.at ?? null : null
  /**
   * One playback model. `playing` goes true when we ask and comes back false
   * ONLY on the service's `play` event: `do_play` returns the moment it has
   * spawned its thread, so awaiting the call said nothing about the sound.
   * Two flags used to disagree about this — `P` twice started two playbacks
   * and the Stop button was `disabled={playing}`, so it could not be pressed.
   */
  const [playing, setPlaying] = useState(false)
  const playWaiters = useRef<Array<() => void>>([])
  /** Resolves when the riff has finished (or failed) — the `play` event. */
  const played = (): Promise<void> => new Promise((res) => playWaiters.current.push(res))

  const live = isLinked(snap)
  /** The recorder. Owned here, not by the transport that draws it: the input
   *  rail follows the DI while it is armed or rolling, and the drawer's tools
   *  need to know a take exists. */
  const sampler = useSampler(live)
  const slot: BenchSlot | undefined = bench[focus]
  const level = levelOf(preset)
  // A rename keeps the same id and audio. A new source invalidates the
  // measurements and pending corrections, but never the device's undo history.
  const inLive = sampler.state === 'armed' || sampler.state === 'recording'
  const blocked = running || !!run || !!busy || playing || inLive || sampler.transitioning || sampler.loadingRiff !== null
  const unsaved = unsavedIds(written)
  const staged = unsaved.length > 0
  const frozen = blocked || staged
  const source = sampler.riffs?.loaded ?? (sampler.riffs?.recorded ? 'legacy' : null)
  useLayoutEffect(() => {
    setRows({})
    setProposals({})
    setAutoStep(null)
  }, [source, target, scope, byScene ? focusId : null])
  useLayoutEffect(() => {
    onLock?.(live && (blocked || staged))
    return () => onLock?.(false)
  }, [onLock, live, blocked, staged])
  useLayoutEffect(() => {
    if (!leaveRef || !live) return
    leaveRef.current = next => {
      if (blocked) { say(t('lvl.wait')); return }
      beforeLeave(next)
    }
    return () => { leaveRef.current = null }
  })

  const saveBench = useCallback(
    (next: BenchSlot[]) => act(() => window.patchbay.setPrefs({ bench: next })),
    []
  )

  function clearReadings(id: string): void {
    setRows(r => forget(r, id))
    setProposals(p => forget(p, id))
  }

  function beforeLeave(next: () => void): void {
    if (!staged) { next(); return }
    feedback.cancel()
    afterLeave.current = next
    setConfirm('leave')
  }

  // Use the latest bench when the directory arrives. Its read can take several seconds.
  const repair = useEffectEvent(async (folders: PresetFolder[]) => {
    const folder = folders.find(f => f.key === loaded?.folderKey)
    if (!folder) return
    const next = movedSlots(bench, folder)
    if (next === bench) return
    // Never transfer a correction or undo history to a different preset.
    const moved = bench.filter((b, i) => b !== next[i])
    if (moved.some(b => written[slotId(b)])) return
    moved.forEach(b => clearReadings(slotId(b)))
    await saveBench(next)
    if (chosen) setChosen(next.filter((_, i) => chosen.includes(slotId(bench[i]))).map(slotId))
  })
  const conflictId = conflict ? slotId(conflict) : null
  const possibleMove = loaded && !loaded.cloudId && !slot && loaded.name &&
    bench.some(b => !b.cloudId && b.folderKey === loaded.folderKey && b.name === loaded.name)
  const checkSlot = loaded && (conflict || possibleMove) ? activeSlot(loaded) : null
  useLayoutEffect(() => {
    if (!live || !checkSlot || run) return
    let gone = false
    setChecking(true)
    void window.patchbay.leveling.folders(true)
      .then(folders => { if (!gone) return repair(folders) })
      .catch((e: Error) => { if (!gone) setError(cleanish(e.message)) })
      .finally(() => { if (!gone) setChecking(false) })
    return () => { gone = true; setChecking(false) }
  }, [live, checkSlot, loaded?.name, run, revision])

  function verification(id: string, value?: number | null, error?: string | null): Partial<Reading> {
    const prior = verifying.current?.[id]
    if (!prior || error || value == null) return {}
    return { verified: true, before: prior.measured ?? undefined, applied: prior.applied }
  }

  // ── the device session ────────────────────────────────────────────────

  /**
   * The bench is a *session* resource, not a component one: it lives as long as
   * the daemon it attached to, and the main process stops it when the daemon
   * stops or the app quits. Tearing it down on unmount would also break under
   * StrictMode's double-mount, whose cleanup closed the child's stdin and left
   * the second mount holding a dead process.
   */
  useEffect(() => {
    if (!live) {
      setLoaded(undefined)
      setConfirm(null)
      void window.patchbay.leveling.stop()
      return
    }
    let gone = false
    void window.patchbay.leveling.start()
    const off = window.patchbay.leveling.onEvent((e: LevelEvent) => {
      if (e.event === 'meter') setMeter(e.outputs)
      else if (e.event === 'autolevel') setAutoStep(e.step)
      else if (e.event === 'measuring') {
        setMeasuring(e.name)
        runIndex.current = e.index
        setRunAt({ n: e.index + 1, total: e.total })
      }
      else if (e.event === 'measured') {
        const id = attribute(sent.current, runIndex.current, e.row)
        if (id === null) setError(t('lvl.unattributed', { name: e.row.name ?? String(e.row.position) }))
        else setRows((r) => ({ ...r, [id]: { ...e.row, ...verification(id, e.row.measured, e.row.error) } }))
      } else if (e.event === 'cancelled') {
        setRunAt(null)
        say(t('lvl.stopped', { n: String(e.done), total: String(e.total) }), false)
      } else if (e.event === 'play') {
        setPlaying(false)
        if (e.error) setError(cleanish(e.error))
        const w = playWaiters.current; playWaiters.current = []
        w.forEach((f) => f())
      }
      else if (e.event === 'scene_measuring') setSceneAt(e.scene)
      else if (e.event === 'scene_measured') {
        setRows(r => ({ ...r, [e.row.scene]: { ...e.row, position: e.row.scene,
          ...verification(String(e.row.scene), e.row.measured, e.row.error) } }))
      }
      else if ('error' in e && e.error) setError(e.error)
    })
    void window.patchbay.leveling.meter(true).catch(() => undefined)
    window.patchbay.leveling.state()
      .then(p => { if (!gone) setLoaded(p) })
      .catch((e: Error) => {
        if (gone) return
        setLoaded(null)
        setError(cleanish(e.message))
      })
    return () => { gone = true; off() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live])

  // Hardware switches can discard a manual edit independently of the app.
  useEffect(() => {
    if (!loaded || run || busy || checking) return
    for (const id of unsavedIds(writtenRef.current)) {
      if (id === focusId) continue
      const left = leave(writtenRef.current, id)
      if (left.lost) {
        putWritten(() => left.next)
        say(t('lvl.lostEdit', { name: bench.find(b => slotId(b) === id)?.name ?? '' }), true)
      }
    }
  }, [loaded, run, busy, checking, focusId, bench, putWritten])

  // ── actions ───────────────────────────────────────────────────────────

  const guard = async (what: string, fn: () => Promise<void>): Promise<void> => {
    setBusy(what)
    setError(null)
    try {
      await fn()
    } catch (e) {
      const msg = cleanish((e as Error).message)
      setError(msg)
      say(msg, true)
    } finally {
      setBusy(null)
    }
  }

  const recall = useCallback(async (target: BenchSlot) => {
    setPendingId(slotId(target))
    // The QC may complete a recall even if its confirmation never arrives.
    setLoaded(null)
    const p = await window.patchbay.leveling.open(
      target.folderKey, target.position, isFactory(target), target.cloudId
    )
    setLoaded(p)
    setMeter(null)
    return p
  }, [])

  const goto = (index: number): void => {
    const target = bench[index]
    if (!target || index === focus || busy || busyAll || playing) return
    beforeLeave(() => void guard('load', async () => {
      const p = await recall(target)
      if (!matchesPreset(target, p)) return
      // Come back to the scene you left on — but only if you ever left one.
      // A slot you have not visited keeps whatever scene the preset loads with.
      if (target.scene !== null && target.scene !== p.scene) {
        await window.patchbay.leveling.scene(target.scene)
        setLoaded(await window.patchbay.leveling.state())
      }
    }).finally(() => setPendingId(null)))
  }

  const pickScene = (index: number): void => {
    if (!preset || !slot || blocked || loading) return
    void guard('scene', async () => {
      const s = await window.patchbay.leveling.scene(index)
      setLoaded((p) => (p ? { ...p, scene: s } : p))
      await saveBench(bench.map((b, i) => (i === focus ? { ...b, scene: s } : b)))
      // scene levels are per-preset, not per-scene, but the lanes may differ
      const fresh = await window.patchbay.leveling.state()
      setLoaded(fresh)
    })
  }

  /**
   * The lanes as last written, updated synchronously.
   *
   * A drag fires `onChange` far faster than React re-renders, so every handler
   * in a burst would otherwise read the same stale `preset` and compute its
   * delta from the same base — the UI ends up somewhere the device never went.
   */
  const liveLanes = useRef<PresetState['lanes']>([])
  useLayoutEffect(() => { liveLanes.current = preset?.lanes ?? [] }, [preset])

  const [feedback] = useState(levelFeedback)
  const writeAt = useRef(0)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useLayoutEffect(() => () => {
    feedback.cancel()
    if (timer.current) clearTimeout(timer.current)
    timer.current = null
  }, [feedback, focusId, live, busy, busyAll, auditing])

  const sendLevels = useCallback((lanes: PresetState['lanes']): void => {
    writeAt.current = Date.now()
    const sent = lanes.map(x => window.patchbay.leveling.level(x.row, x.db))
    feedback.writing(Promise.all(sent).then(() => true, (e: Error) => {
      setError(cleanish(e.message))
      return false
    }))
  }, [feedback])

  /** Send the lanes as they currently stand. Reads the ref, not a closure, so
   *  a flush at the end of a drag sends the latest values. */
  const write = useCallback((): void => {
    if (timer.current) { clearTimeout(timer.current); timer.current = null }
    sendLevels(liveLanes.current.filter(x => x.physical))
  }, [sendLevels])

  /** Move every live lane by the same delta, so their balance survives. */
  const applyLevel = useCallback((target: number, commit: boolean): void => {
    if (!focusRef.current || busy || busyAll || auditing !== null) return
    const lanesNow = liveLanes.current
    const phys = lanesNow.filter((x) => x.physical)
    if (!phys.length) return
    const mean = phys.reduce((a, x) => a + x.db, 0) / phys.length
    // clamp the DELTA, not each lane, so the balance between them survives the ends
    const head = Math.min(...phys.map((x) => MAX_DB - x.db))
    const foot = Math.min(...phys.map((x) => x.db - MIN_DB))
    // Round one shared move so half-steps cannot drift the lanes apart.
    const delta = clamp(Math.round((target - mean) * 10) / 10, -foot, head)

    if (!delta) {
      // Nothing moved. Two ways to get here: the commit that ends a drag whose
      // last move already landed — flush anything still throttled — or a plain
      // click on the knob, which must NOT mark the preset unsaved or write a
      // value the device already holds.
      if (commit && timer.current) write()
      return
    }

    const moved = lanesNow.map((x) =>
      x.physical ? { ...x, db: Math.round((x.db + delta) * 10) / 10 } : x
    )
    liveLanes.current = moved
    setLoaded((p) => (p ? { ...p, lanes: moved } : p))
    mark(true)
    clearReadings(focusRef.current)

    feedback.cancel()
    if (commit || Date.now() - writeAt.current > WRITE_MS) write()
    else if (!timer.current) timer.current = setTimeout(write, WRITE_MS - (Date.now() - writeAt.current))
  }, [write, mark, feedback, busy, busyAll, auditing])

  const trim = (row: number, delta: number): void => {
    const cur = liveLanes.current.find((x) => x.row === row)
    if (!cur) return
    const next = Math.round(clamp(cur.db + delta, MIN_DB, MAX_DB) * 10) / 10
    liveLanes.current = liveLanes.current.map((x) => (x.row === row ? { ...x, db: next } : x))
    setLoaded((p) => (p ? { ...p, lanes: liveLanes.current } : p))
    mark(true)
    if (focusId) clearReadings(focusId)
    sendLevels([{ ...cur, db: next }])
    feedback.settle(autoSave ? save : null, reconcile)
  }

  const saveSlot = useCallback(async (target: BenchSlot, name?: string) => {
    if (writtenRef.current[slotId(target)]?.source === 'ear' && !await feedback.finished()) {
      throw new Error(t('lvl.writeFailed'))
    }
    const trim = saveTrim(writtenRef.current[slotId(target)])
    if (trim) {
      const res = await window.patchbay.leveling.applyTrim({
        ...target, ...trim, isFactory: isFactory(target), absolute: true
      })
      if (res.error) throw new Error(res.error)
    }
    return await window.patchbay.leveling.save(name, target)
  }, [feedback])

  const save = useCallback((): void => {
    if (!preset || !slot || focusRef.current !== slotId(slot) || !dirtyNow()) return
    void guard('save', async () => {
      const r = await saveSlot(slot, preset.name)
      mark(false)
      say(t('lvl.saved', { name: r.name }))
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preset, slot, mark, saveSlot])

  /** Re-read the device so the number on screen is the device's, not ours. */
  const reconcile = useCallback((): void => {
    void feedback.read(() => window.patchbay.leveling.state(), setLoaded).catch(() => undefined)
  }, [feedback])

  /**
   * Follow the device.
   *
   * The bench shares its session with Cortex Control and Claude, so the loaded
   * preset can change under it — a stale level is worse than no level in a tool
   * whose entire job is telling you what the device is set to. Held off while a
   * write is in flight or a gesture is running, so it never fights the user.
   */
  useEffect(() => {
    if (!live || busyAll || auditing !== null || confirm || picking) return
    const t = setInterval(() => {
      if (busy || timer.current) return
      if (Date.now() - writeAt.current < 1500) return
      reconcile()
    }, 6000)
    return () => clearInterval(t)
  }, [live, bench.length, busy, busyAll, auditing, reconcile, confirm, picking])

  const commit = (db: number): void => {
    if (busy || busyAll || auditing !== null) return
    applyLevel(db, true)
    if (!dirtyNow()) return   // the gesture changed nothing: don't save, don't re-read
    feedback.settle(autoSave ? save : null, reconcile)
  }

  const drop = (index: number): void => {
    const gone = bench[index]
    if (!gone || frozen) return
    const id = slotId(gone)
    void guard('list', async () => {
      await saveBench(bench.filter((_, i) => i !== index))
      setRemoved({ slot: gone, index, selected: selectedIds.includes(id) })
      clearReadings(id)
      putWritten(w => forget(w, id))
      setChosen(c => c?.filter(k => k !== id) ?? null)
    })
  }

  const add = (slots: BenchSlot[], index = bench.length, include = true): void => {
    const fresh = slots.filter(s => !bench.some(b => slotId(b) === slotId(s)))
    if (!fresh.length || frozen) return
    void guard('list', async () => {
      await saveBench([...bench.slice(0, index), ...fresh, ...bench.slice(index)])
      if (include && chosen) setChosen([...chosen, ...fresh.map(slotId)])
      setPicking(false)
      setRemoved(null)
    })
  }

  /**
   * An error belongs on the row that produced it.
   *
   * Every failure path used to call setError on one string, so a run that
   * failed on three presets showed the last one and lost the other two — in a
   * bar at the bottom of the page, away from the thing that caused it.
   */
  const rowFail = useCallback((b: BenchSlot, why: string): void => {
    const id = slotId(b)
    setRows((r) => ({
      ...r, [id]: { ...(r[id] ?? { position: b.position, name: b.name }), error: why }
    }))
  }, [])

  /** Play the riff through the preset in front of you, or stop it. */
  const togglePlay = useCallback(async (): Promise<void> => {
    try {
      // Stop clears nothing itself: the service's `play` event does, once the
      // stream has actually stopped.
      if (playing) { await window.patchbay.leveling.sampleStopPlay(); return }
      // The same gate as the PLAY button: no take, a recorder that is armed
      // or rolling, or a run on the device — `P` used to start playback over
      // all three, because the shortcut never looked at the button.
      if (!sampler.ready || run !== null) return
      setPlaying(true)
      await window.patchbay.leveling.samplePlay()
    } catch (e) {
      setPlaying(false)
      setError(cleanish((e as Error).message))
    }
  }, [playing, sampler.ready, run])

  // ── the report's actions, as functions ────────────────────────────────
  //
  // Named rather than inline, because the keyboard has to reach the same ones
  // the buttons do. Every core action in this view was mouse-only, on a screen
  // whose whole premise is that your hands are busy.

  const selected = bench.filter(b => slotId(b) !== conflictId && (!chosen || chosen.includes(slotId(b))))
  const selectedIds = selected.map(slotId)
  const ids = byScene ? sceneSel.map(String).sort() : selectedIds
  const trims = applyPlan(selected, rows, proposals).filter(x => x.db !== 0)
  const canMeasure = sampler.ready && !frozen && !loading && (!byScene || !!slot)
  const pending = byScene ? ids.filter(id => {
    const r = rows[id]
    return r && !r.error && !r.verified && r.applied == null && !!safeTrim(r, proposals[id])
  }) : trims.map(x => slotId(x.slot))
  const failed = ids.filter(id => rows[id]?.error)
  const savedIds = ids.filter(id => rows[id]?.applied != null && !rows[id].verified)
  const verify = savedIds.length > 0
  const verified = ids.some(id => rows[id]?.verified) && ids.every(id => rows[id]?.verified || safeTrim(rows[id] ?? {}, proposals[id]) === 0)
  const fresh = ids.some(id => !rows[id])
  const review = !fresh && !verify && pending.length > 0
  const measureAll = (subset = verify ? savedIds : ids, check = verify): void => {
    if (!canMeasure || !subset.length) return
    abort.current = false
    verifying.current = check ? rows : null
    setRemoved(null)
    setRows(r => subset.reduce((map, id) => forget(map, id), r))
    setProposals(p => subset.reduce((map, id) => forget(map, id), p))
    setError(null)
    if (byScene && slot) {
      setSceneBusy(true)
      void window.patchbay.leveling.measureScenes({ target, scenes: subset.map(Number), preset: slot })
        .catch((e: Error) => setError(cleanish(e.message)))
        .finally(() => { setSceneBusy(false); setSceneAt(null) })
      return
    }
    const list = selected.filter(b => subset.includes(slotId(b)))
    sent.current = list
    runIndex.current = null
    setRun({ kind: 'measure' })
    setRunAt({ n: 0, total: list.length })
    void window.patchbay.leveling.measureMany(list.map(b => ({
      folder_key: b.folderKey, position: b.position, name: b.name, cloud_id: b.cloudId,
      is_factory: isFactory(b)
    })), { target })
      .catch((e: Error) => setError(cleanish(e.message)))
      .finally(async () => {
        await window.patchbay.leveling.state().then(setLoaded).catch(() => setLoaded(null))
        setRun(null); setMeasuring(null); setRunAt(null)
      })
  }

  const applyScenes = async (): Promise<void> => {
    if (!slot) return
    setSceneBusy(true)
    setError(null)
    try {
      const result = await window.patchbay.leveling.levelScenes({
        target, scenes: pending.map(Number), preset: slot,
        trims: Object.fromEntries(pending.map(id => [id, safeTrim(rows[id], proposals[id])!]))
      })
      if (result.written) mark(true, 'scenes')
      setRows(r => {
        const next = { ...r }
        for (const x of result.scenes) {
          next[x.scene] = { ...r[x.scene], error: x.skipped, applied: result.written ? x.applied_db : undefined,
            measured: x.measured, true_peak: x.true_peak_dbtp }
        }
        return next
      })
      if (!result.written) say(t('lvl.noChanges'))
      await window.patchbay.leveling.state().then(setLoaded)
    } catch (e) { setError(cleanish((e as Error).message)) }
    finally { setSceneBusy(false) }
  }

  const applyAll = (): void => {
    if (manual || !canMeasure || !review) return
    if (byScene) { void applyScenes(); return }
    if (!trims.length) return
    // Clear the flag a previous Stop left set, or this run gives up on its
    // first preset for a reason nobody can see.
    abort.current = false
    setRun({ kind: 'apply' })
    setError(null)
    setRemoved(null)
    void (async () => {
      for (const { slot: b, db, row } of trims) {
        if (abort.current) break
        const id = slotId(b)
        try {
          const res = await window.patchbay.leveling.applyTrim({
            folderKey: b.folderKey, position: b.position, name: b.name,
            isFactory: isFactory(b), cloudId: b.cloudId, row, db
          })
          if (res.error) { rowFail(b, res.error); continue }
          putWritten((w) => noteApply(w, id, res.row, res.from_db, res.db))
          setRows(r => ({ ...r, [id]: { ...r[id], applied: res.applied_db } }))
          if (res.limited_by === 'range') {
            rowFail(b,
              `fader ran out — ${res.applied_db.toFixed(1)} of ${db.toFixed(1)} dB given`)
          }
        } catch (e) { rowFail(b, cleanish((e as Error).message)) }
      }
      await window.patchbay.leveling.state().then(setLoaded).catch(() => setLoaded(null))
      setRun(null)
    })()
  }

  /**
   * Save every unsaved trim — actually save it.
   *
   * `open` then `save` wrote nothing: a trim lives in the working grid, the
   * recall reloaded the file over it, and the file was saved onto itself.
   * `savePlan` says what each slot needs: the loaded preset saves as it
   * stands first so working-grid edits survive. Save verifies the absolute
   * value of every staged Apply, since a visit to that slot can reload its file.
   */
  const saveAll = async (): Promise<boolean> => {
    if (busyAll || blocked) return false
    setError(null)
    abort.current = false
    setRun({ kind: 'save' })
    try {
      const active = await window.patchbay.leveling.state()
      setLoaded(active)
      const current = bench.find(b => matchesPreset(b, active))
      const plan = savePlan(writtenRef.current, current ? slotId(current) : null, bench.map(slotId))
      for (const action of plan) {
        if (abort.current) break
        const b = bench.find((x) => slotId(x) === action.id)
        if (!b) continue
        try {
          await saveSlot(b)
          putWritten((w) => markSaved(w, action.id))
        } catch (e) {
          setError(cleanish((e as Error).message))
          if (!writtenRef.current[action.id]?.baseline) break
        }
      }
    } catch (e) {
      setError(cleanish((e as Error).message))
    } finally {
      await window.patchbay.leveling.state().then(setLoaded).catch(() => setLoaded(null))
      setRun(null)
    }
    return unsavedIds(writtenRef.current).length === 0
  }

  const undo = async (ids: string[]): Promise<void> => {
    if (busyAll || ids.length === 0) return
    abort.current = false
    setError(null)
    setRun({ kind: 'undo' })
    try {
      for (const id of ids) {
        if (abort.current) break
        const b = bench.find((x) => slotId(x) === id)
        const record = writtenRef.current[id]
        if (!b || !record?.baseline) continue
        const { row, db, appliedDb } = record.baseline
        try {
          const active = await window.patchbay.leveling.state()
          if (record.saved || matchesPreset(b, active)) {
            const res = await window.patchbay.leveling.applyTrim({
              ...b, isFactory: isFactory(b), row, db, absolute: true
            })
            if (res.error) throw new Error(res.error)
          }
          clearReadings(id)
          putWritten((w) => record.saved
            ? { ...w, [id]: { ...record, db: db - appliedDb, saved: false,
                  baseline: { row, db: appliedDb, appliedDb: db } } }
            : forget(w, id))
        } catch (e) { rowFail(b, cleanish((e as Error).message)) }
      }
    } finally {
      await window.patchbay.leveling.state().then(setLoaded).catch(() => setLoaded(null))
      setRun(null)
    }
  }

  const undoAll = (): void => {
    if (blocked || loading) return
    if (staged && (manual || byScene)) { setConfirm('revert'); return }
    void undo(staged ? unsaved : appliedIds(written))
  }

  const revert = async (): Promise<void> => {
    if (blocked || loading || !staged) return
    if (!manual && !byScene) return undo(unsaved)
    if (!slot || !dirty) return
    await guard('revert', async () => {
      const fresh = await window.patchbay.leveling.state()
      if (!matchesPreset(slot, fresh)) { setLoaded(fresh); throw new Error(t('lvl.changed')) }
      const restored = await recall(slot).finally(() => setPendingId(null))
      if (!matchesPreset(slot, restored)) throw new Error(t('lvl.changed'))
      putWritten(w => forget(w, slotId(slot)))
      setRows({})
      setProposals({})
    })
  }

  /**
   * Listen to the set, one preset after another.
   *
   * The reason anyone levels a setlist is so it sounds even, and until now
   * there was no way to hear whether it did.
   */
  const audition = async (): Promise<void> => {
    if (!canMeasure || !ids.length) return
    abort.current = false
    const home = preset?.scene
    try {
      for (const id of ids) {
        if (abort.current) break
        setRun({ kind: 'audition', at: id })
        if (byScene && slot) {
          const state = await window.patchbay.leveling.state()
          if (!matchesPreset(slot, state)) throw new Error(t('lvl.changed'))
          const scene = await window.patchbay.leveling.scene(Number(id))
          setLoaded({ ...state, scene })
        } else {
          const b = selected.find(s => slotId(s) === id)!
          const p = await recall(b).finally(() => setPendingId(null))
          if (!matchesPreset(b, p)) throw new Error(t('lvl.changed'))
        }
        if (abort.current) break
        const done = played()
        setPlaying(true)
        await window.patchbay.leveling.samplePlay()
        await done
      }
    } catch (e) {
      setPlaying(false)
      playWaiters.current = []
      setError(cleanish((e as Error).message))
    } finally {
      if (byScene && slot && home != null) {
        try {
          if (matchesPreset(slot, await window.patchbay.leveling.state())) await window.patchbay.leveling.scene(home)
        } catch (e) { setError(cleanish((e as Error).message)) }
      }
      await window.patchbay.leveling.state().then(setLoaded).catch(() => setLoaded(null))
      setRun(null)
    }
  }

  const stopRun = useCallback((): void => {
    if (!busyAll && auditing === null) return
    // `abort` stops the loops THIS side runs — apply, and the audition walk.
    // A measurement is one call that loops on the bench, so it has to be told.
    abort.current = true
    void window.patchbay.leveling.cancel().catch(() => undefined)
    if (auditing !== null) void window.patchbay.leveling.sampleStopPlay().catch(() => undefined)
    say(t('lvl.stopping'), false)
  }, [busyAll, auditing])

  const changeMode = (next: typeof mode): void => {
    if (!blocked && next !== mode) beforeLeave(() => setMode(next))
  }
  const canStop = !!run || sceneAt !== null
  const canPick = !frozen || busy === 'load' && !staged
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (!live || shortcutBlocked(e)) return
      const key = (k: Parameters<typeof shortcut>[0]) => matches(e, shortcut(k))
      if (canStop && (key('keys.stopRun') || (auditing && key('keys.listen')))) {
        e.preventDefault(); stopRun(); return
      }
      if (key('keys.addPreset') && canPick && !byScene) { e.preventDefault(); setPicking(true); return }
      if (loading || blocked) return
      if (key('keys.openRow')) { e.preventDefault(); changeMode(manual ? 'auto' : 'manual'); return }
      if (key('keys.undo')) {
        e.preventDefault()
        if (removed && !staged && !byScene) add([removed.slot], removed.index, removed.selected)
        else if (staged || !manual && !byScene) undoAll()
        return
      }
      if (key('keys.saveAll') || key('keys.saveOne')) {
        e.preventDefault()
        if (staged) {
          if (key('keys.saveOne')) save()
          else void saveAll()
        }
        return
      }
      if (!manual && key('keys.measure')) { e.preventDefault(); measureAll(); return }
      if (!manual && key('keys.listen')) { e.preventDefault(); void audition(); return }
      if (!manual && key('keys.apply')) { e.preventDefault(); if (canMeasure && review) setConfirm('apply'); return }
      if (!manual || e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === 'ArrowLeft') { e.preventDefault(); goto(focus <= 0 ? bench.length - 1 : focus - 1) }
      else if (e.key === 'ArrowRight') { e.preventDefault(); goto(focus + 1 >= bench.length ? 0 : focus + 1) }
      else if (e.key === 'ArrowUp') { e.preventDefault(); pickScene(Math.max(0, (preset?.scene ?? 0) - 1)) }
      else if (e.key === 'ArrowDown') { e.preventDefault(); pickScene(Math.min(7, (preset?.scene ?? 0) + 1)) }
      else if (e.key === '-' || e.key === '_') { e.preventDefault(); commit(level - (e.shiftKey ? 0.1 : 0.5)) }
      else if (e.key === '=' || e.key === '+') { e.preventDefault(); commit(level + (e.shiftKey ? 0.1 : 0.5)) }
      else if (/^[1-9]$/.test(e.key)) { e.preventDefault(); goto(Number(e.key) - 1) }
      else if (SCENES.includes(e.key.toUpperCase())) { e.preventDefault(); pickScene(SCENES.indexOf(e.key.toUpperCase())) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  const model = snap.devices?.find(d => d.id === (snap.prefs.deviceId ?? snap.daemon.deviceId))?.model
    ?? snap.device.model ?? 'Quad Cortex'
  const mini = /mini/i.test(model)
  if (!live) {
    return (
      <div className="view rp-offline">
        <div>
          <span className="eyebrow">{t('lvl.title')}</span>
          <h2>{t('preview.title')}</h2>
          <p className="fine">{t('lvl.needSessionBody')}</p>
          {!!bench.length && <div className="bt-offline">
            <strong>{t('lvl.presets')} · {bench.length}</strong>
            <span>{bench.map(b => b.name).join(' · ')}</span>
          </div>}
          <RiffPreview />
        </div>
      </div>
    )
  }

  const current = loaded && (!run || auditing) ? presetLabel(loaded, mini) : ''
  const pendingSlot = bench[focusIndex(bench, pendingId)]
  const measuringSlot = run?.kind === 'measure' && runIndex.current != null ? sent.current[runIndex.current] : null
  const progress = runAt ? t('lvl.measuringOf', { ...runAt, name: measuring ? ' · ' + measuring : '' })
    : sceneAt !== null ? t('scn.measuring', { at: SCENES[sceneAt] })
    : auditing ? t('lvl.listening') : run?.kind === 'save' ? t('lvl.saving') : t('lvl.working')
  const status = pendingSlot ? t('lvl.tp.loading', { name: pendingSlot.name })
    : checking ? t('pick.readingDir') : loading ? t('lvl.readingPreset')
    : sceneBusy ? progress : current || (run ? progress : t('lvl.unknown'))
  const primary = nextStep({ hasTake: Boolean(sampler.sample?.path), measured: pending.length,
    selected: ids.length, unsaved: unsaved.length, running: busyAll || blocked })
  const items: BenchItem[] = byScene ? SCENES.map((code, i) => ({
    id: String(i), code, name: preset?.sceneLabels?.[i] || t('lvl.scene', { s: code }),
    subtitle: preset?.name ?? '', active: !sceneBusy && preset?.scene === i,
    selected: sceneSel.includes(i), pending: sceneAt === i || auditing === String(i),
    reading: rows[i], saved: !!focusId && !!written[focusId]?.saved, proposal: proposals[i]
  })) : bench.map(b => {
    const id = slotId(b)
    return {
      id, code: slotCode(b, mini), name: b.name,
      subtitle: b.cloudId ? t('lvl.downloads') : isFactory(b) ? t('pick.factory') : t('lvl.local'),
      active: !loading && (!run || !!auditing) && id === focusId, conflict: conflictId === id,
      pending: id === pendingId || (!!measuringSlot && slotId(measuringSlot) === id),
      selected: selectedIds.includes(id), reading: rows[id], saved: !!written[id]?.saved, proposal: proposals[id]
    }
  })
  const issue = items.find(i => i.selected && i.reading?.error)
  const warning = error || sampler.error || (conflict && !loading && !run ? t('lvl.mismatch', { name: conflict.name, actual: current })
    : issue ? issue.name + ' · ' + issue.reading?.error : sampler.audioWarning)
  const canAddCurrent = loaded && !loading && !slot && !conflict && activeSlot(loaded)
  const addCurrent = canAddCurrent && <Button size="sm" disabled={frozen}
    onClick={() => add([{ name: loaded.name, folderKey: loaded.folderKey, position: loaded.position ?? 0,
      cloudId: loaded.cloudId ?? '', isFactory: loaded.isFactory, scene: null }])}>{t('lvl.addCurrent')}</Button>
  const addButton = <Button size="sm" className="bt-add" disabled={!canPick} onClick={() => setPicking(true)}>
    <span aria-hidden>＋</span> {t('lvl.addPreset')}</Button>
  const undoRemove = removed && !byScene && !frozen && <Button size="sm" title={removed.slot.name}
    onClick={() => add([removed.slot], removed.index, removed.selected)}>{t('lvl.undoRemove')}</Button>
  const count = ids.length
  const headline = running || auditing ? progress : loading ? status : staged ? t('rep.unsaved', { n: unsaved.length })
    : manual ? t('lvl.drawer.byEar') : !count ? t('lvl.select') : !sampler.ready ? t('lvl.tools.needRiff')
    : verify ? t('lvl.savedCheck') : verified ? t('lvl.verified')
    : review ? t('lvl.review', { n: pending.length }) : t('lvl.selected', { n: count })
  const hint = staged ? t('lvl.saveHint') : manual ? t('lvl.manualHint') : !count ? t('lvl.scopeHint') : byScene ? t('lvl.sceneHint')
    : verified ? t('lvl.verifiedHint') : verify ? t('lvl.verifyHint') : review ? t('lvl.estimateHint') : t('lvl.autoHint')
  const saveText = manual || byScene ? t('lvl.savePreset') : t('lvl.saveN', { n: unsaved.length })
  const retryOnly = !review && !fresh && !!failed.length && !verify

  return (
    <div className="view lvl">
      <InputRail inDbfs={inLive ? sampler.sample?.input_dbfs ?? null : null}
        outDb={meter ? loudest(meter) : null} armed={sampler.state === 'armed'}
        thresholdDbfs={sampler.sample?.threshold_dbfs ?? -40} trimDb={inLive ? sampler.gainDb : sampler.actualDb}
        trimLocked={blocked} onTrim={sampler.setActualDb} />
      <div className="lvl-main">
        <div className="lvl-top">
          <DeviceIcon model={model} />
          <div className="lvl-live" role="status">
            <span className="eyebrow"><StatusDot tone="ok" />{model}</span>
            <strong title={status}>{status}{current && loaded && !loading && !sceneBusy &&
              <small> · {SCENES[loaded.scene]} {loaded.sceneLabels?.[loaded.scene]}</small>}</strong>
          </div>
          {bench.length > 0 && !byScene && addCurrent}
          {(!loaded && !loading || conflict) && !run &&
            <Button size="sm" disabled={blocked || loading} onClick={() => {
              if (conflict) { setError(null); refresh(n => n + 1) }
              else void guard('retry', async () => setLoaded(await window.patchbay.leveling.state()))
            }}>{t('cs.retry')}</Button>}
          <Button size="sm" disabled={blocked} onClick={() => setPreview(true)}>{t('preview.open')}</Button>
          <Button size="sm" className="bt-help" title={t('lvl.howThisWorks')} aria-label={t('lvl.howThisWorks')}
                  onClick={() => setHelping(true)}>?</Button>
          <SegmentedControl aria-label={t('lvl.title')} value={mode} disabled={blocked} onChange={changeMode}
            options={[{ value: 'manual', label: t('lvl.manual') }, { value: 'auto', label: t('lvl.auto') }]} />
        </div>
        <RiffTransport sampler={sampler} playing={playing} onPlay={() => void togglePlay()}
          presetName={loaded?.name ?? (loading ? t('lvl.drawer.loading') : null)}
          running={run?.kind === 'measure' || sceneBusy || !!auditing}
          disabled={!!busy || loading || !!run} readOnly={staged} primary={!manual && !staged && primary === 'rec'} />

        <div className="bt-head">
          {manual ? <strong>{t('lvl.presets')} · {bench.length}</strong> :
            <SegmentedControl aria-label={t('lvl.scope')} value={scope} disabled={frozen}
              onChange={value => { setRemoved(null); setScope(value) }}
              options={[{ value: 'presets', label: t('lvl.presets') + ' · ' + bench.length },
                { value: 'scenes', label: t('lvl.drawer.scenes') + ' · 8', disabled: !slot || loading,
                  title: !slot ? t('lvl.loadHint') : t('lvl.sceneHint') }]} />}
          {!byScene && !!bench.length && addButton}
          <span className="grow" />
          {manual && <Chip wide active={!!autoSave} title={t('lvl.autosaveTitle')} disabled={blocked}
            onClick={() => void act(() => window.patchbay.setPrefs({ benchAutoSave: !autoSave }))}>
            {autoSave ? '✓ ' : ''}{t('lvl.autosave')}</Chip>}
          <span className="lvl-target">
            <span title={t('msd.targetHint')}>{t('msd.target')}</span>
            <LanguageSwitcher className="cs-picker" size="sm" aria-label={t('msd.target')} align="end"
              value={String(target)} disabled={frozen} onChange={v => setTarget(Number(v))}
              options={TARGETS.map(n => ({ value: String(n), label: n + ' LUFS' }))} />
          </span>
        </div>

        <BenchTable items={items} manual={manual} scenes={byScene} target={target}
          locked={blocked || !manual && staged} staged={staged} loading={loading}
          onSelect={v => byScene ? setSceneSel(v.map(Number)) : setChosen(v)}
          onLoad={goto} onRemove={drop} onRetry={id => measureAll([id], false)}
          onEdit={(id, value, relative) => setProposals(p => {
            if (value == null) return forget(p, id)
            const db = safeTrim(rows[id], value + (relative ? safeTrim(rows[id], p[id]) ?? 0 : 0))
            return db == null ? p : { ...p, [id]: db }
          })}
          empty={<div className="bt-empty">
            <strong>{t('lvl.emptyTitle')}</strong><span>{t('lvl.emptyBody')}</span>
            <div>{addCurrent}{addButton}</div>
          </div>}
          editor={bench.length > 0 && (loading ? <div className="drw skeleton" aria-label={status} aria-busy>
            {SCENES.map(s => <i key={s} className="bt-placeholder" />)}
          </div> : preset ? <RowDrawer key={[focusId, source, target].join(":")} preset={preset} level={level}
            busy={!!busy || busyAll || !!run || inLive} onLevel={applyLevel} onCommit={commit} onTrim={trim} onScene={pickScene}
            tools={{ target, step: autoStep, ready: canMeasure, hasRiff: sampler.ready,
              onBusy: v => { setBusy(v ? 'tool' : null); if (v) setAutoStep(null) },
              onTrimmed: async () => {
                mark(true, 'auto')
                if (focusId) clearReadings(focusId)
                setLoaded(await window.patchbay.leveling.state())
              } }} />
            : <div className="bt-empty">{t('lvl.loadHint')}</div>)}
        />

        <div className="bt-foot">
          <div className="bt-copy" role={warning ? 'alert' : 'status'}>
            {(staged || running || !(sampler.error || sampler.audioWarning)) && <strong>{headline}</strong>}
            <span className={'bt-foot-text' + (warning ? ' warn' : '')} title={warning || hint}>
              {warning || (removed && undoRemove ? t('lvl.removed', { name: removed.slot.name }) : hint)}
            </span>
          </div>
          {(error || sampler.error) && <Button size="sm" icon aria-label={t('lvl.dismiss')}
            onClick={error ? () => setError(null) : sampler.dismiss}>×</Button>}
          {undoRemove}
          {canStop ? <Button size="sm" onClick={stopRun}>{t('lvl.stop')}</Button> : staged ? <>
            <Button size="sm" disabled={blocked || loading} onClick={undoAll}>{manual || byScene ? t('lvl.revert') : t('lvl.undo')}</Button>
            <Button size="sm" disabled={blocked || loading} variant="primary" onClick={() => void saveAll()}>{saveText}</Button>
          </> : !manual && count > 0 && <>
            {!byScene && appliedIds(written).length > 0 && <Button size="sm" disabled={blocked || loading} onClick={undoAll}>{t('lvl.undo')}</Button>}
            <Button size="sm" disabled={!canMeasure} onClick={() => void audition()}>{t('lvl.listen')}</Button>
            <Button size="sm" disabled={!canMeasure} variant={review || primary === 'rec' ? 'ghost' : 'primary'}
                    onClick={() => measureAll(retryOnly ? failed : undefined)}>
              {verify ? t('lvl.verify', { n: savedIds.length }) : retryOnly ? t('cs.retry') : review || verified ? t('lvl.remeasure') : t('lvl.measure', { n: count })}
            </Button>
            {review && <Button size="sm" variant="primary" disabled={!canMeasure}
              onClick={() => setConfirm('apply')}>{t('lvl.applyN', { n: pending.length })}</Button>}
          </>}
        </div>
        <Dock outputs={meter} disabled={blocked || loading} />
      </div>

      {confirm && <Dialog title={confirm === 'apply' ? t('lvl.applyTitle', { n: pending.length })
        : confirm === 'leave' ? t('lvl.leaveTitle') : t('lvl.revertTitle')} onClose={() => setConfirm(null)}>
        <div className="dialog-body">
          <p className="fine">{confirm === 'apply' ? t(byScene ? 'lvl.sceneHint' : 'lvl.applyHint')
            : t(confirm === 'leave' ? 'lvl.leaveHint' : 'lvl.revertHint')}</p>
          {confirm === 'leave' && (manual || byScene) && <p className="fine">{t('lvl.revertHint')}</p>}
          {confirm === 'apply' && items.filter(i => pending.includes(i.id)).map(i =>
            <div className="drw-lane" key={i.id}><span>{i.code} {i.name}</span>
              <b>{safeTrim(rows[i.id], i.proposal)?.toFixed(1)} dB</b></div>)}
        </div>
        <ModalActions>
          <Button onClick={() => setConfirm(null)}>{t('pick.cancel')}</Button>
          {confirm === 'leave' && <Button variant="danger" onClick={async () => {
            setConfirm(null)
            await revert()
            if (!unsavedIds(writtenRef.current).length) afterLeave.current?.()
          }}>{t('lvl.discard')}</Button>}
          <Button variant={confirm === 'revert' ? 'danger' : 'primary'} onClick={() => {
            setConfirm(null)
            if (confirm === 'apply') applyAll()
            else if (confirm === 'revert') void revert()
            else void saveAll().then(ok => { if (ok) afterLeave.current?.() })
          }}>{confirm === 'apply' ? t('lvl.applyTrims') : confirm === 'leave' ? saveText : t('lvl.revert')}</Button>
        </ModalActions>
      </Dialog>}
      {preview && <Dialog title={t('preview.title')} onClose={() => setPreview(false)} cardClassName="rp-card">
        <div className="dialog-body"><RiffPreview /></div>
      </Dialog>}
      {helping && <LevelingHelp onClose={() => setHelping(false)} />}
      {picking && <PresetPicker slots={bench} mini={mini} disabled={frozen} onClose={() => setPicking(false)} onAdd={add} />}
    </div>
  )
}
