import type { FootState, MidiSettings } from '@shared/types'

export const footKinds = ['none', 'cc_absolute', 'cc_toggle', 'pc', 'cc_relative'] as const
export const footFields = {
  none: [], cc_absolute: ['cc', 'value'], cc_toggle: ['cc', 'minimum', 'maximum'],
  pc: ['bank_msb', 'bank_lsb', 'program'], cc_relative: ['cc']
} as const

export function footMessage(kind: typeof footKinds[number], channel: number, values: string[]) {
  if (kind === 'none') return { kind }
  if (!Number.isInteger(channel) || channel < 1 || channel > 16) return null
  const message: Record<string, number | string | null> = { kind, channel }
  for (const [i, key] of footFields[kind].entries()) {
    if (kind === 'pc' && values[i] === '') message[key] = null
    else if (/^\d{1,3}$/.test(values[i]) && Number(values[i]) <= 127) message[key] = Number(values[i])
    else return null
  }
  if (kind === 'cc_toggle' && Number(values[1]) > Number(values[2])) return null
  return message
}

export function qcChanges(before: FootState, now: FootState, tr: (key: import('@shared/i18n').Key) => string) {
  const scene = tr('midi.scene') + ' ' + 'ABCDEFGH'[now.scene]
  if (before.name !== now.name || JSON.stringify(before.position) !== JSON.stringify(now.position))
    return [now.name.trim() ? now.name + ' · ' + scene : scene]
  if (before.scene !== now.scene) return [scene]
  return Object.entries(now.blocks).flatMap(([cell, block]) => {
    const old = before.blocks[cell]
    if (!old || old.model !== block.model || old.bypass === block.bypass) return []
    const label = block.switches ? tr('foot.stomp') + ' ' + block.switches : tr('foot.block')
    return [label + ' ' + cell + ' · ' + tr(block.bypass ? 'foot.bypassed' : 'foot.enabled')]
  })
}

export function presetAddress(slot: string, mini: boolean, setlist: number) {
  const match = /^([1-9]\d?)([A-H])$/.exec(slot.trim().toUpperCase())
  if (!match || !Number.isInteger(setlist) || setlist < 0 || setlist > 12) return null
  const width = mini ? 4 : 8
  const column = match[2].charCodeAt(0) - 65
  const pos = (Number(match[1]) - 1) * width + column
  if (column >= width || pos >= 256) return null
  return [Math.floor(pos / 128), setlist, pos % 128]
}

export function changedSettings(before: MidiSettings, after: MidiSettings): Partial<MidiSettings> {
  return Object.fromEntries(Object.entries(after).filter(([k, v]) => before[k as keyof MidiSettings] !== v))
}

export const controllers = ["0","1–2","32","35–42","43","44","45–46","47","48","49–51","52–53","54–56","57","58","59","60","61","62","63","64","65–68"] as const

export function matchesControl(number: string, label: string, filter: string): boolean {
  const q = filter.trim().toLowerCase()
  if (!q) return true
  const cc = /^(?:cc\s*#?\s*)?(\d+)$/.exec(q)
  if (!cc) return label.toLowerCase().includes(q)
  const [lo, hi = lo] = number.split('–').map(Number)
  return Number(cc[1]) >= lo && Number(cc[1]) <= hi
}

export function midiLabel(data: number[], size: number, tr: (key: import('@shared/i18n').Key) => string): string {
  const [status, a, b] = data
  switch (status >> 4) {
    case 8: return tr('mon.noteOff') + ' ' + a + ' · ' + b
    case 9: return tr(b === 0 ? 'mon.noteOff' : 'mon.noteOn') + ' ' + a + ' · ' + b
    case 10: return tr('mon.pressure') + ' ' + a + ' · ' + b
    case 11: return 'CC ' + a + ' · ' + b + (a === 43 && b < 8 ? ' · ' + tr('midi.scene') + ' ' + 'ABCDEFGH'[b] : '')
    case 12: return 'PC ' + a
    case 13: return tr('mon.pressure') + ' ' + a
    case 14: return tr('mon.bend') + ' ' + ((b << 7) + a - 8192)
  }
  switch (status) {
    case 0xf0: return 'SysEx · ' + size + ' B'
    case 0xf2: return tr('mon.position') + ' ' + ((b << 7) + a)
    case 0xf8: return tr('mon.clockTick')
    case 0xfa: return tr('mon.transportStart')
    case 0xfb: return tr('mon.continue')
    case 0xfc: return tr('mon.transportStop')
    case 0xfe: return tr('mon.active')
    default: return tr('mon.system')
  }
}
