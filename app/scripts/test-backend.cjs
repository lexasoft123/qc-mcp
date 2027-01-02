// Run with `node app/scripts/test-backend.cjs`; uses Node's assertions, not a
// test framework. Transpile the actual modules so no Electron process, vault,
// cloud account, or hardware is needed.
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { join } = require('node:path')
const vm = require('node:vm')
const { build } = require('vite')

async function load(name, mocks, globals = {}) {
  const file = join(__dirname, '../src/main', name + '.ts')
  const { output } = await build({
    configFile: false, logLevel: 'silent',
    build: {
      write: false, minify: false,
      rolldownOptions: {
        input: file, preserveEntrySignatures: 'strict', makeAbsoluteExternalsRelative: false,
        external: (_, importer) => !!importer, output: { format: 'cjs' }
      }
    }
  })
  const code = output[0].code
  const module = { exports: {} }
  vm.runInNewContext(code, {
    module, exports: module.exports, process, setTimeout, clearTimeout, ...globals,
    require: (id) => Object.hasOwn(mocks, id) ? mocks[id] : require(id)
  }, { filename: file })
  return module.exports
}

async function main() {
  const paths = { bin: '/test/.venv/qc-mcp', python: '/test/.venv/python', repo: '/test', show: {} }
  const editors = new Set()
  const { pathsFor } = await load('paths', {
    electron: {}, 'node:fs': { existsSync: (file) => editors.has(file) }
  })
  const editor = (name) => process.platform === 'win32'
    ? join(process.env.ProgramFiles || 'C:\\Program Files', 'Neural DSP', name, name + '.exe')
    : `/Applications/Neural DSP/${name}.app`
  editors.add(editor('Cortex Control'))
  assert.equal(pathsFor('/test').cortex, editor('Cortex Control'))
  editors.add(editor('Quad Cortex Control'))
  assert.equal(pathsFor('/test').cortex, editor('Quad Cortex Control'))
  assert.equal(pathsFor('/test', '/custom').cortex, '/custom')
  console.log('PASS editor discovery before and after the 4.2 rename')

  const pipe = new EventEmitter()
  pipe.stdout = new EventEmitter()
  pipe.stdout.setEncoding = () => {}
  const { Leveling } = await load('leveling', {
    './util.js': { exists: () => true },
    '../shared/i18n/index.js': { t: key => key },
    'node:child_process': { spawn(_bin, _args, opts) {
      assert.equal(opts.env.PYTHONIOENCODING, 'utf-8')
      return pipe
    } }
  }, { Buffer })
  const bench = new Leveling(paths)
  bench.start()
  assert.ok(bench.running, 'Windows must read UTF-8 riff names from the JSON pipe')

  const events = []
  bench.onEvent(event => events.push(event.phase))
  const audio = Buffer.alloc(260000, 42)
  pipe.stdin = { write(line) {
    const { id, op, channels, product_id, monitor } = JSON.parse(line)
    assert.equal(monitor, true)
    assert.equal(op, 'cloud_reamp')
    assert.equal(product_id, 'abc')
    assert.equal(Buffer.from(channels[0], 'base64').readFloatLE(), 0.25)
    const reply = JSON.stringify({ id, audio: audio.toString('base64'), grid: [[], [], [], []] })
    pipe.stdout.emit('data', '{"event":"reamp","phase":"record"}\n' + reply.slice(0, 100))
    pipe.stdout.emit('data', reply.slice(100, 160000))
    pipe.stdout.emit('data', reply.slice(160000) + '\n')
  } }
  const take = await bench.cloudReamp('abc', [new Float32Array([1, 0.25]).subarray(1)])
  assert.deepEqual(events, ['record'])
  assert.deepEqual(Buffer.from(take.audio), audio)
  assert.equal(take.grid.length, 4)
  console.log('PASS Cloud DI and multi-chunk return on the Leveling pipe')

  let installed = true
  let exitCode = 1
  let pythonOutput = ''
  const calls = []
  const platform = { IS_MAC: true }
  const system = await load('system', {
    '../shared/i18n/index.js': { t: (key) => key },
    './paths.js': platform,
    './util.js': {
      exists: () => installed,
      run: async (...args) => { calls.push(args); return { code: exitCode, out: pythonOutput, err: 'missing dependency' } }
    }
  })
  // The old executable still exists, but absent new dependencies must fail.
  assert.equal(await system.backendReady(paths), false)
  assert.equal(calls[0][0], paths.python)
  assert.equal(calls[0][1][0], '-c')
  assert.match(calls[0][1][1], /import certifi/)
  assert.match(calls[0][1][1], /pyloudnorm/)
  assert.match(calls[0][1][1], /qc_mcp.cloud_sampler/)
  assert.match(calls[0][1][1], /from qc_mcp.audio_io import decode_di/)
  assert.match(calls[0][1][1], /SavedLogin/)
  platform.IS_MAC = false
  assert.match(calls[0][1][1], /'verify' in inspect.signature\(CloudClient.status\).parameters/)
  exitCode = 0
  assert.equal(await system.backendReady(paths), true)
  assert.doesNotMatch(calls[1][1][1], /import certifi/)
  installed = false
  assert.equal(await system.backendReady(paths), false)
  assert.equal(calls.length, 2, 'a missing environment should not spawn Python')
  pythonOutput = JSON.stringify([{ device_id: 'mini', model: 'Quad Cortex Mini', serial: null }])
  assert.equal((await system.readUsbDevices(paths))[0].id, 'mini')
  pythonOutput = '{}'
  assert.equal(await system.readUsbDevices(paths), null, 'invalid discovery is not an empty inventory')

  assert.match(calls[1][1][1], /from rtmidi import MidiIn, MidiOut/)
  assert.match(calls[1][1][1], /'sounddevice', 'soundfile', 'pyloudnorm'/)
  const installs = []
  const installPlatform = { IS_MAC: false, UV_PYTHON: '3.12' }
  const { createVenv } = await load('install', {
    './paths.js': installPlatform,
    './system.js': { backendReady: async () => false },
    './util.js': { exists: () => true },
    '../shared/i18n/index.js': { t: key => key },
    'node:child_process': { spawn(_cmd, args) {
      installs.push(args)
      const child = new EventEmitter()
      queueMicrotask(() => child.emit('close', args.some(arg => arg.endsWith('midi]')) ? 1 : 0))
      return child
    } }
  })
  for (const python of [{ path: 'uv.exe', uv: true }, { path: 'py -3.12', uv: false }]) {
    assert.equal(await createVenv(paths, python, () => {}), 'midi.installFailed')
  }
  assert.equal(installs.length, 4, 'no Windows HID-only fallback')
  assert.ok(installs[0].includes('3.12'))
  assert.equal(installs[1].at(-1), '.[audio,midi]')
  assert.equal(installs[3].at(-1), '.[audio,midi]')
  console.log('PASS Windows setup requires audio and MIDI support')

  installPlatform.IS_MAC = true
  installPlatform.UV_PYTHON = '3.15'
  for (const python of [{ path: 'uv', uv: true }, { path: 'python3', uv: false }]) {
    installs.length = 0
    assert.equal(await createVenv(paths, python, () => {}), null)
    assert.equal(installs[1].at(-1), '.[audio,midi]')
    assert.equal(installs[2].at(-1), '.[audio]')
  }
  console.log('PASS packaged Mac setup retains audio when MIDI installation fails')

  let ready = false
  let probes = 0
  const full = { id: 'full', model: 'Quad Cortex', serial: null }
  const mini = { id: 'mini', model: 'Quad Cortex Mini', serial: null }
  let devices = [full, mini]
  class Daemon {
    setMode() {}
    setDevice(id) { this.target = id }
    setPaths() {}
    setClients() {}
    info() { return { state: 'stopped' } }
  }
  let saved
  const app = { isPackaged: true, getPath: () => '/test', getPreferredSystemLanguages: () => ['en'], getLocale: () => 'en' }
  const prefs = await load('prefs', {
    electron: { app },
    'node:fs': {
      readFileSync() {
        if (saved === undefined) throw Object.assign(new Error(), { code: 'ENOENT' })
        return saved
      },
      writeFileSync(_path, data) { saved = data }
    }
  })
  assert.equal(prefs.load('0.2.0').releaseNotesSeen, '0.2.0')
  assert.equal(JSON.parse(saved).releaseNotesSeen, '0.2.0')
  assert.equal(prefs.load('0.2.0').logSessions, 3)
  saved = JSON.stringify({ logSessions: 10 })
  assert.equal(prefs.load('0.2.0').logSessions, 10)
  saved = JSON.stringify({ logSessions: -1 })
  assert.equal(prefs.load('0.2.0').logSessions, 3)
  saved = '{broken'
  prefs.load('0.2.0')
  assert.equal(saved, '{broken')
  saved = JSON.stringify({ mode: 'bridge', updates: false })
  const state = await load('state', {
    electron: { app, BrowserWindow: { getAllWindows: () => [] } },
    './release-notes.js': await load('release-notes', {
      './update-rules.js': await load('update-rules', {}),
      '../shared/releases.js': await load('../shared/releases', {})
    }),
    '../shared/i18n/index.js': { t: (key) => key, getLocale: () => 'en', setLocale: () => {}, resolveLocale: () => 'en' },
    './lock.js': { read: () => null },
    './updater.js': { version: () => '0.2.0' },
    './clients.js': { list: () => [] },
    './logs.js': { rate: () => 0 },
    './prefs.js': prefs,
    './daemon.js': { Daemon },
    './paths.js': { IS_MAC: false, QC_PIDS: {}, QC_VID: 0, PLATFORM: 'win', findRepo: () => '/test', pathsFor: () => paths },
    './util.js': { exists: () => true },
    './system.js': {
      backendReady: async () => { probes++; return ready },
      findPython: async () => ({ ok: true }), hasClang: async () => true,
      pythonDetail: () => 'Python', cortexPid: async () => ({ pid: null }),
      readCortex: async () => ({ installed: false }), readDevice: async () => ({ present: false }),
      readUsbDevices: async () => devices
    }
  })
  state.init()
  const first = await state.refresh()
  assert.equal(first.unseenReleases[0].version, '0.2.0')
  assert.equal(JSON.parse(saved).releaseNotesSeen, undefined)
  state.dismissNotes()
  assert.equal(state.current().unseenReleases.length, 0)
  assert.equal(JSON.parse(saved).releaseNotesSeen, '0.2.0')
  assert.equal(JSON.parse(saved).updates, false)
  console.log('PASS changelog first install, upgrade and dismissal')
  const stale = first.checks.find((check) => check.id === 'venv')
  assert.equal(stale.status, 'missing')
  assert.equal(stale.fixable, true)
  assert.match(stale.detail, /check.venv.upgrade/)
  await state.refresh()
  assert.equal(probes, 1, 'shallow polling must reuse the dependency probe')
  ready = true
  const updated = (await state.refresh(true)).checks.find((check) => check.id === 'venv')
  assert.equal(updated.status, 'ok')
  assert.equal(probes, 2, 'Re-check/setup completion must rerun the dependency probe')
  console.log('PASS backend compatibility probe and cached upgrade checks')

  assert.equal((await state.refresh()).device.model, null, 'do not choose the first of two units')
  const { deviceIssue } = await load('../shared/session', { './i18n/index.js': { t: key => key } })
  const bridge = state.getDaemon()
  bridge.info = () => ({ state: 'running', session: 'bridge', deviceId: full.id })
  assert.equal(deviceIssue(await state.refresh()), 'choose', 'a bridge cannot select between two QCs')
  devices = [full]
  assert.equal((await state.refresh()).device.present, true)
  devices = [{ ...full, id: 'new-usb-entry' }]
  assert.equal((await state.refresh()).device.present, false, 'retire a stale bridge even if USB never polled empty')
  delete bridge.info
  assert.equal((await state.refresh()).device.present, true, 'the new connection is visible after retirement')
  devices = [full, mini]
  state.updatePrefs({ deviceId: 'mini' })
  assert.equal((await state.refresh()).device.model, mini.model)
  assert.equal(state.getDaemon().target, 'mini')
  state.updatePrefs({ bench: [{ name: 'Mini preset' }] })
  state.updatePrefs({ deviceId: 'full' })
  assert.equal((await state.refresh()).device.model, full.model)
  assert.equal(state.getPrefs().bench.length, 0)
  state.updatePrefs({ deviceId: 'mini' })
  assert.equal(state.getPrefs().bench[0].name, 'Mini preset')
  devices = [full]
  assert.equal((await state.refresh()).device.present, false, 'do not fall back when the selected unit disappears')
  console.log('PASS USB selection and per-device Bench state')

  let endpointDevice = 'full'
  const { Daemon: DeviceDaemon } = await load('daemon', {
    './paths.js': { IS_MAC: true },
    './lock.js': { read: () => null },
    '../shared/i18n/index.js': { t: (key) => key },
    './util.js': { exists: () => true },
    'node:net': { connect() {
      const socket = new EventEmitter()
      socket.setEncoding = socket.setTimeout = socket.destroy = () => {}
      socket.write = () => socket.emit('data', JSON.stringify({
        ok: true, id: 1, pid: 42, mode: 'direct', device_id: endpointDevice
      }) + '\n')
      queueMicrotask(() => socket.emit('connect'))
      return socket
    } },
    'node:child_process': { spawn: () => { throw new Error('an existing endpoint must never be replaced') } }
  })
  const supervisor = new DeviceDaemon({ ...paths, socket: '/test/daemon.sock' })
  supervisor.setDevice('mini')
  await supervisor.start(() => {})
  assert.equal(supervisor.info().error, 'device.endpointBusy')
  assert.equal(supervisor.info().state, 'stopped')
  endpointDevice = 'mini'
  await supervisor.start(() => {})
  assert.equal(supervisor.info().state, 'running')
  assert.equal(supervisor.info().deviceId, 'mini')
  assert.equal(supervisor.info().external, true)
  assert.equal(supervisor.info().pid, 42)
  console.log('PASS daemon adoption verifies the selected USB unit')

  // The first probe sees no endpoint. Only after spawn does a daemon answer.
  // Advance a fake clock so a rejected endpoint exercises the real timeout.
  async function startDaemon({ platform = 'win32', pid = 42, deviceId = 'mini', mode = 'direct', ancestry = '' } = {}) {
    let now = 0
    let probes = 0
    let spawned = false
    const child = Object.assign(new EventEmitter(), { pid: 42, exitCode: null, signalCode: null })
    child.kill = () => { child.emit('exit') }
    const { Daemon } = await load('daemon', {
      './paths.js': { IS_MAC: platform === 'darwin' },
      './lock.js': { read: () => null },
      '../shared/i18n/index.js': { t: (key, vars) => key + ' ' + vars.seconds },
      './util.js': {
        exists: () => true,
        ps: async () => { probes++; return ancestry },
        sleep: async ms => { now += ms }
      },
      'node:child_process': { spawn() { spawned = true; return child } }
    }, { process: { platform }, Date: { now: () => now } })
    const daemon = new Daemon({ ...paths, socket: '/test/daemon.sock' })
    daemon.setDevice('mini')
    daemon.status = async () => spawned && pid ? { pid, deviceId, mode } : null
    await daemon.start(() => {})
    return { info: daemon.info(), probes, now }
  }
  const direct = await startDaemon()
  assert.equal(direct.info.state, 'running')
  assert.equal(direct.probes, 0)
  const nested = await startDaemon({ pid: 84, ancestry: '84\r\n63\r\n42' })
  assert.equal(nested.info.state, 'running')
  assert.equal(nested.info.pid, 84)
  assert.equal(nested.info.external, false)
  assert.equal(nested.probes, 1)
  for (const opts of [
    { pid: 84, ancestry: '84\r\n63\r\n142' },
    { pid: 84 }, // failed process lookup
    { pid: 84, ancestry: '84\r\n63\r\n42', deviceId: 'full' },
    { mode: 'shared' },
    { pid: null }
  ]) {
    const result = await startDaemon(opts)
    assert.equal(result.info.state, 'stopped')
    assert.equal(result.info.error, 'daemon.timeout 50')
    assert.equal(result.now, 50000)
  }
  const mac = await startDaemon({ platform: 'darwin', pid: 84, ancestry: '84\n42' })
  assert.equal(mac.probes, 0)
  assert.equal(mac.info.error, 'daemon.timeout 30')
  assert.equal(mac.now, 30000)
  console.log('PASS daemon startup verifies launcher ancestry and keeps platform deadlines')

  const replies = [
    { authenticated: true, session_persisted: true, error: 'Cloud temporarily unavailable' },
    { error: 'Cloud session expired', signInRequired: true },
    { error: 'Cloud session expired', signInRequired: true },
    { error: 'Cloud temporarily unavailable' }
  ]
  const cloud = await load('cloud', {
    './util.js': { exists: () => true },
    'node:child_process': { spawn(_python, args) {
      if (replies.length === 4) assert.ok(args.includes('--verify'))
      const child = new EventEmitter()
      child.stdout = new EventEmitter()
      child.stdout.setEncoding = () => {}
      child.stdin = new EventEmitter()
      child.stdin.end = () => {
        child.stdout.emit('data', JSON.stringify(replies.shift()))
        child.emit('close', 1)
      }
      return child
    } }
  })
  const status = await cloud.cloudAuth(paths, 'status')
  assert.equal(status.authenticated, true, 'verification failure preserves the saved session')
  assert.equal(status.error, 'Cloud temporarily unavailable')
  assert.equal((await cloud.searchCloud(paths, 'captures', 'test', 0)).signInRequired, true)
  assert.equal((await cloud.cloudPresetDetails(paths, 'preset-id')).signInRequired, true)
  assert.equal((await cloud.searchCloud(paths, 'captures', 'test', 0)).signInRequired, undefined)
  console.log('PASS Cloud verification and expiry responses')
}

main().catch((error) => { console.error(error); process.exitCode = 1 })
