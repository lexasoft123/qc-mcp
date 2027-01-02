import { useCallback, useEffect, useRef, useState } from 'react'
import type { AudioState, RecordedDI, RiffList, SampleState } from '@shared/types'
import { cleanError } from './derive.js'
import { t } from './i18n.js'

export const maxCustomDIs = 8
export const guitarDIs = (['Chords', 'Chug', 'Dynamics', 'Lead'] as const)
  .flatMap(part => [`${part} · Strat`, `${part} · Les Paul`] as const)

/**
 * The reference-riff recorder, as state.
 *
 * Owned by the view rather than by the transport that draws it, because two
 * other things read it: the input rail follows the DI level while the recorder
 * is armed or rolling, and the drawer's tools need to know a take exists. The
 * transport is just the face.
 *
 * Nothing here is on a clock — the first note starts the take and the silence
 * after it ends the take — so the service is polled only while armed or
 * recording, never at rest.
 */

const POLL_MS = 150

export type RecorderState = 'idle' | 'armed' | 'recording' | 'done'

export interface Sampler {
  audio: AudioState | null
  sample: SampleState | null
  riffs: RiffList | null
  transitioning: boolean
  state: RecorderState
  /** There is a take to measure with and the recorder is at rest. */
  ready: boolean
  /** Seconds of quiet left before the take ends itself; null unless recording. */
  silenceLeft: number | null
  /** The requested source, or an empty string while restoring the active reference. */
  loadingRiff: string | null
  error: string | null
  audioWarning: string | null
  gainDb: number
  setGainDb: (db: number) => void
  actualDb: number | null
  setActualDb: (db: number) => void
  confirmDb: number | null
  confirmGain: (choice: 'apply' | 'keep' | 'cancel') => void
  keep: () => Promise<void>
  discard: () => Promise<void>
  pick: (name: string) => Promise<void>
  refresh: () => Promise<void>
  /** What the footswitch does right now: arm, stop, or cancel. */
  foot: () => void
  dismiss: () => void
}

export function useSampler(live: boolean, onTake?: (take: RecordedDI) => Promise<void>): Sampler {
  const presets = !!onTake
  const take = useRef(onTake)
  take.current = onTake
  const [transitioning, setTransitioning] = useState(false)
  const [gainDb, setGainDb] = useState(0)
  const [actualDb, setActualDb] = useState<number | null>(null)
  const [confirmDb, setConfirmDb] = useState<number | null>(null)
  const ownsInput = useRef(false)
  const generation = useRef(0)
  const [audio, setAudio] = useState<AudioState | null>(null)
  const [sample, setSample] = useState<SampleState | null>(null)
  const [riffs, setRiffs] = useState<RiffList | null>(null)
  const [loadingRiff, setLoadingRiff] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const poll = useRef<ReturnType<typeof setInterval> | null>(null)
  const quietSince = useRef<number | null>(null)

  // The service owns the active Leveling reference. Read it back after a
  // library edit too: removing the active DI can restore the legacy take.
  const refresh = useCallback(async (name?: string): Promise<void> => {
    const before = generation.current
    const api = window.patchbay.leveling
    setLoadingRiff(name ?? '')
    try {
      let picked: SampleState | null = null
      if (name !== undefined) {
        try {
          const s = await api.useRiff(name)
          if (s.error) throw Error(s.error)
          picked = s
        } catch (e) {
          // A failed selection can still follow a successful write. Refresh
          // the menu and restore the active reference before offering Play.
          if (before !== generation.current) return
          setError(cleanError(String(e)))
        }
      }
      const [a, list] = await Promise.all([api.audio(), api.riffs()])
      const info = picked ?? (a.sample ? await api.sampleStatus() : null)
      if (before !== generation.current) return
      setAudio(a)
      setRiffs(list)
      setSample(info)
      const failure = info?.error || list.error
      if (failure) setError(failure)
    } catch (e) {
      if (before !== generation.current) return
      setError(cleanError(String(e)))
      setSample(null)
      setAudio(null)
      setRiffs(null)
    } finally {
      if (before === generation.current) setLoadingRiff(null)
    }
  }, [])

  const stopPoll = (): void => {
    if (poll.current) clearInterval(poll.current)
    poll.current = null
  }
  // Read back after disarming too. The player can change the trim on the QC.
  const capturing = sample?.state === 'armed' || sample?.state === 'recording'
  useEffect(() => {
    if (!live || capturing) return
    let active = true
    void window.patchbay.leveling.inputLevel().then(level => {
      if (active) setActualDb(level.db)
    }).catch(() => { if (active) setActualDb(null) })
    return () => { active = false }
  }, [live, capturing])

  useEffect(() => {
    setConfirmDb(null)
    if (!live) {
      setActualDb(null)
      setSample(null)
      setAudio(null)
      setRiffs(null)
      setLoadingRiff(null)
    } else if (!presets) void refresh()
    return () => {
      generation.current++
      stopPoll()
      if (ownsInput.current) {
        ownsInput.current = false
        void window.patchbay.leveling.sampleDiscard().catch(() => undefined)
      }
    }
  }, [presets, live, refresh])

  const keep = useCallback(async (): Promise<void> => {
    stopPoll()
    ownsInput.current = false
    setTransitioning(true)
    const before = generation.current
    try {
      // Both screens append a new recording. Never replace the old Leveling WAV.
      const saved = await window.patchbay.cloudTake()
      if (before !== generation.current) return
      if (saved.gainWarning) { setActualDb(null); setError(saved.gainWarning) }
      setSample(null)
      if (take.current) await take.current(saved)
      else if (saved.id) await refresh('di:' + saved.id)
      else {
        setError(t('lvl.tp.saveFailed'))
        await refresh()
      }
    } catch (e) {
      if (before !== generation.current) return
      setError(cleanError(String(e)))
      setSample(null)
      if (!take.current) await refresh()
    } finally { setTransitioning(false) }
  }, [refresh])

  /* A take ends by itself — on silence or at the cap — so the button cannot be
     what learns about it. */
  const watch = useCallback((): void => {
    stopPoll()
    const timer = setInterval(() => {
      window.patchbay.leveling
        .sampleStatus()
        .then((s) => {
          // A stale poll after stop or discard must never keep another take.
          if (poll.current !== timer) return
          setSample(s)
          if (s.state === 'recording') {
            const quiet = (s.input_dbfs ?? -99) < s.threshold_dbfs
            if (quiet && quietSince.current === null) quietSince.current = Date.now()
            if (!quiet) quietSince.current = null
          }
          if (s.state === 'done') { stopPoll(); void keep() }
          if (s.state === 'idle') { stopPoll(); ownsInput.current = false }
        })
        .catch(e => {
          if (poll.current !== timer) return
          stopPoll()
          ownsInput.current = false
          void window.patchbay.leveling.sampleDiscard().catch(() => undefined)
          setSample(null)
          setError((e as Error).message)
        })
    }, POLL_MS)
    poll.current = timer
  }, [keep])

  const arm = useCallback(async (db: number, confirmedDb?: number): Promise<void> => {
    setError(null); quietSince.current = null
    try {
      setTransitioning(true)
      const before = generation.current
      const s = await window.patchbay.leveling.sampleArm({ preview: true, gainDb: db, confirmedDb })
      if (s.error) throw new Error(s.error)
      if (s.confirm_gain_db !== undefined) {
        if (before === generation.current) {
          setActualDb(s.confirm_gain_db)
          setConfirmDb(s.confirm_gain_db)
        }
        return
      }
      if (before !== generation.current) {
        await window.patchbay.leveling.sampleDiscard()
        return
      }
      ownsInput.current = true
      setSample(s)
      watch()
    } catch (e) {
      ownsInput.current = false
      setError((e as Error).message)
    } finally { setTransitioning(false) }
  }, [watch])

  const discard = useCallback(async (): Promise<void> => {
    stopPoll(); quietSince.current = null
    ownsInput.current = false
    setTransitioning(true)
    try {
      const result = await window.patchbay.leveling.sampleDiscard()
      if (result.gain_warning) { setActualDb(null); setError(result.gain_warning) }
      if (take.current) { setSample(null); return }
      // discard answers only {state: idle}; the take already on disk is still
      // the reference, so read its facts back or the transport says "no riff"
      setSample(await window.patchbay.leveling.sampleStatus())
    } catch (e) { setError((e as Error).message) }
    finally { setTransitioning(false) }
  }, [])

  const pick = useCallback((name: string): Promise<void> => {
    setError(null)
    return refresh(name)
  }, [refresh])

  const state = (sample?.state ?? 'idle') as RecorderState
  const recording = state === 'recording'
  const armed = state === 'armed'
  const ready = live && !transitioning && Boolean(audio?.sample && sample?.path) && loadingRiff === null && !recording && !armed
  const silenceLeft = recording && quietSince.current !== null
    ? (sample?.silence_seconds ?? 1.5) - (Date.now() - quietSince.current) / 1000
    : null

  const foot = useCallback((): void => {
    if (!live || transitioning || loadingRiff !== null) return
    if (recording) void keep()
    else if (armed) void discard()
    else if (confirmDb === null) void arm(gainDb)
  }, [live, transitioning, loadingRiff, recording, armed, keep, discard, arm, gainDb, confirmDb])

  const confirmGain = (choice: 'apply' | 'keep' | 'cancel'): void => {
    setConfirmDb(null)
    if (confirmDb === null || choice === 'cancel' || !live || transitioning) return
    if (choice === 'keep') {
      setGainDb(confirmDb)
      void arm(confirmDb)
    } else void arm(gainDb, confirmDb)
  }

  return {
    audio, sample, riffs, state, transitioning, ready, silenceLeft, loadingRiff, error,
    audioWarning: audio && !audio.available ? `${t('lvl.tp.needsAudio')} ${audio.hint ?? ''}` : null,
    gainDb, setGainDb, actualDb, setActualDb, confirmDb, confirmGain,
    keep, discard, pick, refresh, foot, dismiss: () => setError(null)
  }
}
