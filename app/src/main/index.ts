import { BrowserWindow, Menu, app, dialog, ipcMain, screen, shell } from 'electron'
import { join } from 'node:path'
import { cp, mkdir } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import type { CheckId, Mode, Prefs, Progress, Snapshot } from '../shared/types.js'
import type { Goal } from '../shared/session.js'
import {
  BRIDGE_RETRY_LIMIT, bridgeDiedYoung, deviceIssue, modeSwitch, setupRequired, shouldAutoconnect
} from '../shared/session.js'
import * as clients from './clients.js'
import * as cortex from './cortex.js'
import * as install from './install.js'
import * as logs from './logs.js'
import * as session from './session.js'
import * as state from './state.js'
import * as updater from './updater.js'
import { recordings } from './recordings.js'
import { saveWindowSize, windowSize } from './window-size.js'
import { diPayload, JsonService, Leveling } from './leveling.js'
import { IS_MAC } from './paths.js'
import { findPython } from './system.js'
import { t } from '../shared/i18n/index.js'
import { cloudAuth, forgetCloudPassword, cloudPresetDetails, queueCloudPreset, searchCloud } from './cloud.js'

let win: BrowserWindow | null = null
let ticker: NodeJS.Timeout | null = null
let leveling: Leveling | null = null
let monitor: JsonService | null = null
function stopMonitor(): void {
  monitor?.stop()
  monitor = null
}
let changingDevice = false
let phasing = false
let rendering: Promise<unknown> | null = null

async function cancelPreview(): Promise<void> {
  const request = rendering
  if (!request) return
  if (leveling?.running) void leveling.cancel().catch(() => {})
  await request.catch(() => {})
}

// Wait for Input 1 restoration before closing the daemon that carries the write.
let gainOwner: Leveling | null = null
let restoring: Promise<void> | null = null
async function releaseGain(): Promise<void> {
  if (restoring) return restoring
  const service = gainOwner
  if (!service) return
  if (!service.running) { gainOwner = null; return }
  restoring = service.sampleDiscard().then(result => {
    if (result.gain_warning || result.error) console.warn(result.gain_warning || result.error)
  }).catch(() => console.warn('Check the QC input gain after disconnecting.')).finally(() => {
    if (gainOwner === service) gainOwner = null
    restoring = null
  })
  return restoring
}

// Keep the bridge alive until the working grid's output is restored.
let outputOwner: Leveling | null = null
let releasingOutput: Promise<void> | null = null
async function releaseOutput(): Promise<void> {
  if (releasingOutput) return releasingOutput
  const service = outputOwner
  if (!service?.running) { outputOwner = null; return }
  releasingOutput = service.call('cloud_output', { output: null }, 60000).then(() => {
    if (outputOwner === service) outputOwner = null
  }).finally(() => { releasingOutput = null })
  return releasingOutput
}

async function stopBench(): Promise<void> {
  await releaseGain()
  await releaseOutput().catch(() => console.warn('Check the temporary output on the QC.'))
  leveling?.stop()
  leveling = null
}

/** The bench, built on first use and always pointed at the current paths. */
function bench(): Leveling {
  if (changingDevice || state.getDaemon().info().state !== 'running') {
    throw new Error(t('device.benchDisconnected'))
  }
  if (!leveling) {
    const active = new Leveling(state.getPaths())
    leveling = active
    active.onEvent((e) => { if (leveling === active) emit('leveling:event', e) })
  } else {
    leveling.setPaths(state.getPaths())
  }
  return leveling
}

function emit(channel: string, payload: unknown): void {
  win?.webContents.send(channel, payload)
}

/**
 * How much bigger than the CSS the interface is drawn.
 *
 * Every size in styles.css is a hard px — 120 of them, one `rem` in the whole
 * sheet — so raising `body { font-size }` scales nothing but the few things
 * that inherit it. The zoom factor is the honest lever: it scales type,
 * spacing and icons together, exactly as if the sheet had been authored in
 * rem. The window grows with it so the same amount of content still fits.
 */
const UI_SCALE = 1.1

function rendererURL(): string {
  return new URL(process.env.ELECTRON_RENDERER_URL || pathToFileURL(join(__dirname, '../renderer/index.html')).href).href
}

function create(hidden = false): void {
  const sizeFile = join(app.getPath('userData'), 'window-size.json')
  win = new BrowserWindow({
    ...windowSize(sizeFile, screen.getPrimaryDisplay().workAreaSize, UI_SCALE),
    show: false,
    // macOS gets an opaque ground under its native frame. Windows is frameless
    // and the KIT draws the window shape itself (`body.win .app`: 12px radius +
    // a 1px rim, squared again when maximized), so the window has to be
    // transparent for those corners to exist at all - an opaque backgroundColor
    // paints square corners straight over them, which is what shipped. Windows
    // 11 rounds frameless windows itself via DWM; Windows 10 does not, so
    // without this the 12px is invisible there.
    backgroundColor: IS_MAC ? '#12100d' : '#00000000',
    transparent: !IS_MAC,
    // frameless with the traffic lights inset, so the kit's .titlebar can own
    // the top strip and stay draggable
    titleBarStyle: IS_MAC ? 'hiddenInset' : 'hidden',
    trafficLightPosition: IS_MAC ? { x: 18, y: 18 } : undefined,
    frame: IS_MAC,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false
    }
  })

  // After the load, not before: a zoom set on an empty webContents is reset
  // when the document arrives.
  win.webContents.on('did-finish-load', () => win?.webContents.setZoomFactor(UI_SCALE))
  if (!hidden) win.on('ready-to-show', () => win?.show())
  win.webContents.on('context-menu', (_event, params) => {
    if (!win || !params.isEditable || params.frame?.url !== rendererURL()) return
    const flags = params.editFlags
    const menu = Menu.buildFromTemplate([
      { role: 'undo', enabled: flags.canUndo },
      { role: 'redo', enabled: flags.canRedo },
      { type: 'separator' },
      { role: 'cut', enabled: flags.canCut },
      { role: 'copy', enabled: flags.canCopy },
      { role: 'paste', enabled: flags.canPaste },
      { role: 'selectAll', enabled: flags.canSelectAll }
    ])
    // Providing the frame enables system items such as macOS Password AutoFill.
    menu.popup({ window: win, frame: params.frame })
  })

  // `emit` guards on null, which only helps if something nulls it. On macOS
  // `window-all-closed` deliberately does not quit, so without this `win` keeps
  // pointing at a DESTROYED window and `win?.webContents` throws — optional
  // chaining does not catch that. Harmless while every emit() came from a
  // renderer call, fatal once the updater started pushing on a timer.
  win.webContents.on('render-process-gone', stopMonitor)
  win.webContents.on('render-process-gone', cancelPreview)
  win.webContents.on('did-start-loading', cancelPreview)
  win.on('closed', cancelPreview)
  win.webContents.on('render-process-gone', () => { void releaseGain() })
  win.webContents.on('did-start-loading', () => { void releaseGain() })
  win.on('closed', () => { void releaseGain() })
  win.webContents.on('did-start-loading', stopMonitor)
  win.on('close', (event) => {
    if (phasing) event.preventDefault()
    else if (win) saveWindowSize(sizeFile, win)
  })
  win.on('closed', () => { stopMonitor(); win = null })
  // The renderer squares the window's corners off when this is true. Aero Snap
  // never fires 'maximize', but a snapped window is just as flush against the
  // work area — and now that the window is transparent, leaving it rounded shows
  // the desktop through four notches at the screen edge. So judge by the bounds,
  // and watch resize/move as well.
  const flush = (): boolean => {
    if (!win) return false
    if (win.isMaximized()) return true
    const b = win.getBounds()
    const wa = screen.getDisplayMatching(b).workArea
    return b.y <= wa.y && b.y + b.height >= wa.y + wa.height
  }
  let was: boolean | null = null
  const notify = (): void => {
    const now = flush()
    if (now === was) return // resize/move fire continuously; only edges matter
    was = now
    emit('window:maximized', now)
  }
  win.on('maximize', notify)
  win.on('unmaximize', notify)
  win.on('resize', notify)
  win.on('move', notify)

  void win.loadURL(rendererURL())
}

// ── IPC ─────────────────────────────────────────────────────────────────

function handlers(): void {
  const trustedSender = (event: Electron.IpcMainInvokeEvent): boolean =>
    Boolean(win && event.sender === win.webContents && event.senderFrame === win.webContents.mainFrame
      && event.senderFrame?.url === rendererURL())
  const denied = { authenticated: false, session_persisted: false, error: 'This window cannot access Cortex Cloud sign-in.' }
  ipcMain.handle('cloud:search', (event, category: unknown, query: unknown, page: unknown, sort: unknown = 'popular', tag: unknown = '') => {
    if (!trustedSender(event)) return { error: denied.error }
    if ((category !== 'presets' && category !== 'captures') ||
        typeof query !== 'string' || (category === 'captures' && !query.trim()) || query.length > 120 || query.includes('\0') ||
        typeof page !== 'number' || !Number.isSafeInteger(page) || page < 0 || (category === 'captures' && page > 1000) ||
        (sort !== 'popular' && sort !== 'recent' && sort !== 'name' && sort !== 'author') ||
        typeof tag !== 'string' || tag.length > 100 || /[\s#\0]/.test(tag)) {
      return { error: 'Invalid Cloud search.' }
    }
    return searchCloud(state.getPaths(), category, query.trim(), page, sort, tag)
  })
  ipcMain.handle('cloud:cleanup', async (event, enabled: unknown) => {
    if (!trustedSender(event) || typeof enabled !== 'boolean') throw new Error(denied.error)
    await bench().call('cloud_cleanup', { enabled })
  })
  ipcMain.handle('cloud:downloads', async (event, refresh: unknown) => {
    if (!trustedSender(event) || (typeof refresh !== 'boolean' && refresh !== 'snapshot')) throw new Error(denied.error)
    const request = refresh === 'snapshot' ? { snapshot: true } : { refresh }
    return (await bench().call('cloud_downloads', request, 90000)).products
  })
  ipcMain.handle('cloud:manage', async (event, id: unknown, action: unknown, confirm: unknown) => {
    if (!trustedSender(event) || typeof id !== 'string' || !/^[a-f0-9-]{36}$/.test(id) || confirm !== true ||
        (action !== 'prepare' && action !== 'prepareOpen' && action !== 'keep' && action !== 'remove')) throw new Error(denied.error)
    const service = bench()
    if (rendering || service.busy) throw new Error(t('device.switchBusy'))
    const request = service.call('cloud_manage', { product_id: id, action, confirm }, 150000)
    rendering = request
    try { return (await request).products } finally { rendering = null }
  })
  const validOutput = (value: unknown) => value === 0 || value === 1 || value === 2 || value === 19
  ipcMain.handle('cloud:output', async (event, output: unknown) => {
    if (!trustedSender(event) || (output !== null && !validOutput(output))) throw new Error(denied.error)
    // A view exit can follow a recall already queued on the serialized service.
    if (output === null) return releaseOutput()
    const service = bench()
    if (rendering || service.busy) throw new Error(t('device.switchBusy'))
    outputOwner = service
    await service.call('cloud_output', { output }, 60000)
  })
  ipcMain.handle('cloud:open', async (event, id: unknown, output: unknown) => {
    if (!trustedSender(event) || (output !== undefined && !validOutput(output)) || typeof id !== 'string' || !/^[a-zA-Z0-9-]{1,100}$/.test(id)) throw new Error(denied.error)
    const service = bench()
    if (rendering || service.busy) throw new Error(t('device.switchBusy'))
    if (output !== undefined) outputOwner = service
    const request = service.call('cloud_open', { product_id: id, output }, 60000)
    rendering = request
    try { return (await request).grid } finally { rendering = null }
  })
  const takes = recordings(join(app.getPath('userData'), 'recorded-dis'))
  async function editTake(id: unknown, value: string | null) {
    if (typeof id !== 'string') throw new Error(t('cs.editFailed'))
    const name = await takes.edit(id, value)
    // Presets can edit the reference while the Leveling view is unmounted.
    if (leveling?.running) {
      const path = name === null ? null : await takes.pathFor(id)
      // The disk edit has already succeeded even if the bench disconnects.
      await leveling.call('use_riff', { name: 'di:' + id, path, if_loaded: true })
        .catch(() => console.warn('Could not refresh the active Leveling recording'))
    }
    return name
  }
  ipcMain.handle('di:list', event => {
    if (!trustedSender(event)) throw new Error(denied.error)
    return takes.list()
  })
  ipcMain.handle('di:rename', (event, id: unknown, name: unknown) => {
    if (!trustedSender(event) || typeof name !== 'string') throw new Error(t('cs.invalidTake'))
    return editTake(id, name)
  })
  ipcMain.handle('di:delete', async (event, id: unknown, confirm: unknown) => {
    if (!trustedSender(event) || confirm !== true) throw new Error(t('cs.editFailed'))
    await editTake(id, null)
  })
  ipcMain.handle('cloud:take', async event => {
    if (!trustedSender(event)) throw new Error(denied.error)
    const result = await bench().call('cloud_take', {}, 30000)
    if (!result.gain_warning && !result.error) gainOwner = null
    if (typeof result.audio !== 'string') throw new Error(String(result.error || t('preview.invalid')))
    const bytes = Buffer.from(result.audio, 'base64')
    const gainWarning = result.gain_warning
    try { return { ...await takes.save(bytes), gainWarning } } catch {
      // Keep the performance playable even if the disk is full.
      return { id: null, name: t('cs.unsavedTake'), gainWarning, audio: bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length) }
    }
  })
  function validDI(di: unknown): di is string | Float32Array[] {
    return typeof di === 'string' ? di.length <= 60 :
      Array.isArray(di) && (di.length === 1 || di.length === 2) &&
      di.every(ch => ch instanceof Float32Array && ch.length > 0 && ch.length <= 60 * 48000)
  }
  ipcMain.handle('cloud:di-info', (event, di: unknown) => {
    if (!trustedSender(event) || !validDI(di)) throw new Error(t('preview.invalid'))
    return bench().cloudDIInfo(di)
  })
  ipcMain.handle('cloud:reamp', async (event, id: unknown, di: unknown) => {
    if (!trustedSender(event) || !validDI(di) ||
        (id !== null && (typeof id !== 'string' || !/^[a-zA-Z0-9-]{1,100}$/.test(id)))) {
      throw new Error(t('preview.invalid'))
    }
    const service = bench()
    if (rendering || service.busy) throw new Error(t('device.switchBusy'))
    rendering = service.cloudReamp(id, di)
    try { return await rendering } finally { rendering = null }
  })
  ipcMain.on('cloud:played', (event, request: unknown) => {
    if (trustedSender(event) && rendering && leveling?.running && Number.isSafeInteger(request)) {
      void leveling.call('cloud_played', { request }).catch(() => {})
    }
  })
  ipcMain.handle('cloud:cancel', (event) => {
    if (trustedSender(event)) return cancelPreview()
  })
  ipcMain.handle('cloud:queue', (event, productId: unknown) => {
    if (!trustedSender(event) || typeof productId !== 'string' || !/^[a-zA-Z0-9-]{1,100}$/.test(productId)) {
      return { error: denied.error }
    }
    return queueCloudPreset(state.getPaths(), productId)
  })
  ipcMain.handle('cloud:preset-details', (event, productId: unknown) => {
    if (!trustedSender(event)) return { error: denied.error }
    if (typeof productId !== 'string' || !/^[a-zA-Z0-9-]{1,100}$/.test(productId)) {
      return { error: 'Invalid Cloud product ID.' }
    }
    return cloudPresetDetails(state.getPaths(), productId)
  })
  // Coalesce startup and window-open checks. Never loop on a rejected password.
  let resume = true
  let checking: ReturnType<typeof cloudAuth> | undefined
  ipcMain.handle('cloud:status', (event) => {
    if (!trustedSender(event)) return denied
    return checking ??= cloudAuth(state.getPaths(), resume ? 'resume' : 'status')
      .then(result => {
        if (!result.authenticated && result.passwordSaved) resume = false
        return result
      }).finally(() => { checking = undefined })
  })
  ipcMain.handle('cloud:autofill', event => {
    if (process.platform !== 'darwin' || !trustedSender(event) || !win || !event.senderFrame) return
    Menu.buildFromTemplate([{ role: 'paste' }, { role: 'selectAll' }])
      .popup({ window: win, frame: event.senderFrame })
  })
  ipcMain.handle('cloud:forget', async event => {
    if (!trustedSender(event)) return denied
    await checking
    return forgetCloudPassword(state.getPaths())
  })
  ipcMain.handle('cloud:logout', async event => {
    if (!trustedSender(event)) return denied
    resume = false
    await checking
    return cloudAuth(state.getPaths(), 'logout')
  })
  ipcMain.handle('cloud:login', async (event, email: unknown, password: unknown, savePassword: unknown = false) => {
    if (!trustedSender(event)) return denied
    if (typeof savePassword !== 'boolean' || typeof email !== 'string' || typeof password !== 'string' || !email.trim() || !password || email.length > 320 || password.length > 4096) {
      return { authenticated: false, session_persisted: false, error: 'Enter your Cortex Cloud email address and password.' }
    }
    await checking
    const result = await cloudAuth(state.getPaths(), 'login', { email: email.trim(), password, savePassword })
    resume = result.authenticated && savePassword && !result.error
    return result
  })
  ipcMain.handle('monitor:driver', async event => {
    if (!IS_MAC || !app.isPackaged || !trustedSender(event)) throw new Error(t('midi.denied'))
    const folder = join(app.getPath('home'), 'Library', 'Audio', 'MIDI Drivers')
    const bundle = 'PatchbayQC.plugin'
    await mkdir(folder, { recursive: true })
    await cp(join(process.resourcesPath, bundle), join(folder, bundle),
      { recursive: true, force: false, errorOnExist: true })
  })
  ipcMain.handle('monitor:start', async event => {
    if (!trustedSender(event)) throw new Error(t('midi.denied'))
    stopMonitor()
    const service = new JsonService(state.getPaths(), 'monitor')
    monitor = service
    try {
      const result = await service.call('start')
      if (!IS_MAC) return result
      return { ...result, installed: existsSync(join(app.getPath('home'), 'Library',
        'Audio', 'MIDI Drivers', 'PatchbayQC.plugin')) }
    }
    catch (err) {
      if (service === monitor) stopMonitor()
      throw err
    }
  })
  ipcMain.handle('monitor:stop', event => { if (trustedSender(event)) stopMonitor() })
  ipcMain.handle('monitor:direct', event => {
    if (IS_MAC || !trustedSender(event) || !monitor?.running) throw new Error(t('midi.denied'))
    return monitor.call('direct')
  })
  ipcMain.handle('monitor:read', event => {
    if (!trustedSender(event) || !monitor?.running) throw new Error(t('midi.denied'))
    return monitor.call('read')
  })
  ipcMain.handle('monitor:send', async (event, test) => {
    if (!trustedSender(event) || !monitor?.running || !test || !['cc', 'pc'].includes(test.kind))
      throw new Error(t('midi.denied'))
    const { channel, kind, value, controller } = test
    await monitor.call('send', { channel, kind, value, controller })
  })
  ipcMain.handle('monitor:scene', (event, session, channel, scene, confirm) => {
    if (!trustedSender(event) || !monitor?.running || confirm !== true || typeof session !== 'string')
      throw new Error(t('midi.denied'))
    return bench().call('midi_scene', { session, channel, scene, confirm })
  })
  ipcMain.handle('midi:foot', (event, session) => {
    if (!trustedSender(event) || typeof session !== 'string') throw new Error(t('midi.denied'))
    return bench().call('midi_foot', { session })
  })
  ipcMain.handle('midi:edit', (event, edit) => {
    if (!trustedSender(event) || edit?.confirm !== true || typeof edit.session !== 'string')
      throw new Error(t('midi.denied'))
    const { session, name, position, source, slot, expected, message, confirm } = edit
    return bench().call('midi_edit', { session, name, position, source, slot, expected, message, confirm })
  })
  ipcMain.handle('midi:read', (event) => {
    if (!trustedSender(event)) throw new Error(t('midi.denied'))
    return bench().call('midi_read')
  })
  ipcMain.handle('midi:apply', (event, session: unknown, expected: unknown, changes: unknown, confirm: unknown) => {
    if (!trustedSender(event) || confirm !== true || typeof session !== 'string' ||
        !expected || typeof expected !== 'object' || !changes || typeof changes !== 'object' ||
        Array.isArray(expected) || Array.isArray(changes)) throw new Error(t('midi.denied'))
    return bench().call('midi_apply', { session, expected, changes, confirm })
  })
  ipcMain.handle('snapshot', () => state.current() ?? state.refresh())
  ipcMain.handle('checks:run', () => state.push(true))

  ipcMain.handle('setup:run', async (_e, only?: CheckId[]) => {
    const snap = state.current() ?? (await state.refresh())
    const queue = snap.checks
      .filter((c) => c.fixable && c.status !== 'ok' && (!only || only.includes(c.id)))
      .map((c) => c.id)

    let done = 0
    let notice: string | null = null
    const total = queue.length
    const step = (label: string, id?: CheckId): void => emit('progress', { label, done, total, step: id })
    // keep the step tag on the sub-line progress an installer streams, or the
    // list loses track of which row is in flight
    const sub = (id: CheckId) => (p: Progress): void => emit('progress', { ...p, step: id })

    for (const id of queue) {
      step(snap.checks.find((c) => c.id === id)?.title ?? id, id)
      let error: string | null = null
      if (id === 'venv') {
        const python = await findPython()
        error = await install.createVenv(state.getPaths(), python, sub('venv'))
      } else if (id === 'clang') {
        // Apple's installer cannot run silently, so this is a status, not a
        // failure — the remaining steps must still run.
        notice = await install.installClang()
      } else if (id === 'instrumented') {
        error = await install.buildInstrumented(state.getPaths(), sub('instrumented'))
      } else if (id === 'register') {
        await registerDefaults()
      }
      done += 1
      if (error) {
        emit('progress', { label: error, done, total, finished: true, error })
        return state.push(true)
      }
    }
    emit('progress', { label: notice ?? t('prog.done'), done, total, finished: true })
    return state.push(true)
  })

  ipcMain.handle('clients:set', async (_e, ids: string[]) => {
    const paths = state.getPaths()
    const viaCli = await clients.writeClaudeCode(paths, ids.includes('code'))
    clients.write(paths, ids, viaCli ? ['code'] : [])
    return state.push(true)
  })

  // ── connect / disconnect / mode ───────────────────────────────────────
  //
  // Every one of these is the same call: decide a plan from what is true, run
  // it, report. They used to be six handlers that each did a piece — start the
  // daemon, launch the app, write a preference — and pressing them in an order
  // nobody had thought about left the app describing a session it did not have.
  const pursue = async (goal: Goal, mode?: Mode): Promise<Snapshot> => {
    if (changingDevice || phasing) return state.current() ?? state.refresh()
    if (rendering) throw new Error(t('device.switchBusy'))
    if (goal === 'disconnect' || goal === 'take-over') await stopBench()
    if (goal === 'disconnect') stayDisconnected = true
    if (goal === 'connect' || goal === 'take-over') {
      stayDisconnected = false
      bridgeFailures = 0                       // asked for by hand: try again
      saidGaveUp = false
      state.setBridgeGaveUp(false)
    }
    const out = await session.pursue(goal, mode, (label) =>
      emit('progress', { label, done: 0, total: 0 }))
    emit('progress', {
      label: out.error ?? 'Done', done: 1, total: 1, finished: true,
      error: out.error ?? undefined
    })
    return state.push()
  }

  ipcMain.handle('session:connect', () => pursue('connect'))
  // Ending somebody else's session is its own verb, never a side effect of
  // pressing Connect.
  ipcMain.handle('session:takeOver', () => pursue('take-over'))
  ipcMain.handle('session:disconnect', () => pursue('disconnect'))
  ipcMain.handle('session:plan', (_e, goal: Goal, mode?: Mode) => session.preview(goal, mode))

  ipcMain.handle('daemon:start', () => pursue('connect'))
  ipcMain.handle('daemon:stop', () => pursue('disconnect'))

  ipcMain.handle('device:select', async (_e, id: unknown) => {
    if (id !== null && typeof id !== 'string') throw new Error(t('device.missing'))
    if (id === state.getPrefs().deviceId) return state.current() ?? state.refresh()
    if (changingDevice || session.busy()) throw new Error(t('device.switchBusy'))
    let reconnect = false
    changingDevice = true
    try {
      const snap = await state.refresh()
      if (id !== null && !snap.devices?.some((d) => d.id === id)) throw new Error(t('device.missing'))
      if (snap.daemon.state === 'starting' || leveling?.busy) throw new Error(t('device.switchBusy'))
      if (snap.daemon.state === 'running') {
        if (snap.daemon.external) throw new Error(t('device.detachFirst'))
        await stopBench()
        await state.getDaemon().stop()
        reconnect = true
      }
      stayDisconnected = true
      state.updatePrefs({ deviceId: id })
      await state.push(true)
    } finally {
      changingDevice = false
    }
    return reconnect ? pursue('connect') : state.push()
  })

  /**
   * Switching mode is a re-connect, not a preference write.
   *
   * Setting `prefs.mode` alone left a live bridge session running under a
   * selector that said Direct. If nothing is connected the preference is all
   * there is to change; if something is, the session is rebuilt to match.
   */
  /**
   * Switching mode is a preference, and only ever a preference.
   *
   * With nothing connected it changes what Connect will do — no app is opened,
   * no daemon started. With a session live it is refused: reshaping a session
   * under the person using it is what Disconnect is for. Enforced here and not
   * only in the view, so no other caller can route around it.
   */
  const setMode = async (mode: Mode): Promise<Snapshot> => {
    const snap = state.current() ?? (await state.refresh())
    const gate = modeSwitch(session.factsFrom(snap, false), snap.daemon.state !== 'stopped')
    if (!gate.allowed) {
      emit('progress', { label: gate.why!, done: 1, total: 1, finished: true, error: gate.why! })
      return snap
    }
    state.updatePrefs({ mode })
    return state.push()
  }

  ipcMain.handle('daemon:mode', async (_e, mode: Mode) => setMode(mode))

  ipcMain.handle('cortex:launch', () => pursue('show-app'))
  ipcMain.handle('cortex:focus', () => pursue('show-app'))
  ipcMain.handle('cortex:quit', async () => {
    if (rendering || phasing) throw new Error(t('device.switchBusy'))
    // Quitting the app under a bridge session kills the session's transport and
    // leaves a daemon holding a dead FIFO. Take the session down first.
    const snap = state.current() ?? (await state.refresh())
    if (snap.daemon.state === 'running' && snap.daemon.session === 'bridge') {
      await stopBench()
      // Quitting the app is the user asking for the session to end, so hold it
      // ended — otherwise autoconnect relaunches the very app they just quit.
      stayDisconnected = true
      await session.pursue('disconnect', undefined, () => {})
    }
    await cortex.quit(state.getPaths().repo)
    return state.push()
  })

  ipcMain.handle('cortex:rebuild', async () => {
    await cortex.quit(state.getPaths().repo)
    const err = await install.buildInstrumented(state.getPaths(), (p) => emit('progress', p))
    emit('progress', { label: err ?? t('prog.rebuilt'), done: 1, total: 1, finished: true, error: err ?? undefined })
    await state.push(true)
    return err === null
  })

  ipcMain.handle('logs:read', (_e, limit: number) => logs.read(state.getPaths().logPath, limit))
  ipcMain.handle('logs:size', () => logs.size(state.getPaths().logPath))
  ipcMain.handle('logs:clear', () => { logs.clear(state.getPaths().logPath) })

  ipcMain.handle('prefs:get', () => state.getPrefs())
  ipcMain.handle('prefs:set', async (_e, patch: Partial<Prefs>) => {
    // The mode means the same thing in Preferences as it does on Home.
    const { mode, deviceId: _deviceId, ...rest } = patch
    if (changingDevice && rest.bench !== undefined) throw new Error(t('device.switchBusy'))
    if (Object.keys(rest).length) state.updatePrefs(rest)
    if (mode && mode !== state.getPrefs().mode) return setMode(mode)
    return state.push()
  })

  ipcMain.handle('path:choose', async (_e, what: 'repo' | 'cortex') => {
    const r = await dialog.showOpenDialog(win!, {
      title: what === 'repo' ? t('dialog.chooseRepo') : t('dialog.chooseApp'),
      properties: what === 'repo' ? ['openDirectory'] : IS_MAC ? ['openFile', 'treatPackageAsDirectory'] : ['openFile'],
      filters: what === 'cortex' && !IS_MAC ? [{ name: t('dialog.application'), extensions: ['exe'] }] : undefined
    })
    if (!r.canceled && r.filePaths[0]) state.updatePrefs({ [what]: r.filePaths[0] } as Partial<Prefs>)
    return state.push(true)
  })
  ipcMain.handle('shell:reveal', (_e, p: string) => { shell.showItemInFolder(p) })

  ipcMain.handle('update:state', () => updater.state())
  ipcMain.handle('update:check', () => updater.check())
  ipcMain.handle('update:download', () => updater.openDownload())
  ipcMain.handle('update:notes', () => updater.openNotes())
  ipcMain.handle('update:telegram', () => shell.openExternal('https://t.me/qc_mcp'))
  ipcMain.on('update:dismiss-notes', () => state.dismissNotes())
  ipcMain.on('update:install', () => { updater.install() })

  // ── the leveling bench ────────────────────────────────────────────────
  ipcMain.handle('leveling:start', () => { bench().start() })
  ipcMain.handle('leveling:stop', async () => { if (phasing) return; await cancelPreview(); await stopBench() })
  const phase = async (op: string, args: Record<string, unknown>) => {
    const service = bench()
    if (phasing || service.busy || session.busy()) throw new Error(t('device.switchBusy'))
    phasing = true
    try {
      return (await service.call(op, args, 600000)).take
    } finally {
      phasing = false
    }
  }
  ipcMain.handle('leveling:phaseScan', (event, di: unknown) => {
    if (!trustedSender(event) || !validDI(di)) throw new Error(t('preview.invalid'))
    return phase('phase_scan', diPayload(di))
  })
  ipcMain.handle('leveling:phaseApply', (_, token: string) => phase('phase_apply', { token }))
  ipcMain.handle('leveling:phaseUndo', (_, token: string) => phase('phase_undo', { token }))
  ipcMain.handle('leveling:state', () => bench().state())
  ipcMain.handle('leveling:folders', (_e, refresh?: boolean) => bench().folders(refresh))
  ipcMain.handle('leveling:open', (_e, key: string, pos: number, factory: boolean, cloud: string) =>
    bench().open(key, pos, factory, cloud))
  ipcMain.handle('leveling:level', (_e, row: number, db: number) => bench().level(row, db))
  ipcMain.handle('leveling:toggle', (_e, row: number, which: 'mute' | 'solo', on: boolean) =>
    bench().toggle(row, which, on))
  ipcMain.handle('leveling:scene', (_e, index: number) => bench().scene(index))
  ipcMain.handle('leveling:save', (_e, name, target) => bench().save(name, target))
  ipcMain.handle('leveling:dsp', () => bench().call('dsp'))
  ipcMain.handle('leveling:meter', (_e, on: boolean) => bench().meter(on))
  ipcMain.handle('leveling:audio', () => bench().audio())
  ipcMain.handle('leveling:sampleArm', async (event, o) => {
    if (!trustedSender(event)) throw new Error(denied.error)
    if (restoring) throw new Error(t('device.switchBusy'))
    const service = bench()
    if (o?.confirmedDb !== undefined) gainOwner = service
    try {
      const result = await service.sampleArm(o ?? {})
      if (result.confirm_gain_db !== undefined) gainOwner = null
      if (result.error) await releaseGain()
      return result
    } catch (error) {
      await releaseGain()
      throw error
    }
  })
  ipcMain.handle('leveling:sampleStatus', () => bench().sampleStatus())
  ipcMain.handle('leveling:sampleInfo', () => bench().sampleInfo())
  ipcMain.handle('leveling:sampleStop', () => bench().sampleStop())
  ipcMain.handle('leveling:sampleDiscard', async () => {
    const result = await bench().sampleDiscard()
    if (!result.gain_warning && !result.error) gainOwner = null
    return result
  })
  ipcMain.handle('leveling:measure', (_e, perceived?: boolean) => bench().measure(perceived))
  ipcMain.handle('leveling:autolevel', (_e, o) => bench().autolevel(o ?? {}))
  ipcMain.handle('leveling:applyTrim', (_e, o) => bench().applyTrim(o))
  ipcMain.handle('leveling:cancel', () => bench().cancel())
  ipcMain.handle('leveling:riffs', async (event, includeLegacy) => {
    if (!trustedSender(event)) throw new Error(denied.error)
    return { ...await bench().riffs(includeLegacy === true), takes: await takes.names() }
  })
  ipcMain.handle('leveling:useRiff', async (event, name: unknown) => {
    if (!trustedSender(event) || typeof name !== 'string') throw new Error(denied.error)
    const path = name.startsWith('di:') ? await takes.pathFor(name.slice(3)) : undefined
    return bench().useRiff(name, path)
  })
  ipcMain.handle('leveling:samplePlay', () => bench().samplePlay())
  ipcMain.handle('leveling:sampleStopPlay', () => bench().sampleStopPlay())
  ipcMain.handle('leveling:revertLevels', () => bench().revertLevels())
  ipcMain.handle('leveling:measureMany', (_e, presets, o) => bench().measureMany(presets, o ?? {}))
  ipcMain.handle('leveling:measureScenes', (_e, o) => bench().measureScenes(o ?? {}))
  ipcMain.handle('leveling:levelScenes', (_e, o) => bench().levelScenes(o ?? {}))
  ipcMain.handle('leveling:inputLevel', (_e, port?: number) => bench().inputLevel(port))
  ipcMain.handle('leveling:setInputLevel', (event, db: number, port?: number) => {
    if (!trustedSender(event) || !Number.isFinite(db)) throw new Error(denied.error)
    return bench().setInputLevel(db, port)
  })

  ipcMain.handle('window:isMaximized', () => Boolean(win?.isMaximized()))
  ipcMain.on('window:minimize', () => win?.minimize())
  ipcMain.on('window:maximizeToggle', () => (win?.isMaximized() ? win.unmaximize() : win?.maximize()))
  ipcMain.on('window:close', () => win?.close())
}

/**
 * The poll, plus the one thing it is allowed to decide on its own.
 *
 * `Connect as soon as the Quad Cortex is plugged in` only fires when there is
 * nothing left to set up and the daemon has not already failed — a daemon that
 * refused to start is not retried every two seconds until the user acts.
 */
/** Consecutive polls that have not seen the Quad Cortex. */
let missing = 0

/**
 * The user asked to be disconnected, and means it.
 *
 * Autoconnect is evaluated on every poll, so without this Disconnect was a
 * button that did nothing: it stopped the daemon, the next tick saw a stopped
 * daemon and a present device, and connected straight back. Set by an explicit
 * disconnect, cleared by an explicit connect — a session dropped because the
 * device went away does NOT set it, so re-plugging still reconnects.
 */
let stayDisconnected = false

/**
 * Consecutive bridge sessions that died almost as soon as they opened.
 *
 * Cortex Control segfaults under the interposer, and a poll that simply
 * reopens whatever is missing turns one crash into a loop — four launches and
 * four crashes in two minutes, none of them asked for. Past the limit
 * Patchbay stops reopening the app and says so; Connect resets the budget,
 * because asking again is the user's call and not the poll's.
 */
let bridgeFailures = 0
/** So the give-up sentence is said once, not on every poll. */
let saidGaveUp = false

async function tick(): Promise<void> {
  if (changingDevice) return
  const snap = await state.push()
  // Let the bench unwind its temporary USB routes before retiring the session.
  if (changingDevice || phasing) return

  /*
   * Unplugging (or re-enumerating) the device invalidates the handle the daemon
   * is holding. It keeps running and looking healthy while every read fails for
   * ever, so the session has to be retired — the poll is the only thing that
   * knows. Two consecutive misses, because one `ioreg` hiccup should not tear
   * down a working session. Reconnecting then goes through the normal path
   * below, or the Connect button when autoconnect is off.
   */
  if (snap.daemon.state === 'running') {
    // A bridge session rides Cortex Control's own handle, so quitting the app
    // takes the session with it — every call then fails with "inject FIFO
    // unavailable" against a daemon that still looks healthy.
    const bridgeLost = snap.daemon.session === 'bridge' && !snap.cortex.running
    // A bridge session that has been up a while is a working one: whatever
    // happens to it later is not a reason to stop trusting the mode.
    if (!bridgeLost && !bridgeDiedYoung(snap.daemon.startedAt, Date.now())) {
      bridgeFailures = 0
      saidGaveUp = false
    }
    missing = snap.device.present && !deviceIssue(snap) && !bridgeLost ? 0 : missing + 1
    if (missing >= 2) {
      missing = 0
      // Count only a bridge that died young — an unplugged device is not
      // Cortex Control's fault and must not spend the retry budget.
      if (bridgeLost && bridgeDiedYoung(snap.daemon.startedAt, Date.now())) {
        bridgeFailures += 1
      }
      await stopBench()
      await state.getDaemon().stop()
      await state.push()
      return
    }
  } else {
    missing = 0
  }

  const exhausted = bridgeFailures >= BRIDGE_RETRY_LIMIT
  state.setBridgeGaveUp(exhausted)
  if (exhausted && !saidGaveUp) {
    saidGaveUp = true
    const why = t('bridge.givenUp', { n: String(bridgeFailures) })
    emit('progress', { label: why, done: 1, total: 1, finished: true, error: why })
    await state.push()                         // so the strip appears at once
  }
  if (!shouldAutoconnect({
    autoconnect: snap.prefs.autoconnect,
    stayDisconnected,
    retriesExhausted: exhausted,
    busy: session.busy(),
    devicePresent: snap.device.present && !deviceIssue(snap) &&
      !(snap.prefs.deviceId && snap.cortex.running),
    daemonState: snap.daemon.state,
    daemonError: Boolean(snap.daemon.error),
    daemonSupported: snap.daemon.supported,
    setupPending: setupRequired(snap).length > 0
  })) return
  // Through the plan, like every other route in. Starting the daemon directly
  // here meant autoconnect in Bridge mode fired at a closed Cortex Control and
  // failed on the daemon's own BridgeError — a connection the plan would have
  // opened the app for first.
  await session.pursue('connect', undefined, () => {})
  await state.push()
}

/** First install writes the clients that are actually present on the machine. */
async function registerDefaults(): Promise<void> {
  const paths = state.getPaths()
  const found = clients.list().filter((c) => c.found).map((c) => c.id)
  const viaCli = await clients.writeClaudeCode(paths, found.includes('code'))
  clients.write(paths, found, viaCli ? ['code'] : [])
}

// ── lifecycle ───────────────────────────────────────────────────────────

void app.whenReady().then(async () => {
  state.init()
  handlers()
  create(IS_MAC && app.commandLine.hasSwitch('start-hidden'))
  await state.push()

  // one cheap poll keeps the meter and the app/device state honest without
  // asking the renderer to guess
  ticker = setInterval(() => { void tick() }, 2000)
  void tick()

  updater.start((u) => emit('update', u), () => state.getPrefs().updates)

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) create()
    else if (win && !win.isVisible()) win.show()
  })
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit()
})

app.on('before-quit', (event) => {
  if (phasing) { event.preventDefault(); return }
  if (gainOwner || restoring) {
    event.preventDefault()
    void releaseGain().then(() => app.quit())
    return
  }
  if (rendering) {
    event.preventDefault()
    void cancelPreview().then(() => app.quit())
    return
  }
  if (outputOwner || releasingOutput) {
    event.preventDefault()
    void releaseOutput().catch(() => {
      outputOwner = null
      console.warn('Check the temporary output on the QC.')
    }).finally(() => app.quit())
    return
  }
  stopMonitor()
  if (ticker) clearInterval(ticker)
  updater.stop()
  leveling?.stop()
  state.getDaemon()?.stop()
  if (state.getPrefs().quitApp) void cortex.quit(state.getPaths().repo)
})
