/// <reference types="vite/client" />
import { closeSync, constants, fstatSync, ftruncateSync, lstatSync, openSync, readSync, rmSync, statSync } from 'node:fs'
import schema from '../../../proto/ProductionAutomation.proto?raw'
import { t } from '../shared/i18n/index.js'
import type { LogDirection, LogLine } from '../shared/types.js'

// Use the same command numbers as the bridge. Some messages (e.g. GridMove)
// start with a request ID, so field 1 is only an action where declared.
const commands = new Map<number, string>()
const actions = new Set(Array.from(
  schema.matchAll(/message (\w+)Message\s*\{\s*cortex_protobuf_v2\.MessageAction\.Enum action = 1;/g),
  match => match[1]
))
for (const [, name, id] of schema.split('NumberOfMessageTypes')[0].matchAll(/(\w+) = (\d+);/g)) {
  commands.set(Number(id), name)
}
const verbs = ['logs.create', 'logs.update', 'logs.delete', 'logs.read', 'logs.move',
  'logs.copy', 'logs.upload', 'logs.download', 'logs.swap'] as const

function command(id: number): string {
  const name = commands.get(id)
  switch (name) {
    case 'KeepAlive': return t('logs.heartbeat')
    case 'IOMeter': return t('logs.ioMeter')
    case 'GridModelMeter': return t('logs.blockMeter')
    case 'CPULoad': return t('logs.cpu')
    case 'Grid': return t('logs.grid')
    case 'Scene': return t('logs.scene')
    case 'Mode': return t('logs.mode')
    case 'RecallPreset': return t('logs.preset')
    default: return name?.replace(/([a-z])([A-Z])/g, '$1 $2').replace(/([A-Z])([A-Z][a-z])/g, '$1 $2')
      ?? t('logs.unknown', { id })
  }
}

// Only inspect the scalar prefix. Do not copy arbitrary protobuf strings
// (including cloud credentials) or expand compressed preset data into the UI.
function describe(message: Buffer, dir: LogDirection): Pick<LogLine, 'dir' | 'text'> {
  if (message.length < 8) return { dir, text: t('logs.incomplete') }
  const id = message.readUInt16LE(message.length - 8)
  const data = message.subarray(0, -8)
  let text = command(id)
  // Protobuf omits CREATE (zero), so some requests start with request_id.
  const action = data[0] === 8 ? data[1] : dir === 'tx' && (data[0] === 16 || data[0] === 17) ? 0 : -1
  if (actions.has(commands.get(id) ?? '') && verbs[action]) {
    let pos = data[0] === 8 ? 2 : 0
    if (data[pos] === 17) pos += 9 // fixed64 request_id
    else if (data[pos] === 16) {
      pos++
      while (pos < data.length && (data[pos++] & 128)) { /* skip varint request_id */ }
    }
    const value = data[pos + 1]
    if (data[pos] === 24 && value < 128) {
      if (id === 13 && value < 8) text += ' ' + 'ABCDEFGH'[value]
      if (id === 14) text += ' · ' + (['Preset', 'Scene', 'Stomp'][value] ?? '#' + value)
      if (id === 37 && value < 4 && data[pos + 2] === 32 && data[pos + 3] < 8) {
        text += ' · ' + t('logs.cell', { row: value + 1, col: data[pos + 3] + 1 })
      }
    }
    if (id === 26 && data[pos] === 29 && pos + 5 <= data.length) {
      const cpu = data.readFloatLE(pos + 1)
      if (Number.isFinite(cpu)) text += ` · ${cpu.toFixed(1)}%`
    }
    const subscription = [5, 7, 26, 37].includes(id) && (action === 0 || action === 2)
    if (subscription) text = t(action === 0 ? 'logs.start' : 'logs.stop', { name: text })
    else text = t(verbs[action]) + ' ' + text
  }
  return { dir: id === 56 ? 'err' : dir, text: `${text} · ${message.length} B` }
}

// Read the descriptor we stat, even if the bridge rolls it over mid-read.
function tail(file: string, budget: number): { lines: string[]; mtime: number } {
  let fd: number | undefined
  try {
    fd = openSync(file, 'r')
    const st = fstatSync(fd)
    const want = Math.min(st.size, budget)
    const buf = Buffer.alloc(want)
    const count = readSync(fd, buf, 0, want, st.size - want)
    const lines = buf.toString('utf8', 0, count).split('\n')
    if (st.size > want) lines.shift()
    else if (want && budget > want && !file.endsWith('.1')) {
      // A single device message can span the rotation boundary.
      lines.unshift(...tail(file + '.1', budget - want).lines)
    }
    return { lines, mtime: st.mtimeMs }
  } catch {
    return { lines: [], mtime: 0 }
  } finally {
    if (fd !== undefined) closeSync(fd)
  }
}

const FRAME = /^(\d+(?:\.\d+)?)\s+(IN|OUT|INJECT)\s+(?:source=(Patchbay|MCP|Bridge)\s+)?(?:type=\d+\s+)?(?:id=\d+\s+len=(\d+)\s+)?(?:ret=(0x[\da-f]+)\s+)?(?:cmd=(\d+)\s+)?([\da-f]+)$/i
const STAMP = /^(\d+(?:\.\d+)?)\s+/

// The interposer clock is monotonic. Anchor the latest stamp to the file mtime.
function clock(ms: number): string {
  const d = new Date(ms)
  const p = (n: number, w = 2): string => String(n).padStart(w, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`
}

export function read(file: string, limit: number): LogLine[] {
  if (!Number.isInteger(limit) || limit <= 0) return []
  const { lines, mtime } = tail(file, 512 * 1024)
  const out: LogLine[] = []
  // OUT and INJECT both appear under Sent, but have independent message boundaries.
  const pending = new Map<LogLine['source'], Buffer[]>()
  let newest = 0
  for (let i = lines.length - 1; i >= 0 && !newest; i--) newest = Number(STAMP.exec(lines[i])?.[1] ?? 0)
  for (const raw of lines) {
    const line = raw.trim()
    if (!line) continue
    const stamp = STAMP.exec(line)
    const time = stamp ? clock(mtime - (newest - Number(stamp[1]))) : ''
    const frame = FRAME.exec(line)
    if (!frame) {
      if (line.includes('interpose loaded')) pending.clear()
      const note = line.replace(STAMP, '')
      const open = /^OPEN .* -> (0x[\da-f]+)/i.exec(note)
      const error = open ? Number(open[1]) !== 0 : /failed|dropped|gave up/i.test(note)
      const text = open ? (error ? t('logs.openFailed', { code: open[1] }) : t('logs.opened'))
        : line.includes('interpose loaded') ? t('logs.started') : note.slice(0, 160)
      const source = note.startsWith('Patchbay ') ? 'Patchbay' : note.startsWith('MCP ') ? 'MCP' : 'Bridge'
      out.push({ t: time, source, dir: error ? 'err' : 'sys', text })
      continue
    }
    const [, , direction, tag, length, ret, cmd, hex] = frame
    const kind = direction.toUpperCase()
    const dir = kind === 'IN' ? 'rx' : 'tx'
    const source = kind === 'OUT' ? 'Cortex Control' : kind === 'IN' ? 'Quad Cortex'
      : tag === 'Patchbay' || tag === 'MCP' ? tag : 'Bridge'
    if (ret && Number(ret) !== 0 && Number(ret) !== 0xe0005000) {
      pending.delete(source)
      out.push({ t: time, source, dir: 'err', text: t('logs.writeFailed', { code: ret }) })
      continue
    }
    const report = Buffer.from(hex, 'hex')
    const [, count, flags] = report
    if (kind === 'INJECT' && !length && report.length === 3) {
      // Older bridges recorded only the three-byte report header.
      pending.delete(source)
      if (flags & 0x80) out.push({ t: time, source, dir, text: cmd ? command(Number(cmd)) : t('logs.sentMessage', { count }) })
      continue
    }
    if (report.length < 3 || count > 126 || count + 3 > report.length ||
        report.length !== Number(length) || report.length * 2 !== hex.length) {
      pending.delete(source)
      out.push({ t: time, source, dir, text: t('logs.incomplete') })
      continue
    }
    if (flags & 0x40) pending.set(source, [])
    const chunks = pending.get(source)
    if (!chunks) continue // tail starts inside a message
    chunks.push(report.subarray(3, 3 + count))
    if (flags & 0x80) {
      out.push({ t: time, source, ...describe(Buffer.concat(chunks), dir) })
      pending.delete(source)
    }
  }
  return out.slice(-limit)
}

export function size(file: string): number {
  try { return statSync(file).size } catch { return 0 }
}

export function clear(file: string): void {
  // Windows rejects O_TRUNC without O_CREAT. Keep the bridge's inode and never create a missing log.
  try {
    const log = lstatSync(file)
    if (!log.isFile()) throw new Error('Expected a regular log file')
    const fd = openSync(file, constants.O_WRONLY | (constants.O_NOFOLLOW ?? 0))
    try {
      const current = fstatSync(fd)
      if (current.dev !== log.dev || current.ino !== log.ino) throw new Error('Log changed during cleanup')
      ftruncateSync(fd, 0)
    } finally {
      closeSync(fd)
    }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  rmSync(file + '.1', { force: true })
  for (let i = 1; i < 10; i++) rmSync(file + '.session-' + i, { force: true })
}

// Count physical reports, even though the view groups them into messages.
export function rate(file: string): number {
  const { lines, mtime } = tail(file, 128 * 1024)
  if (Date.now() - mtime > 5000) return 0
  const stamps: number[] = []
  for (const line of lines) {
    const m = FRAME.exec(line.trim())
    if (m) stamps.push(Number(m[1]))
  }
  if (stamps.length < 2) return 0
  const newest = stamps[stamps.length - 1]
  return Math.round(stamps.filter(s => s > newest - 2000).length / 2)
}
