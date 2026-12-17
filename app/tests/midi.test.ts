import { test } from 'node:test'
import assert from 'node:assert/strict'
import { changedSettings, controllers, footMessage, matchesControl, midiLabel, presetAddress, qcChanges } from '../src/renderer/src/midi.ts'
import { t } from '../src/shared/i18n/index.ts'

test('footswitch types preserve zero, off and minimum/maximum bounds', () => {
  assert.deepEqual(footMessage('pc', 16, ['0', '', '127']),
    { kind: 'pc', channel: 16, bank_msb: 0, bank_lsb: null, program: 127 })
  assert.deepEqual(footMessage('none', 16, []), { kind: 'none' })
  assert.equal(footMessage('cc_toggle', 1, ['22', '90', '89']), null)
  assert.equal(footMessage('cc_relative', 1, ['128']), null)
  assert.equal(footMessage('cc_absolute', 1, ['22', '']), null)
})

test('QC activity separates scene changes from stomp or unassigned block changes', () => {
  const block = { model: 12, bypass: false, switches: 'E' }
  const old = { name: 'Amp', position: {}, mode: 6, scene: 1, slots: [], blocks: { '1.2': block } }
  const now = { ...old, blocks: { '1.2': { ...block, bypass: true } } }
  assert.deepEqual(qcChanges(old, old, t), [])
  assert.deepEqual(qcChanges(old, { ...old, name: '  ' }, t), ['Scene B'])
  assert.deepEqual(qcChanges(old, now, t), ['Stomp E 1.2 · Bypassed'])
  assert.deepEqual(qcChanges(old, { ...now, scene: 3 }, t), ['Scene D'])
  assert.deepEqual(qcChanges(old, { ...now, blocks: { '1.2': { ...block, switches: '', bypass: true } } }, t),
    ['Block 1.2 · Bypassed'])
})

test('monitor decodes channel, system transport and bounded SysEx messages', () => {
  assert.equal(midiLabel([191, 22, 85], 3, t), 'CC 22 · 85')
  assert.equal(midiLabel([176, 43, 7], 3, t), 'CC 43 · 7 · Scene H')
  assert.equal(midiLabel([192, 0], 2, t), 'PC 0')
  assert.match(midiLabel([144, 60, 0], 3, t), /Note off/)
  assert.equal(midiLabel([224, 0, 64], 3, t), 'Pitch bend 0')
  assert.equal(midiLabel([248], 1, t), 'Clock')
  assert.equal(midiLabel([250], 1, t), 'Start')
  assert.equal(midiLabel([240, 1], 450, t), 'SysEx · 450 B')
})

test('the MIDI calculator covers every full-size and Mini slot on both sides of PC 127', () => {
  for (const width of [8, 4]) {
    for (let i = 0; i < 256; i++) {
      const slot = String(1 + Math.floor(i / width)) + 'ABCDEFGH'[i % width]
      assert.deepEqual(presetAddress(slot, width === 4, 12), [i < 128 ? 0 : 1, 12, i % 128])
    }
  }
  assert.deepEqual(presetAddress('1g', false, 1), [0, 1, 6])
  for (const slot of ['1E', '0A', '65A', '1AB', '']) assert.equal(presetAddress(slot, true, 1), null)
  assert.equal(presetAddress('2A', false, 13), null)
})

test('CC lookup matches ranges and descriptions', () => {
  assert.deepEqual(controllers.filter(n => matchesControl(n, '', 'CC #66')), ['65–68'])
  assert.ok(matchesControl('43', 'Scenes', 'scene'))
  assert.ok(!matchesControl('43', 'Scenes', '4'))
})

test('only changed global fields are submitted, including false and zero', () => {
  const before = { midi_channel: 1, midi_thru: 0, midi_over_usb: true, midi_clock_out: 0,
    ignore_duplicate_pc: false, internal_midi_clock_enabled: true, midi_clock_in_enabled: false }
  const edits = { midi_channel: 0, midi_over_usb: false }
  assert.deepEqual(changedSettings(before, before), {})
  assert.deepEqual(changedSettings(before, { ...before, ...edits }), edits)
})
