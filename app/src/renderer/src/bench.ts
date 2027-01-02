import type { BenchSlot, PresetFolder, PresetState, ReportRow } from '@shared/types'

/**
 * The bench's bookkeeping, without React.
 *
 * Everything the Leveling view knows about a preset — its report row, the
 * correction proposed for it, whether a trim reached the device, whether that
 * trim reached the file — is keyed here by ONE identity, and the record of
 * what was written has ONE shape. It used to be five maps keyed by bench
 * position next to a `focus` that was an index into the bench array, and two
 * of those maps (`dirty`, `applied`) meant the same thing without ever being
 * reconciled.
 *
 * No `window`, no i18n: `npm test` reaches this file directly.
 */

/**
 * A bench slot's identity.
 *
 * Downloads presets all report position 0 — their real key is the cloud id —
 * so keying on folder+position alone collapses a whole cloud folder into one
 * slot, in selection AND in React's reconciler.
 */
export const slotId = (s: { folderKey: string; position: number; cloudId: string }): string =>
  s.cloudId || `${s.folderKey}:${s.position}`

export const activeSlot = (p: PresetState): string | null =>
  p.cloudId || (p.folderKey && p.position !== null ? slotId({
    folderKey: p.folderKey, position: p.position, cloudId: ''
  }) : null)

export const focusIndex = (bench: BenchSlot[], focusId: string | null): number =>
  focusId === null ? -1 : bench.findIndex((b) => slotId(b) === focusId)

export const matchesPreset = (slot: BenchSlot, preset: PresetState): boolean =>
  slotId(slot) === activeSlot(preset) && (Boolean(slot.cloudId) || slot.name === preset.name)

export function slotCode(p: PresetState | BenchSlot, mini: boolean): string {
  if (p.cloudId || p.position === null) return ''
  const width = mini ? 4 : 8
  return `${Math.floor(p.position / width) + 1}${'ABCDEFGH'[p.position % width]}`
}

export function presetLabel(p: PresetState, mini: boolean): string {
  return [slotCode(p, mini), p.name].filter(Boolean).join(' ')
}

/** Only the latest edit may publish a QC readback or start an automatic save. */
export function levelFeedback() {
  let version = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let writes = Promise.resolve(true)
  function cancel(): void {
    version++
    clearTimeout(timer)
    timer = undefined
  }
  return {
    cancel,
    finished: () => writes,
    writing(pending: Promise<boolean>) {
      cancel()
      writes = pending
    },
    async read(get: () => Promise<PresetState>, publish: (state: PresetState) => void) {
      if (timer !== undefined) return
      const request = ++version
      await writes
      if (request !== version) return
      const state = await get()
      if (request === version) publish(state)
    },
    settle(save: (() => void) | null, read: () => void) {
      cancel()
      const edit = version
      timer = setTimeout(async () => {
        const ok = await writes
        if (edit !== version) return
        timer = undefined
        if (save && ok) save()
        else read()
      }, save ? 250 : 350)
    }
  }
}

/** Reordering a setlist moves several rows at once. Never guess across folders or duplicate names. */
export function movedSlots(bench: BenchSlot[], folder: PresetFolder): BenchSlot[] {
  if (folder.isDownloads) return bench
  const next = bench.map(slot => {
    if (slot.cloudId || slot.folderKey !== folder.key || !slot.name) return slot
    const hits = folder.presets.filter(p => p.name === slot.name)
    if (hits.length !== 1 || hits[0].position === slot.position) return slot
    return { ...slot, position: hits[0].position }
  })
  if (new Set(next.map(slotId)).size !== next.length) return bench
  return next.some((slot, i) => slot !== bench[i]) ? next : bench
}

/**
 * Something this session changed on the device that the preset FILE does not
 * yet hold. One record, one yellow dot, one meaning.
 *
 * `db` is the trim as a delta from the file, when it is known: an Apply knows
 * exactly what it wrote and can write it again after a reload; a by-ear knob
 * gesture or a scene-levelling pass only knows that the device now differs.
 */
export interface Written {
  db: number | null
  source: 'apply' | 'ear' | 'auto' | 'scenes'
  /** The trim has since been saved into the preset. Stays in the record so the
   *  row can say "saved" — a reload would then find it in the file. */
  saved: boolean
  baseline?: { row: number; db: number; appliedDb: number }
}

export type WrittenMap = Record<string, Written>

export const note = (w: WrittenMap, id: string, db: number | null, source: Written['source']): WrittenMap =>
  ({ ...w, [id]: { db, source, saved: false } })

export const noteApply = (
  w: WrittenMap, id: string, row: number, before: number, after: number
): WrittenMap => {
  const previous = w[id]
  const baseline = previous?.saved ? undefined : previous?.baseline
  const db = baseline?.row === row ? baseline.db : before
  return { ...w, [id]: {
    db: after - db, source: 'apply', saved: false, baseline: { row, db, appliedDb: after }
  } }
}

export function saveTrim(record: Written | undefined): { row: number; db: number } | undefined {
  if (record?.source !== 'apply') return undefined
  if (!record.baseline) throw new Error('No verified trim to save')
  return { row: record.baseline.row, db: record.baseline.appliedDb }
}

export const markSaved = (w: WrittenMap, id: string): WrittenMap =>
  w[id] ? { ...w, [id]: { ...w[id], saved: true } } : w

export const forget = <T>(w: Record<string, T>, id: string): Record<string, T> => {
  if (!Object.hasOwn(w, id)) return w
  const { [id]: _gone, ...rest } = w
  return rest
}

/** Drop every record that came from an Apply — what `revertLevels` undoes. */
export const forgetApplied = (w: WrittenMap): WrittenMap =>
  Object.fromEntries(Object.entries(w).filter(([, x]) => x.source !== 'apply'))

/** The loaded preset differs from its file. */
export const isDirty = (w: WrittenMap, id: string | null): boolean =>
  id !== null && w[id] !== undefined && !w[id].saved

export const unsavedIds = (w: WrittenMap): string[] =>
  Object.keys(w).filter((id) => !w[id].saved)

export const appliedIds = (w: WrittenMap): string[] =>
  Object.keys(w).filter((id) => w[id].source === 'apply')

/**
 * Leaving a preset: a recall reloads the next one from flash, so whatever this
 * one held only in the device's working grid is gone.
 *
 * An Apply's trim is a known number and can be written again before a save
 * (that is what Save-all does), so it stays. A by-ear or per-scene edit cannot
 * be reconstructed — it is dropped, and returned so the caller can say so.
 */
export const leave = (w: WrittenMap, id: string | null): { next: WrittenMap; lost: Written | null } => {
  if (id === null) return { next: w, lost: null }
  const x = w[id]
  if (!x || x.saved || x.source === 'apply') return { next: w, lost: null }
  return { next: forget(w, id), lost: x }
}

/**
 * Which slot a `measured` event is about.
 *
 * The service names a row only by `position` (leveling.py builds it from the
 * request), and every Downloads preset has position 0. But the run measures
 * `sent` in order and announces each index in a `measuring` event first, so the
 * index is the primary key and the position is the check on it. When the two
 * disagree — an event arrived out of order — a position that names exactly one
 * slot still answers; anything else is `null`, never a guess.
 */
export function attribute(sent: BenchSlot[], index: number | null, row: ReportRow): string | null {
  const at = index !== null ? sent[index] : undefined
  if (at && at.position === row.position) return slotId(at)
  const byPos = sent.filter((b) => b.position === row.position)
  return byPos.length === 1 ? slotId(byPos[0]) : null
}

/** Display and write the same tenth of a dB. Never round up through the peak limit. */
export function safeTrim(row: Pick<ReportRow, 'correction_db' | 'true_peak'>, proposal?: number): number | undefined {
  const db = proposal ?? row.correction_db
  if (db == null || !Number.isFinite(db)) return undefined
  const headroom = row.true_peak == null ? 12 : Math.floor((-1 - row.true_peak) * 10 + 1e-8) / 10
  return Math.min(headroom, 12, Math.max(-12, Math.round(db * 10) / 10))
}

export type Reading = ReportRow & {
  applied?: number
  verified?: boolean
  before?: number
}

export function applyPlan(selected: BenchSlot[], rows: Record<string, Reading>, proposals: Record<string, number>) {
  return selected.flatMap((slot) => {
    const id = slotId(slot)
    const row = rows[id]
    if (!row || row.error || row.applied != null || row.verified) return []
    const db = safeTrim(row, proposals[id])
    return db != null ? [{ slot, db, row: row.row }] : []
  })
}

/**
 * The one accented button.
 *
 * Exactly one control on the screen is primary at a time, and it walks the
 * job: record a riff, measure, apply, save. A first-time user and a returning
 * one get the same obvious next action without a paragraph explaining the
 * screen — and nothing else may claim the accent.
 */
export type Step = 'rec' | 'measure' | 'apply' | 'save' | null

export function nextStep(f: {
  hasTake: boolean
  measured: number
  selected: number
  unsaved: number
  /** A run owns the device: nothing is the next thing to do. */
  running: boolean
}): Step {
  if (f.running) return null
  if (f.unsaved > 0) return 'save'
  if (!f.hasTake) return 'rec'
  if (f.measured === 0 || f.selected === 0) return 'measure'
  return 'apply'
}

/**
 * What Save-all has to do, per slot.
 *
 * The naive version — open each preset, save it — writes nothing: the trim
 * lives in the device's working grid, so recalling the preset reloads the
 * file OVER the trim and saves it back onto itself. Stage the loaded slot
 * first, then reapply the stored absolute trim for every Apply record, even
 * if its slot is active after a recall. A by-ear or per-scene edit
 * elsewhere cannot be reconstructed and is not offered — it is only ever
 * saved while its preset is loaded.
 */
export type SaveAction =
  | { id: string; how: 'save' }
  | { id: string; how: 'reapply'; db: number }

export function savePlan(w: WrittenMap, loadedId: string | null, ids: string[]): SaveAction[] {
  const out: SaveAction[] = []
  // the loaded one first: its edits exist only until the next recall
  if (loadedId !== null && ids.includes(loadedId) && isDirty(w, loadedId)) {
    out.push({ id: loadedId, how: 'save' })
  }
  for (const id of ids) {
    if (id === loadedId) continue
    const x = w[id]
    if (!x || x.saved) continue
    if (x.source === 'apply' && x.db !== null) out.push({ id, how: 'reapply', db: x.db })
  }
  return out
}
