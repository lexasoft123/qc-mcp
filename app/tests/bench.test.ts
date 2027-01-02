import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  activeSlot, appliedIds, applyPlan, attribute, focusIndex, forget, forgetApplied, isDirty, leave, markSaved, nextStep, note, noteApply,
  levelFeedback, matchesPreset, movedSlots, presetLabel, safeTrim, savePlan, saveTrim, slotId, unsavedIds
} from '../src/renderer/src/bench.ts'
import type { BenchSlot, PresetState, ReportRow } from '../src/shared/types.ts'

const slot = (p: Partial<BenchSlot> & { name: string }): BenchSlot =>
  ({ folderKey: 'f1', position: 0, cloudId: '', scene: null, ...p })

// Two Downloads presets: both position 0, told apart only by cloud id.
const dl1 = slot({ name: 'Cloud A', folderKey: 'downloads', position: 0, cloudId: 'c-aaa' })
const dl2 = slot({ name: 'Cloud B', folderKey: 'downloads', position: 0, cloudId: 'c-bbb' })
const s3 = slot({ name: 'Third', position: 3 })
const s7 = slot({ name: 'Seventh', position: 7 })

test('by-ear edits ignore late reads and settle once after the last lane write', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const feedback = levelFeedback()
  const events: string[] = []
  const read = () => { events.push('read') }
  const save = () => { events.push('save') }
  let release!: () => void
  const stale = new Promise<PresetState>(resolve => {
    release = () => resolve({ ...s3, isFactory: false, scene: 0, sceneLabels: [], lanes: [] })
  })
  const before = feedback.read(() => stale, read)
  await Promise.resolve()
  let written!: (ok: boolean) => void
  feedback.writing(new Promise(resolve => { written = resolve }))
  feedback.settle(null, read)
  t.mock.timers.tick(100)
  feedback.settle(save, read)
  release()
  await before
  t.mock.timers.tick(500)
  assert.deepEqual(events, [])
  written(true)
  await Promise.resolve()
  assert.deepEqual(events, ['save'])
  feedback.settle(save, read)
  feedback.cancel()
  t.mock.timers.tick(500)
  await Promise.resolve()
  assert.deepEqual(events, ['save'])
})

test('a setlist reorder cannot put Surfy Ray Vaughan controls under SOLDANO', () => {
  const soldano = slot({ name: 'SOLDANO', position: 2, scene: 4 })
  const bench = [slot({ name: 'LONESTAR COOL' }), soldano, dl1]
  const live: PresetState = {
    name: 'Surfy Ray Vaughan', folderKey: 'f1', position: 2, isFactory: false,
    scene: 0, sceneLabels: ['SURF', 'SRV'], lanes: []
  }
  assert.equal(matchesPreset(soldano, live), false)
  assert.equal(presetLabel(live, true), '1C Surfy Ray Vaughan')
  const folder = { key: 'f1', name: 'My Presets', isFactory: false, isDownloads: false,
    presets: [{ ...bench[0], position: 1 }, { ...soldano, name: live.name }, { ...soldano, position: 3 }] }
  const fixed = movedSlots(bench, folder)
  assert.deepEqual(fixed, [{ ...bench[0], position: 1 }, { ...soldano, position: 3 }, dl1])
  assert.equal(focusIndex(fixed, activeSlot(live)), -1)
  assert.ok(matchesPreset(fixed[1], { ...live, name: 'SOLDANO', position: 3 }))
  assert.equal(movedSlots(fixed, folder), fixed)
  assert.equal(movedSlots(bench, { ...folder, key: 'other' }), bench)
  assert.equal(movedSlots([soldano], { ...folder, presets: [...folder.presets, soldano] })[0], soldano)
  assert.equal(movedSlots([soldano, s3], folder)[0], soldano, 'never collide with an unresolved row')
  assert.equal(matchesPreset(dl1, { ...live, cloudId: dl1.cloudId, position: null }), true)
  assert.equal(matchesPreset(dl2, { ...live, cloudId: dl1.cloudId, position: null }), false)
  assert.equal(presetLabel({ ...live, position: 5 }, true), '2B Surfy Ray Vaughan')
  assert.equal(presetLabel({ ...live, position: 5 }, false), '1F Surfy Ray Vaughan')
})

test('Apply includes only selected finite corrections and preserves zero overrides', () => {
  const rows = {
    [slotId(dl1)]: { position: 0, error: 'silence' },
    [slotId(dl2)]: { position: 0, correction_db: 2, row: 1 },
    [slotId(s3)]: { position: 3, correction_db: -1.5, row: 0 },
    [slotId(s7)]: { position: 7, correction_db: 3 }
  }
  assert.deepEqual(applyPlan([dl1, dl2, s3], rows, { [slotId(dl2)]: 0 }), [
    { slot: dl2, db: 0, row: 1 }, { slot: s3, db: -1.5, row: 0 }
  ])
  assert.deepEqual(applyPlan([dl1], rows, {}), [])
  assert.deepEqual(applyPlan([dl1, dl2], {}, { [slotId(dl1)]: NaN }), [])
})

test('the review and the write agree at the true peak limit and skip completed or failed rows', () => {
  const reading = { position: 3, measured: -22, correction_db: 4, true_peak: -2.29 }
  assert.equal(safeTrim(reading), 1.2)
  assert.equal(safeTrim(reading, -1.5), -1.5)
  assert.equal(safeTrim({ ...reading, true_peak: -0.8 }), -0.2)
  assert.equal(applyPlan([s3], { [slotId(s3)]: reading }, { [slotId(s3)]: 3 })[0].db, 1.2)
  for (const stage of [{ applied: 0 }, { verified: true }, { error: 'silent' }]) {
    assert.deepEqual(applyPlan([s3], { [slotId(s3)]: { ...reading, ...stage } }, {}), [])
  }
})

test('two Downloads presets are two slots, not one', () => {
  assert.notEqual(slotId(dl1), slotId(dl2))
  assert.equal(slotId(s3), 'f1:3')
  assert.equal(focusIndex([dl1, dl2, s3], slotId(dl2)), 1)
  assert.equal(focusIndex([dl1, dl2, s3], null), -1)
  assert.equal(focusIndex([dl1, s3], slotId(dl2)), -1, 'a dropped focus is no focus')
})

test('one written record: noted, saved, forgotten', () => {
  let w = note({}, 'a', 2.5, 'apply')
  w = note(w, 'b', null, 'ear')
  assert.deepEqual(unsavedIds(w).sort(), ['a', 'b'])
  assert.ok(isDirty(w, 'a') && isDirty(w, 'b'))
  assert.equal(isDirty(w, null), false)
  assert.equal(isDirty(w, 'nope'), false)

  w = markSaved(w, 'a')
  assert.deepEqual(unsavedIds(w), ['b'])
  assert.equal(isDirty(w, 'a'), false, 'saved is not dirty')
  assert.ok(w.a, 'but the record stays, so the row can say "saved"')
  assert.equal(markSaved(w, 'ghost'), w, 'saving nothing changes nothing')

  w = forget(w, 'b')
  assert.deepEqual(Object.keys(w), ['a'])
  assert.equal(forget(w, 'ghost'), w)
  assert.deepEqual(forget({ a: 0 }, 'a'), {})
})

test('a fresh note on a saved id makes it unsaved again', () => {
  let w = markSaved(note({}, 'a', 1, 'apply'), 'a')
  w = note(w, 'a', 1.5, 'apply')
  assert.equal(w.a.saved, false)
  assert.equal(w.a.db, 1.5)
})

test('Undo trims forgets what Apply wrote and nothing else', () => {
  const w = note(note(note({}, 'a', 2, 'apply'), 'b', null, 'ear'), 'c', -1, 'apply')
  assert.deepEqual(appliedIds(w).sort(), ['a', 'c'])
  assert.deepEqual(Object.keys(forgetApplied(w)), ['b'])
})

test('leaving a preset loses by-ear edits and keeps Apply trims', () => {
  const w = note(note(note({}, 'a', 2, 'apply'), 'b', null, 'ear'), 'c', null, 'scenes')

  const kept = leave(w, 'a')
  assert.equal(kept.lost, null, 'an Apply trim is a number: re-writable before save')
  assert.equal(kept.next, w)

  const ear = leave(w, 'b')
  assert.equal(ear.lost?.source, 'ear')
  assert.equal(ear.next.b, undefined)

  const sc = leave(w, 'c')
  assert.equal(sc.lost?.source, 'scenes')

  assert.equal(leave(w, null).lost, null)
  assert.equal(leave(markSaved(w, 'b'), 'b').lost, null, 'saved edits are in the file')
})

const row = (position: number, extra: Partial<ReportRow> = {}): ReportRow =>
  ({ position, measured: -20, ...extra })

test('a measured event is attributed by the index the run announced', () => {
  const sent = [dl1, dl2, s3]
  assert.equal(attribute(sent, 0, row(0)), slotId(dl1))
  assert.equal(attribute(sent, 1, row(0)), slotId(dl2), 'same position, different slot')
  assert.equal(attribute(sent, 2, row(3)), slotId(s3))
})

test('when index and position disagree, a unique position still answers', () => {
  const sent = [dl1, s3, s7]
  // the measuring event for s7 was missed; the index still points at s3
  assert.equal(attribute(sent, 1, row(7)), slotId(s7))
  assert.equal(attribute(sent, null, row(3)), slotId(s3))
})

test('an ambiguous row is nobody\'s, never a guess', () => {
  const sent = [dl1, dl2, s3]
  assert.equal(attribute(sent, 2, row(0)), null, 'two Downloads slots share position 0')
  assert.equal(attribute(sent, null, row(0)), null)
  assert.equal(attribute(sent, 9, row(9)), null, 'nothing at that index or position')
  assert.equal(attribute([], 0, row(0)), null)
})

// ── the single primary ─────────────────────────────────────────────────

test('exactly one primary, walking record → measure → apply → save', () => {
  const base = { hasTake: false, measured: 0, selected: 5, unsaved: 0, running: false }
  assert.equal(nextStep(base), 'rec')
  assert.equal(nextStep({ ...base, hasTake: true }), 'measure')
  assert.equal(nextStep({ ...base, hasTake: true, measured: 5 }), 'apply')
  assert.equal(nextStep({ ...base, hasTake: true, measured: 5, unsaved: 2 }), 'save')
  assert.equal(nextStep({ ...base, unsaved: 1 }), 'save', 'a by-ear edit with no riff still wants saving')
  assert.equal(nextStep({ ...base, hasTake: true, measured: 5, selected: 0 }), 'measure', 'nothing selected: Apply is dead')
})

test('a run in progress has no next step', () => {
  for (const f of [
    { hasTake: false, measured: 0, selected: 5, unsaved: 0 },
    { hasTake: true, measured: 5, selected: 5, unsaved: 3 }
  ]) assert.equal(nextStep({ ...f, running: true }), null)
})

test('every reachable state yields at most one primary', () => {
  const seen = new Set<string>()
  for (const hasTake of [false, true]) for (const measured of [0, 3]) for (const selected of [0, 3])
    for (const unsaved of [0, 2]) for (const running of [false, true]) {
      const s = nextStep({ hasTake, measured, selected, unsaved, running })
      assert.ok(s === null || ['rec', 'measure', 'apply', 'save'].includes(s))
      seen.add(String(s))
    }
  assert.deepEqual([...seen].sort(), ['apply', 'measure', 'null', 'rec', 'save'])
})

// ── Save-all that saves ────────────────────────────────────────────────

test('the loaded preset saves as it stands, and first', () => {
  const w = note(note({}, 'b', 2, 'apply'), 'a', null, 'ear')
  assert.deepEqual(savePlan(w, 'a', ['b', 'a']), [
    { id: 'a', how: 'save' }, { id: 'b', how: 'reapply', db: 2 }
  ])
})

test('an Apply trim elsewhere is applied again after the recall, not just re-saved', () => {
  const w = note(note({}, 'a', 3.4, 'apply'), 'b', -0.2, 'apply')
  assert.deepEqual(savePlan(w, null, ['a', 'b']), [
    { id: 'a', how: 'reapply', db: 3.4 }, { id: 'b', how: 'reapply', db: -0.2 }
  ])
})

test('by-ear and scene edits are only saved while loaded', () => {
  const w = note(note({}, 'a', null, 'ear'), 'b', null, 'scenes')
  assert.deepEqual(savePlan(w, null, ['a', 'b']), [], 'unrecoverable off the device: not offered')
  assert.deepEqual(savePlan(w, 'b', ['a', 'b']), [{ id: 'b', how: 'save' }])
})

test('saved records and slots off the bench are left alone', () => {
  const w = markSaved(note(note({}, 'a', 1, 'apply'), 'gone', 2, 'apply'), 'a')
  assert.deepEqual(savePlan(w, 'a', ['a']), [])
})

test('the last actually applied slot is saved first even when focus was elsewhere', () => {
  const earlier = noteApply({}, slotId(s3), 0, -3, 0)
  const written = noteApply(earlier, slotId(s7), 2, -2, 3)
  const live: PresetState = {
    folderKey: s7.folderKey, position: s7.position, name: s7.name, isFactory: false,
    scene: 0, sceneLabels: [], lanes: []
  }
  assert.deepEqual(savePlan(written, activeSlot(live), [slotId(s3), slotId(s7)]), [
    { id: slotId(s7), how: 'save' },
    { id: slotId(s3), how: 'reapply', db: 3 }
  ])
})

test('a repeated apply retains the first absolute baseline for undo after a recall', () => {
  const id = slotId(s3)
  const applied = noteApply({}, id, 2, -3, 1)
  const repeated = noteApply(applied, id, 2, 1, 4.5)
  assert.deepEqual(repeated[id].baseline, { row: 2, db: -3, appliedDb: 4.5 })
})

test('an apply after saving uses the saved level as its undo baseline', () => {
  const id = slotId(s3)
  const saved = markSaved(noteApply({}, id, 0, -3, 0.4), id)
  const next = noteApply(saved, id, 0, 0.4, 1.2)
  assert.deepEqual(next[id].baseline, { row: 0, db: 0.4, appliedDb: 1.2 })
  assert.equal(isDirty(next, id), true)
})

test('saving a reopened Apply uses the absolute target and live edits keep their grid', () => {
  const id = slotId(s3)
  const staged = noteApply({}, id, 2, -3, 0.4)
  assert.deepEqual(saveTrim(staged[id]), { row: 2, db: 0.4 })
  for (const source of ['ear', 'auto', 'scenes'] as const)
    assert.equal(saveTrim(note(staged, id, null, source)[id]), undefined)
})
