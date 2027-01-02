import { contextBridge, ipcRenderer } from 'electron'
import type {
  Api, ApplyResult, AudioState, AutoResult, CheckId, CloudPresetDetails, CloudProductPage, CloudStatus, LevelEvent, LogLine, Measurement, Mode,
  Prefs, PresetFolder, PresetState, Progress, ReportResult, RiffList, SampleState, SceneRow,
  Snapshot, UpdateState, InputLevel, ArmOptions
} from '../shared/types.js'

/** Subscribe to a main-process push; returns the unsubscribe. */
function on<T>(channel: string, cb: (v: T) => void): () => void {
  const handler = (_e: unknown, v: T): void => cb(v)
  ipcRenderer.on(channel, handler)
  return () => { ipcRenderer.off(channel, handler) }
}

const api: Api = {
  monitor: {
    start: () => ipcRenderer.invoke('monitor:start'),
    direct: () => ipcRenderer.invoke('monitor:direct'),
    installDriver: () => ipcRenderer.invoke('monitor:driver'),
    read: () => ipcRenderer.invoke('monitor:read'),
    stop: () => ipcRenderer.invoke('monitor:stop'),
    send: (test) => ipcRenderer.invoke('monitor:send', test),
    scene: (session, channel, scene, confirm) => ipcRenderer.invoke('monitor:scene', session, channel, scene, confirm)
  },
  midiRead: () => ipcRenderer.invoke('midi:read'),
  midiFoot: session => ipcRenderer.invoke('midi:foot', session),
  midiEdit: edit => ipcRenderer.invoke('midi:edit', edit),
  midiApply: (session, expected, changes, confirm) =>
    ipcRenderer.invoke('midi:apply', session, expected, changes, confirm),
  cloudSearch: (category, query, page, sort, tag) => ipcRenderer.invoke('cloud:search', category, query, page, sort, tag) as Promise<CloudProductPage>,
  cloudQueue: id => ipcRenderer.invoke('cloud:queue', id),
  cloudCleanup: enabled => ipcRenderer.invoke('cloud:cleanup', enabled),
  cloudDownloads: refresh => ipcRenderer.invoke('cloud:downloads', refresh),
  cloudManage: (id, action, confirm) => ipcRenderer.invoke('cloud:manage', id, action, confirm),
  cloudOpen: (id, output) => ipcRenderer.invoke('cloud:open', id, output),
  cloudOutput: output => ipcRenderer.invoke('cloud:output', output),
  cloudDIInfo: di => ipcRenderer.invoke('cloud:di-info', di),
  cloudTake: () => ipcRenderer.invoke('cloud:take'),
  recordedDIs: () => ipcRenderer.invoke('di:list'),
  renameDI: (id, name) => ipcRenderer.invoke('di:rename', id, name),
  deleteDI: (id, confirm) => ipcRenderer.invoke('di:delete', id, confirm),
  cloudPlayed: request => ipcRenderer.send('cloud:played', request),
  cloudReamp: (id, di) => ipcRenderer.invoke('cloud:reamp', id, di),
  cloudCancel: () => ipcRenderer.invoke('cloud:cancel'),
  cloudPresetDetails: (productId) => ipcRenderer.invoke('cloud:preset-details', productId) as Promise<CloudPresetDetails>,
  cloudStatus: () => ipcRenderer.invoke('cloud:status') as Promise<CloudStatus>,
  cloudAutoFill: process.platform === 'darwin' ? () => ipcRenderer.invoke('cloud:autofill') : undefined,
  cloudForgetPassword: () => ipcRenderer.invoke('cloud:forget'),
  cloudLogin: (email, password, savePassword) => ipcRenderer.invoke('cloud:login', email, password, savePassword) as Promise<CloudStatus>,
  cloudLogout: () => ipcRenderer.invoke('cloud:logout') as Promise<CloudStatus>,
  snapshot: () => ipcRenderer.invoke('snapshot') as Promise<Snapshot>,
  onSnapshot: (cb) => on<Snapshot>('snapshot', cb),
  onProgress: (cb) => on<Progress>('progress', cb),

  runChecks: () => ipcRenderer.invoke('checks:run') as Promise<Snapshot>,
  runSetup: (ids?: CheckId[]) => ipcRenderer.invoke('setup:run', ids) as Promise<Snapshot>,

  setClients: (ids: string[]) => ipcRenderer.invoke('clients:set', ids) as Promise<Snapshot>,

  // One press, one plan. The renderer no longer sequences launch-then-start
  // itself — that sequence lives in shared/session.ts, where the tests read it.
  connect: () => ipcRenderer.invoke('session:connect') as Promise<Snapshot>,
  disconnect: () => ipcRenderer.invoke('session:disconnect') as Promise<Snapshot>,
  takeOver: () => ipcRenderer.invoke('session:takeOver') as Promise<Snapshot>,

  daemonStart: () => ipcRenderer.invoke('daemon:start') as Promise<Snapshot>,
  daemonStop: () => ipcRenderer.invoke('daemon:stop') as Promise<Snapshot>,
  setMode: (mode: Mode) => ipcRenderer.invoke('daemon:mode', mode) as Promise<Snapshot>,
  selectDevice: (id) => ipcRenderer.invoke('device:select', id) as Promise<Snapshot>,

  cortexLaunch: () => ipcRenderer.invoke('cortex:launch') as Promise<Snapshot>,
  cortexFocus: () => ipcRenderer.invoke('cortex:focus') as Promise<Snapshot>,
  cortexQuit: () => ipcRenderer.invoke('cortex:quit') as Promise<Snapshot>,
  cortexRebuild: () => ipcRenderer.invoke('cortex:rebuild') as Promise<boolean>,

  readLog: (limit: number) => ipcRenderer.invoke('logs:read', limit) as Promise<LogLine[]>,
  clearLog: () => ipcRenderer.invoke('logs:clear') as Promise<void>,
  logSize: () => ipcRenderer.invoke('logs:size') as Promise<number>,

  getPrefs: () => ipcRenderer.invoke('prefs:get') as Promise<Prefs>,
  setPrefs: (patch: Partial<Prefs>) => ipcRenderer.invoke('prefs:set', patch) as Promise<Snapshot>,

  choosePath: (what) => ipcRenderer.invoke('path:choose', what) as Promise<Snapshot>,
  reveal: (p: string) => ipcRenderer.invoke('shell:reveal', p) as Promise<void>,

  update: {
    state: () => ipcRenderer.invoke('update:state') as Promise<UpdateState>,
    check: () => ipcRenderer.invoke('update:check') as Promise<UpdateState>,
    install: () => ipcRenderer.send('update:install'),
    download: () => ipcRenderer.invoke('update:download') as Promise<void>,
    openNotes: () => ipcRenderer.invoke('update:notes') as Promise<void>,
    openTelegram: () => ipcRenderer.invoke('update:telegram') as Promise<void>,
    dismissNotes: () => ipcRenderer.send('update:dismiss-notes'),
    onState: (cb) => on<UpdateState>('update', cb)
  },

  leveling: {
    phaseScan: (riff) => ipcRenderer.invoke('leveling:phaseScan', riff),
    phaseApply: (token) => ipcRenderer.invoke('leveling:phaseApply', token),
    phaseUndo: (token) => ipcRenderer.invoke('leveling:phaseUndo', token),
    start: () => ipcRenderer.invoke('leveling:start') as Promise<void>,
    stop: () => ipcRenderer.invoke('leveling:stop') as Promise<void>,
    state: () => ipcRenderer.invoke('leveling:state') as Promise<PresetState>,
    folders: (refresh?: boolean) =>
      ipcRenderer.invoke('leveling:folders', refresh) as Promise<PresetFolder[]>,
    open: (key: string, pos: number, factory: boolean, cloudId: string) =>
      ipcRenderer.invoke('leveling:open', key, pos, factory, cloudId) as Promise<PresetState>,
    level: (row: number, db: number) =>
      ipcRenderer.invoke('leveling:level', row, db) as Promise<number>,
    toggle: (row: number, which: 'mute' | 'solo', on: boolean) =>
      ipcRenderer.invoke('leveling:toggle', row, which, on) as Promise<boolean>,
    scene: (index: number) => ipcRenderer.invoke('leveling:scene', index) as Promise<number>,
    save: (name?: string, target?: { folderKey: string; position: number; name?: string }) =>
      ipcRenderer.invoke('leveling:save', name, target) as Promise<{ name: string; position: number }>,
    dsp: () => ipcRenderer.invoke('leveling:dsp'),
    meter: (on: boolean) => ipcRenderer.invoke('leveling:meter', on) as Promise<boolean>,
    audio: () => ipcRenderer.invoke('leveling:audio') as Promise<AudioState>,
    sampleArm: (o?: ArmOptions) =>
      ipcRenderer.invoke('leveling:sampleArm', o) as Promise<SampleState>,
    sampleStatus: () => ipcRenderer.invoke('leveling:sampleStatus') as Promise<SampleState>,
    sampleInfo: () => ipcRenderer.invoke('leveling:sampleInfo') as Promise<SampleState>,
    sampleStop: () => ipcRenderer.invoke('leveling:sampleStop') as Promise<SampleState>,
    sampleDiscard: () =>
      ipcRenderer.invoke('leveling:sampleDiscard') as Promise<SampleState>,
    measure: (perceived?: boolean) =>
      ipcRenderer.invoke('leveling:measure', perceived) as Promise<Measurement>,
    cancel: () => ipcRenderer.invoke('leveling:cancel') as Promise<{ cancelling: boolean }>,
    riffs: includeLegacy => ipcRenderer.invoke('leveling:riffs', includeLegacy) as Promise<RiffList>,
    useRiff: (name: string) => ipcRenderer.invoke('leveling:useRiff', name),
    applyTrim: (o: {
      folderKey?: string; position?: number; isFactory?: boolean; cloudId?: string; name?: string
      row?: number; db: number; absolute?: boolean
    }) => ipcRenderer.invoke('leveling:applyTrim', o) as Promise<ApplyResult>,
    autolevel: (o?: { target?: number; tolerance?: number; dryRun?: boolean }) =>
      ipcRenderer.invoke('leveling:autolevel', o) as Promise<AutoResult>,
    samplePlay: () =>
      ipcRenderer.invoke('leveling:samplePlay') as Promise<{ playing: boolean; seconds: number }>,
    sampleStopPlay: () => ipcRenderer.invoke('leveling:sampleStopPlay') as Promise<void>,
    revertLevels: () =>
      ipcRenderer.invoke('leveling:revertLevels') as Promise<{
        reverted: { row: number; db: number }[]
      }>,
    measureMany: (presets, o) =>
      ipcRenderer.invoke('leveling:measureMany', presets, o) as Promise<ReportResult>,
    measureScenes: (o) =>
      ipcRenderer.invoke('leveling:measureScenes', o) as Promise<{ rows: SceneRow[] }>,
    levelScenes: (o) => ipcRenderer.invoke('leveling:levelScenes', o) as Promise<{ written: boolean }>,
    inputLevel: (port?: number) =>
      ipcRenderer.invoke('leveling:inputLevel', port) as Promise<InputLevel>,
    setInputLevel: (db: number, port?: number) =>
      ipcRenderer.invoke('leveling:setInputLevel', db, port) as Promise<InputLevel>,
    onEvent: (cb) => on<LevelEvent>('leveling:event', cb)
  },

  window: {
    isMaximized: () => ipcRenderer.invoke('window:isMaximized') as Promise<boolean>,
    onMaximized: (cb) => on<boolean>('window:maximized', cb),
    minimize: () => ipcRenderer.send('window:minimize'),
    maximizeToggle: () => ipcRenderer.send('window:maximizeToggle'),
    close: () => ipcRenderer.send('window:close')
  }
}

contextBridge.exposeInMainWorld('patchbay', api)
