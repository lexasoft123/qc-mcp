// Run with `node app/scripts/test-backend.cjs`; uses Node's assertions, not a
// test framework. Transpile the actual modules so no Electron process, vault,
// cloud account, or hardware is needed.
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')

function load(name, mocks) {
  const file = join(__dirname, '../src/main', name + '.ts')
  const code = ts.transpileModule(readFileSync(file, 'utf8'), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS }
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(code, {
    module, exports: module.exports, process, setTimeout, clearTimeout,
    require: (id) => Object.hasOwn(mocks, id) ? mocks[id] : require(id)
  }, { filename: file })
  return module.exports
}

async function main() {
  const paths = { bin: '/test/.venv/qc-mcp', python: '/test/.venv/python', repo: '/test', show: {} }
  let installed = true
  let exitCode = 1
  let pythonOutput = ''
  const calls = []
  const platform = { IS_MAC: true }
  const system = load('system', {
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
  const prefs = load('prefs', {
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
  saved = '{broken'
  prefs.load('0.2.0')
  assert.equal(saved, '{broken')
  saved = JSON.stringify({ mode: 'bridge', updates: false })
  const state = load('state', {
    electron: { app, BrowserWindow: { getAllWindows: () => [] } },
    './release-notes.js': load('release-notes', {
      './update-rules.js': load('update-rules', {}),
      '../shared/releases.js': load('../shared/releases', {})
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
  const { Daemon: DeviceDaemon } = load('daemon', {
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
  console.log('PASS daemon adoption verifies the selected USB unit')

  const replies = [
    { authenticated: true, session_persisted: true, error: 'Cloud temporarily unavailable' },
    { error: 'Cloud session expired', signInRequired: true },
    { error: 'Cloud session expired', signInRequired: true },
    { error: 'Cloud temporarily unavailable' }
  ]
  const cloud = load('cloud', {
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
