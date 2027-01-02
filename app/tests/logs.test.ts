import { deepEqual, equal, match, ok, throws } from 'node:assert/strict'
import { existsSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, test } from 'node:test'
import { clear, rate, read, size } from '../src/main/logs.ts'
import { setLocale } from '../src/shared/i18n/index.ts'

let dir: string
let log: string
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'patchbay-logs-'))
  log = join(dir, 'hid_log.txt')
})
afterEach(() => {
  setLocale('en')
  rmSync(dir, { recursive: true, force: true })
})

const report = (hex: string): string => hex.padEnd(258, '0')

test('interleaved messages span rotation, including a split trailer and benign macOS writes', () => {
  writeFileSync(log + '.1', [
    '100.000 IN  id=1 len=129 ' + report('010740080118020d0000'),
    '101.000 OUT type=1 id=2 len=129 ret=0xe0005000 ' + report('020ec00801100018012000000000000000'),
    ''
  ].join('\n'))
  writeFileSync(log, [
    '102.000 INJECT ret=0xe0005000 0210c0',
    '103.000 IN  id=1 len=129 ' + report('0105800000000000'),
    '104.000 INJECT ret=0x00000000 cmd=37 0210c0'
  ].join('\n'))
  const rows = read(log, 400)
  deepEqual(rows.map(row => row.dir), ['tx', 'tx', 'rx', 'tx'])
  deepEqual(rows.map(row => row.source), ['Cortex Control', 'Bridge', 'Quad Cortex', 'Bridge'])
  deepEqual(rows.map(row => row.text), [
    'Update Heartbeat · 14 B', 'Sent device message · 16 B', 'Update Scene C · 12 B', 'Block levels'
  ])
  for (const row of rows) match(row.t, /^\d\d:\d\d:\d\d\.\d{3}$/)
  equal(rate(log), 3)
  setLocale('zh-CN')
  equal(read(log, 2)[0].text, '更新 场景 C · 12 B')
})

test('MCP payloads decode independently of Cortex Control across rotation and failed writes', () => {
  const inject = ' INJECT source=MCP id=2 len=129 ret=0xe0005000 '
  const app = ' OUT type=1 id=2 len=129 ret=0x00000000 '
  writeFileSync(log + '.1', [
    '100' + inject + report('020740080118020d0000'),
    '101' + app + report('02044008011801'),
    ''
  ].join('\n'))
  writeFileSync(log, [
    '102' + inject + report('0205800000000000'),
    '103 INJECT source=Patchbay id=2 len=129 ret=0x00000000 ' + report('0211c010dbc08317180120042500'),
    '104' + inject + report('02044008011805'),
    '105 INJECT source=MCP id=2 len=129 ret=0xe000000a ' + report('020080'),
    '106' + inject + report('0208800d00'),
    '107' + app + report('0208800e00')
  ].join('\n'))
  const rows = read(log, 400)
  deepEqual(rows.map(row => row.dir), ['tx', 'tx', 'err', 'tx'])
  deepEqual(rows.map(row => row.source), ['MCP', 'Patchbay', 'MCP', 'Cortex Control'])
  deepEqual(rows.map(row => row.text), [
    'Update Scene C · 12 B',
    'Start monitoring · Block levels · Row 2, column 5 · 17 B',
    'Write failed (0xe000000a)',
    'Update Footswitch mode · Scene · 12 B'
  ])
  equal(rate(log), 4)
})

test('reports genuine device, injection and transport errors without a hex dump', () => {
  writeFileSync(log, [
    '===== interpose loaded pid=123 =====',
    '100 OPEN device=0x55 options=0x1 -> 0x00000000',
    '101 OPEN device=0x55 options=0x1 -> 0xe00002c5',
    '102 OUT type=1 id=2 len=129 ret=0xe000000a ' + report('0208c0'),
    '103 INJECT ret=0xe0005001 0210c0',
    '104 INJECT dropped whole message: queue full',
    '105 MIRROR dropped 3 reports, waiting for a message start',
    '106 IN id=1 len=129 ' + report('0108c03800')
  ].join('\n'))
  const rows = read(log, 20)
  deepEqual(rows.map(row => row.dir), ['sys', 'sys', 'err', 'err', 'err', 'err', 'err', 'err'])
  match(rows[3].text, /0xe000000a/)
  match(rows[7].text, /Generic Error/)
  ok(rows.every(row => row.text.length < 65))
})

test('ignores orphan chunks, tolerates truncation, and names compressed or unknown commands', () => {
  writeFileSync(log, [
    '100 IN id=1 len=129 ' + report('0108800d00'),
    '101 IN id=1 len=129 017ec0ff',
    '102 IN id=1 len=129 ' + report('010bc01f8b080f00'),
    '103 IN id=1 len=129 ' + report('0108c03412'),
    '104 IN id=1 len=129 ' + report('0115c0080111000000000000000018020d00'),
    '105 IN id=1 len=129 ' + report('010ac008030a00')
  ].join('\n'))
  deepEqual(read(log, 10).map(row => row.text), [
    'Incomplete device message', 'Current preset · 11 B', 'Command #4660 · 8 B', 'Update Scene C · 21 B', 'Read Version · 10 B'
  ])
})

test('clear removes the session history and leaves unrelated files alone', () => {
  for (const suffix of ['', '.1', '.session-1', '.session-9', '.other']) writeFileSync(log + suffix, 'test')
  clear(log)
  ok(existsSync(log))
  equal(size(log), 0)
  deepEqual(read(log, 5), [])
  for (const suffix of ['.1', '.session-1', '.session-9']) ok(!existsSync(log + suffix))
  ok(existsSync(log + '.other'))
})

test('clear leaves a missing log absent and rejects a symlink', () => {
  clear(log)
  ok(!existsSync(log))
  if (process.platform === 'win32') return // creating symlinks may require elevation
  writeFileSync(log + '.other', 'test')
  symlinkSync(log + '.other', log)
  throws(() => clear(log), /regular log file/)
  equal(size(log + '.other'), 4)
})
