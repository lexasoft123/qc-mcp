/** The contract between the main process and the renderer. */

import type { Language, Locale } from './i18n/rules.js'
import type { Release } from './releases.js'

export type Platform = 'mac' | 'win'
/**
 * What the user asked for. Two, not three: `auto` named a DECISION
 * rather than a session — it resolved to bridge/shared or direct depending on
 * whether Cortex Control happened to be running — so the front page could not
 * say what Connect would do without re-deriving it, which is the ambiguity
 * this whole screen was rebuilt to remove.
 */
export type Mode = 'bridge' | 'direct'
/**
 * What the daemon actually opened. `auto` resolves at connect time, so the
 * preference alone never says whether the session needs Cortex Control —
 * 'shared' is the Windows second-handle case.
 */
export type SessionMode = 'bridge' | 'shared' | 'direct'
export type DaemonState = 'stopped' | 'starting' | 'running'
export type CheckStatus = 'ok' | 'missing' | 'checking'

/**
 * The preflight checks. `clang` and `instrumented` exist only on macOS: the
 * DYLD interposer is what lets the MCP share a session there, and Windows
 * needs none of it (the HID stack hands out a second, non-exclusive handle).
 */
export type CheckId = 'python' | 'venv' | 'clang' | 'app' | 'instrumented' | 'register' | 'device'

export interface Check {
  id: CheckId
  title: string
  /** May contain a single level of <code> markup. */
  detail: string
  status: CheckStatus
  /** false for the things Patchbay can only observe: Python, the app, the device. */
  fixable: boolean
}

export interface ClientTarget {
  id: string
  name: string
  path: string
  /** the client itself is installed on this machine */
  found: boolean
  /** our server entry is present in its config */
  installed: boolean
  /** How the config is written — Codex keeps TOML, the rest JSON. The clients
   *  sheet shows the matching snippet. */
  format: 'json' | 'toml'
  /** installed, but from before the daemon: it still opens the device itself,
   *  so it will fail while the daemon holds one */
  stale: boolean
}

export interface InstrumentedInfo {
  built: boolean
  version: string | null
  /** injection is only permitted with the hardened runtime OFF */
  hardenedRuntimeOff: boolean
  libraryValidationOff: boolean
}

export interface CortexInfo {
  installed: boolean
  path: string
  version: string | null
  running: boolean
  pid: number | null
  /** The running app is the instrumented copy, not the stock one (macOS). */
  runningInstrumented?: boolean
  /** macOS only */
  instrumented: InstrumentedInfo | null
  /** the source app moved past the instrumented copy (macOS only) */
  needsRebuild: boolean
}

/**
 * The session lock — who holds the Quad Cortex, and how.
 *
 * Written by whoever opened the device (qc_mcp/lockfile.py), read by everyone.
 * It is the answer to "what is running", replacing three inferences that could
 * each be true about a different world.
 */
export interface SessionLock {
  pid: number
  /** 'daemon' serves clients; 'mcp' is a stdio server that opened the device
   *  itself; 'bench' is the leveling service. */
  owner: 'daemon' | 'mcp' | 'bench'
  mode: SessionMode
  socket: string
  startedAt: number | null
  firmware: string | null
  /** 'patchbay' for one we started — anything else is somebody else's. */
  launchedBy: string | null
  /** The Cortex Control a bridge or shared session rides, when there is one. */
  appPid: number | null
}

export interface DaemonInfo {
  state: DaemonState
  pid: number | null
  startedAt: number | null
  socket: string
  mode: Mode
  /** The mode the running daemon reported, or null before it has said. */
  session: SessionMode | null
  deviceId?: string | null
  /** Running, but started outside this app — adopted, not spawned. */
  external?: boolean
  /** false once we have proven this qc-mcp build has no daemon entry point */
  supported: boolean
  error: string | null
  reportsPerSecond: number
  clients: string[]
}

export interface DeviceInfo {
  present: boolean
  /** which model answered - 'Quad Cortex' / 'Quad Cortex Mini' */
  model: string | null
  serial: string | null
  firmware: string | null
}

export interface UsbDevice {
  id: string
  model: string
  serial: string | null
}

export interface Paths {
  repo: string
  bin: string
  python: string
  cortex: string
  logPath: string
  socket: string
  /** The same paths with $HOME collapsed to `~`, for display. */
  show: {
    repo: string
    bin: string
    cortex: string
    logPath: string
    socket: string
  }
}

export interface Prefs {
  login: boolean
  autoconnect: boolean
  quitApp: boolean
  verbose: boolean
  logSessions: number
  autoRebuild: boolean
  mode: Mode
  deviceId: string | null
  repo: string | null
  cortex: string | null
  /** The presets parked on the leveling bench, in column order. */
  bench: BenchSlot[]
  /** Write each level change straight into the preset file. */
  benchAutoSave: boolean
  phasingGuideSeen: boolean
  presetsGuideSeen: boolean
  /** Ask GitHub every few hours whether a newer Patchbay is out. */
  updates: boolean
  /** The UI language: a locale, or `system` to follow the machine. */
  language: Language
}

export interface Snapshot {
  platform: Platform
  /** The running app version, from the updater — see its `version()`. */
  version: string
  unseenReleases: Release[]
  /** The locale in use, resolved from the preference and the system. */
  locale: Locale
  /** What `system` would pick right now — the switcher names it. */
  systemLocale: Locale
  paths: Paths
  checks: Check[]
  clients: ClientTarget[]
  daemon: DaemonInfo
  /** Who holds the device, from the record they wrote. Null when nobody does. */
  lock: SessionLock | null
  cortex: CortexInfo
  device: DeviceInfo
  devices: UsbDevice[] | null
  prefs: Prefs
  /**
   * Patchbay has stopped reopening Cortex Control on its own, because the
   * bridge kept dying as soon as it opened. A state, not a moment: the toast
   * that announced it is long gone by the time anyone looks at the window.
   */
  bridgeGaveUp: boolean
}

// ── the preset-leveling bench ───────────────────────────────────────────

/** One grid row's output block — the QC's Lane Output Control (#23000). */
export interface Lane {
  row: number
  /** VOLUME, in dB on the calibrated -40..+12 range. */
  db: number
  /** PAN as the device shows it: -50 = hard left, 0 = centre, +50 = hard right. */
  pan: number
  mute: boolean
  solo: boolean
  outPortId: number
  /** Human label for the destination, e.g. "Multi Out". */
  out: string
  /** false when the lane is routed nowhere — in the preset, but silent. */
  active: boolean
  /** Reaches a real output (not unrouted, not an internal merge bus). */
  physical: boolean
  blocks: number
}

export interface PresetState {
  name: string
  folderKey: string
  position: number | null
  isFactory: boolean
  cloudId?: string
  /** 0-7 = scenes A-H */
  scene: number
  sceneLabels: string[]
  lanes: Lane[]
}

/** A slot on the bench: a preset the user parked there to balance. */
export interface BenchSlot {
  folderKey: string
  position: number
  name: string
  isFactory?: boolean
  /** Downloads are recalled by cloud id, not folder+position. "" for the rest. */
  cloudId: string
  /** The scene this preset was last left on, so returning to it restores it.
   *  null until you have actually picked one here — the bench must not override
   *  a preset's own default scene the first time it loads it. */
  scene: number | null
}

export interface PresetRef {
  position: number
  name: string
  cloudId: string
}

export interface PresetFolder {
  key: string
  name: string
  isFactory: boolean
  /** A cloud Downloads folder: its presets have no usable position. */
  isDownloads: boolean
  presets: PresetRef[]
}

/** An input port's preamp trim, as the device holds it. */
export interface InputLevel {
  port: number
  db: number
  minDb: number
  maxDb: number
  /** A write asked for more than the range allows; `db` is where it stopped. */
  clamped?: boolean
}

/** One output's live reading, straight from the device's IOMeter stream. */
export interface MeterOutput {
  level: number
  reduction_db?: number | null
}

export interface DspReading {
  shared_meter_stream?: boolean
  cores: { core: number; percent: number; max_percent: number }[]
  inhibited: { global_gate: boolean; global_eq: boolean } | null
  meters: { row: number; col: number; name: string; peak_reduction_db: number | null; last_reduction_db: number | null }[]
}

/** One scene's line in the per-scene report. */
export interface SceneRequest {
  target: number
  scenes: number[]
  preset: BenchSlot
  trims?: Record<string, number>
}

export interface SceneResult {
  written: boolean
  scenes: { scene: number; skipped?: string; measured?: number; true_peak_dbtp?: number; applied_db?: number }[]
}

export interface SceneRow {
  scene: number
  name?: string | null
  measured?: number | null
  true_peak?: number | null
  correction_db?: number | null
  /** The true-peak guard would cap this trim. */
  limited?: boolean
  /** No data of its own — the device answers with scene A's, so it is skipped. */
  undefinedScene?: boolean
  error?: string | null
}

/** One preset's line in the level report. */
export interface ReportRow {
  position: number
  name?: string
  row?: number
  lufs?: number | null
  n5?: number | null
  true_peak?: number | null
  /** The metric being levelled by — LUFS, or relative sones when perceived. */
  measured?: number | null
  correction_db?: number | null
  error?: string | null
}

/** What one Apply did — the number written, and where the fader landed. */
export interface ApplyResult {
  row: number
  /** dB actually given, after the fader's own ends. */
  applied_db: number
  from_db: number
  db: number
  preset?: string | null
  position?: number
  limited_by?: 'range'
  short_by_db?: number
  knob_limit_db?: number
  error?: string
}

/** One of the riffs the bench brings itself. */
export interface Riff {
  name: string
  why: string
  seconds: number
  path: string
  rendered: boolean
}

export interface RiffList {
  riffs: Riff[]
  takes?: { id: string; name: string }[]
  /** Built-in name, di:<id> for a saved recording, or null for the original reference. */
  loaded: string | null
  /** The original single-file Leveling reference exists. */
  recorded: boolean
  legacyAudio?: string
  error?: string
}

export interface ReportResult {
  target: number
  metric: string
  rows: ReportRow[]
  spread: number | null
  /** The run stopped early because Stop was pressed. */
  cancelled?: boolean
}

export interface PhaseTake {
  layoutChanged: boolean
  measurementOnly: boolean
  token: string
  preset: string
  scene: number
  amps: { row: number; name: string; cab: string; db: number }[]
  pairs: { a: number; b: number; correlation: number; degrees: (number | null)[] }[]
  bands: number[]
  proposed: { row: number; column: number }[]
  testSlots: { row: number; column: number }[]
  stereoLevels: [number, number, number]
  kept?: boolean
  trials?: { inverted: number[]; gain: number; channels: [number, number] }[]
  channelGain?: [number, number]
  normalRows?: number[]
  measuredGain?: number
  gain: number
  audio: string
  /** Twelfth-octave centers from 62.5 Hz to 8 kHz. Null means insufficient energy. */
  phaseSpectrum: (number | null)[]
  predictedSpectrum: (number | null)[]
  stereoSpectrum: number[]
  interaction: number[]
  predicted: number[]
}

export type LevelEvent =
  | { event: 'phase'; step: 'routing' | 'recording' | 'isolating' | 'checking' | 'restoring' | 'applying' | 'comparing'
      name?: string; index?: number; total?: number }
  | { event: 'cloudCollected'; productId: string }
  | { event: 'cloudPreview'; productId: string; phase: 'checking' | 'requesting' | 'syncing' | 'waiting' }
  | { event: 'reampAudio'; request: number; pcm: string; last: boolean }
  | { event: 'reamp'; phase: 'recall' | 'record' | 'restore' }
  | { event: 'reduction'; meters: DspReading['meters'] }
  | {
      event: 'meter'; at: number; outputs: Record<string, MeterOutput>
    }
  | { event: 'stopped'; error: string | null }
  | { event: 'fatal'; error: string }
  | { event: 'autolevel'; row: number; step: AutoStep }
  | { event: 'measuring'; index: number; name: string; total: number }
  | { event: 'measured'; row: ReportRow }
  | { event: 'cancelled'; done: number; total: number }
  | { event: 'play'; done?: boolean; error?: string }
  | { event: 'scene_measuring'; scene: number }
  | { event: 'scene_measured'; row: SceneRow }

/** One measure->correct pass of the automatic loop. */
export interface AutoStep {
  n: number
  /** LUFS, or relative sones when levelling by perceived loudness. */
  measured: number | null
  /** How far off target this reading was, in dB. */
  delta_db: number | null
  true_peak_dbtp: number | null
  /** The trim written after this reading; null on the first, measure-only pass. */
  wrote_db: number | null
  limited_by?: 'true_peak'
  backed_off_to_db?: number
}

/** What one capture measured. Everything is null when it could not be measured. */
export interface Measurement {
  duration_s: number
  silent: boolean
  sample_peak_dbfs: number | null
  lufs_integrated?: number | null
  true_peak_dbtp?: number | null
  rms_dbfs?: number | null
  zwicker_n5_rel?: number | null
  /** Present when the capture cannot be trusted — silence, below the gate, too short. */
  error?: string
}

export interface AutoResult {
  target: number
  metric: string
  iterations: AutoStep[]
  written: boolean
  converged?: boolean
  limited?: boolean
  final_delta_db?: number | null
  final_trim_db?: number | null
  suggested_db?: number
  trim_block?: { row: number; knob: string; column?: number; added?: boolean }
  error?: string
}

export interface ArmOptions {
  thresholdDbfs?: number
  maxSeconds?: number
  preview?: boolean
  gainDb?: number
  confirmedDb?: number
}

/** The reference riff the measured half plays into every preset. */
export interface SampleState {
  confirm_gain_db?: number
  gain_warning?: string
  state: 'idle' | 'armed' | 'recording' | 'done'
  seconds_recorded: number
  input_dbfs: number | null
  threshold_dbfs: number
  max_seconds: number
  silence_seconds: number
  error?: string | null
  /** Peak envelope of the take, 0..1 — what the waveform draws. The audio itself
   *  runs to tens of megabytes and this crosses a socket on every poll. */
  peaks?: number[]
  /** Set once the take is kept. */
  path?: string
  duration_s?: number
  peak_dbfs?: number | null
  lufs?: number | null
}

/** Whether the optional audio extra is installed, and what it can see. */
export interface AudioState {
  available: boolean
  error?: string
  hint?: string
  quadCortex: { index: number; name: string; inputs: number; outputs: number } | null
  /** Path of the stored reference riff, or null when none has been recorded. */
  sample: string | null
}

export type LogDirection = 'tx' | 'rx' | 'sys' | 'err'

export interface LogLine {
  t: string
  source: 'MCP' | 'Patchbay' | 'Cortex Control' | 'Quad Cortex' | 'Bridge'
  dir: LogDirection
  text: string
}

export interface Progress {
  /** the step currently running */
  label: string
  /** which check it belongs to, so the list can mark just that row */
  step?: CheckId
  done: number
  total: number
  /** set when the run finished */
  finished?: boolean
  error?: string
}

/**
 * Where the updater is, pushed on its own channel rather than folded into the
 * Snapshot: a Windows download reports progress many times a second and the
 * snapshot poll runs every two.
 *
 * `available` is macOS's terminal state — there the update is a link, not an
 * install. See src/main/updater.ts.
 */
export type UpdateState =
  | { state: 'none' }
  | { state: 'checking' }
  | { state: 'available'; version: string; url: string }
  | { state: 'downloading'; version: string; percent: number }
  | { state: 'ready'; version: string }
  | { state: 'error'; message: string }

export type MidiRoute = 'qcIn' | 'dawIn' | 'dawOut' | 'qcOut' | 'qcDest' | 'local'
export type MidiSlot = { type: number; channel: number; param1: number; param2: number; param3: number }
export interface FootState {
  name: string
  position: Record<string, string | number | boolean>
  mode: number
  scene: number
  blocks: Record<string, { model: number; bypass: boolean; switches: string }>
  slots: MidiSlot[][]
}
export type FootEdit = Pick<FootState, 'name' | 'position'> & {
  session: string; source: number; slot: number; expected: MidiSlot
  message: Record<string, number | string | null>
  confirm: true
}
export interface MidiEvent {
  activity?: string
  at: number
  route: MidiRoute
  data: number[]
  size: number
}
export type MidiTest = { channel: number; value: number } &
  ({ kind: 'cc'; controller: number } | { kind: 'pc' })

export interface MidiSettings {
  midi_channel: number
  midi_over_usb: boolean
  midi_thru: number
  ignore_duplicate_pc: boolean
  internal_midi_clock_enabled: boolean
  midi_clock_in_enabled: boolean
  midi_clock_out: number
}

export interface MidiStatus {
  session: string
  firmware: string
  mini: boolean
  settings: MidiSettings
  ports: { to_qc: string[]; from_qc: string[] } | null
  bpm: number
  outOfRange: boolean
}

export interface RecordedDI {
  gainWarning?: string
  id: string | null
  name: string
  audio: ArrayBuffer
}

export interface Api {
  monitor: {
    start(): Promise<{ routes: MidiRoute[]; direct: boolean; installed: boolean }>
    direct(): Promise<void>
    read(): Promise<{ usbInput?: boolean; usb?: 'active' | 'pending' | 'failed'; events: MidiEvent[]; dropped: number; direct: boolean }>
    installDriver(): Promise<void>
    stop(): Promise<void>
    send(test: MidiTest): Promise<void>
    scene(session: string, channel: number, scene: number, confirm: true): Promise<MidiEvent>
  }
  midiRead(): Promise<MidiStatus>
  midiFoot(session: string): Promise<FootState>
  midiEdit(edit: FootEdit): Promise<{ current: MidiSlot }>
  midiApply(session: string, expected: MidiSettings, changes: Partial<MidiSettings>, confirm: true): Promise<{ settings: MidiSettings }>
  cloudSearch(category: CloudCategory, query: string, page: number, sort?: CloudSort, tag?: string): Promise<CloudProductPage>
  cloudQueue(productId: string): Promise<{ queued: true } | CloudRequestError>
  cloudCleanup(enabled: boolean): Promise<void>
  cloudDownloads(refresh: boolean | 'snapshot'): Promise<CloudProduct[]>
  cloudManage(productId: string, action: 'prepare' | 'prepareOpen' | 'keep' | 'remove', confirm: boolean): Promise<CloudProduct[]>
  cloudOpen(productId: string, output?: LiveOutput): Promise<CloudLane[]>
  cloudOutput(output: LiveOutput | null): Promise<void>
  cloudDIInfo(di: string | Float32Array[]): Promise<SampleState>
  cloudTake(): Promise<RecordedDI>
  recordedDIs(): Promise<RecordedDI[]>
  renameDI(id: string, name: string): Promise<string>
  deleteDI(id: string, confirm: true): Promise<void>
  cloudPlayed(request: number): void
  /** A null ID auditions the working grid without recalling a preset. */
  cloudReamp(productId: string | null, di: string | Float32Array[]): Promise<{ audio: ArrayBuffer; grid: CloudLane[] } | null>
  cloudCancel(): Promise<void>
  cloudPresetDetails(productId: string): Promise<CloudPresetDetails>
  cloudStatus(): Promise<CloudStatus>
  cloudLogin(email: string, password: string, savePassword: boolean): Promise<CloudStatus>
  cloudAutoFill?: () => Promise<void>
  cloudForgetPassword(): Promise<{ error?: string }>
  cloudLogout(): Promise<CloudStatus>
  snapshot(): Promise<Snapshot>
  onSnapshot(cb: (s: Snapshot) => void): () => void
  onProgress(cb: (p: Progress) => void): () => void

  runChecks(): Promise<Snapshot>
  runSetup(ids?: CheckId[]): Promise<Snapshot>

  setClients(ids: string[]): Promise<Snapshot>

  /** Decide a plan from what is true, run it. The one entry point for the button. */
  connect(): Promise<Snapshot>
  disconnect(): Promise<Snapshot>
  /** End the session the lock names, then connect. */
  takeOver(): Promise<Snapshot>
  daemonStart(): Promise<Snapshot>
  daemonStop(): Promise<Snapshot>
  setMode(mode: Mode): Promise<Snapshot>
  selectDevice(id: string | null): Promise<Snapshot>

  cortexLaunch(): Promise<Snapshot>
  cortexFocus(): Promise<Snapshot>
  cortexQuit(): Promise<Snapshot>
  /** Bring a running Cortex Control forward WITHOUT relaunching it. */
  cortexRebuild(): Promise<boolean>

  readLog(limit: number): Promise<LogLine[]>
  clearLog(): Promise<void>
  logSize(): Promise<number>

  getPrefs(): Promise<Prefs>
  setPrefs(patch: Partial<Prefs>): Promise<Snapshot>

  choosePath(what: 'repo' | 'cortex'): Promise<Snapshot>
  reveal(path: string): Promise<void>

  update: {
    /** Whatever the last check concluded, without starting a new one. */
    state(): Promise<UpdateState>
    /** Check now, regardless of the `updates` preference. */
    check(): Promise<UpdateState>
    /** Windows, `ready` only: quit and run the installer. */
    install(): void
    /** macOS: open the release page in the browser. */
    download(): Promise<void>
    openNotes(): Promise<void>
    openTelegram(): Promise<void>
    dismissNotes(): void
    onState(cb: (u: UpdateState) => void): () => void
  }

  /** The preset-leveling bench. Every call rides the daemon's live session. */
  leveling: {
    phaseScan(riff: string | Float32Array[]): Promise<PhaseTake>
    phaseApply(token: string): Promise<PhaseTake>
    phaseUndo(token: string): Promise<{ layoutChanged: boolean }>
    start(): Promise<void>
    stop(): Promise<void>
    state(): Promise<PresetState>
    folders(refresh?: boolean): Promise<PresetFolder[]>
    open(folderKey: string, position: number, isFactory: boolean, cloudId: string): Promise<PresetState>
    level(row: number, db: number): Promise<number>
    toggle(row: number, which: 'mute' | 'solo', on: boolean): Promise<boolean>
    scene(index: number): Promise<number>
    save(name?: string, target?: { folderKey: string; position: number; name?: string }): Promise<{ name: string; position: number }>
    dsp(): Promise<DspReading>
    meter(on: boolean): Promise<boolean>
    onEvent(cb: (e: LevelEvent) => void): () => void

    /** The measured half. Needs the optional audio extra; `audio()` says whether. */
    audio(): Promise<AudioState>
    sampleArm(o?: ArmOptions): Promise<SampleState>
    sampleStatus(): Promise<SampleState>
    sampleInfo(): Promise<SampleState>
    sampleStop(): Promise<SampleState>
    sampleDiscard(): Promise<SampleState>
    measure(perceived?: boolean): Promise<Measurement>
    autolevel(o?: { target?: number; tolerance?: number; dryRun?: boolean }): Promise<AutoResult>
    /** Write ONE proposed correction, exactly as shown — relative to where the
     *  fader is now, and recorded so Undo trims can put it back. */
    /** Ask the running measurement to stop after the preset it is on. */
    cancel(): Promise<{ cancelling: boolean }>
    /** The riffs the bench ships, and which is loaded. */
    riffs(includeLegacy?: boolean): Promise<RiffList>
    /** Make one of them the reference every measurement plays. */
    useRiff(name: string): Promise<SampleState & { loaded?: string; why?: string }>
    applyTrim(o: {
      folderKey?: string; position?: number; isFactory?: boolean; cloudId?: string; name?: string
      row?: number; db: number; absolute?: boolean
    }): Promise<ApplyResult>
    samplePlay(): Promise<{ playing: boolean; seconds: number }>
    sampleStopPlay(): Promise<void>
    revertLevels(): Promise<{ reverted: { row: number; db: number }[] }>
    measureMany(
      presets: { folder_key: string; position: number; name: string; cloud_id?: string; is_factory?: boolean }[],
      o?: { target?: number; metric?: string; }
    ): Promise<ReportResult>
    measureScenes(o: SceneRequest): Promise<{ rows: SceneRow[] }>
    levelScenes(o: SceneRequest): Promise<SceneResult>
    /** The Quad Cortex's own IN 1/IN 2 LEVEL — a hardware preamp trim, GLOBAL,
     *  in no preset. -12..+60 dB, calibrated against Cortex Control. */
    inputLevel(port?: number): Promise<InputLevel>
    /** Writes it (clamped to the range) and returns what landed. */
    setInputLevel(db: number, port?: number): Promise<InputLevel>
  }

  window: {
    isMaximized(): Promise<boolean>
    onMaximized(cb: (v: boolean) => void): () => void
    minimize(): void
    maximizeToggle(): void
    close(): void
  }
}

export interface CloudStatus {
  passwordSaved?: boolean
  authenticated: boolean
  session_persisted: boolean
  email?: string
  error?: string
}


export type LiveOutput = 0 | 1 | 2 | 19
export type CloudSort = 'popular' | 'recent' | 'name' | 'author'
export type CloudCategory = 'captures' | 'presets'

export interface CloudLane {
  input: number | string
  output: number | string
  splits: [number, number][]
  /** Default scene for this diagram, stored on the first lane. */
  scene?: number
  blocks: {
    slot: number
    category: number | null
    name: string
    captureType?: string
    bypassed?: boolean
    unlistedCapture?: boolean
  }[]
}

export interface CloudRevision {
  updated?: string
  downloadState?: string
}

export interface CloudProduct extends CloudRevision {
  grid?: CloudLane[]
  gridSource?: 'qc' | 'cloud'
  gridStale?: boolean
  deviceDate?: number
  temporary?: boolean
  productId: string
  name: string
  authorUsername?: string
  description?: string
  version?: string
  instrumentType?: string
  deviceType?: string
  gainType?: number
  downloads?: number
  createdAt?: string
  tags?: string[]
  hash?: string
  creatorType?: string
  creatorVersion?: string
}

export type CloudRequestError = { error: string; signInRequired?: boolean; rateLimited?: boolean }
export type CloudProductPage = { products: CloudProduct[]; hasNext: boolean; total?: number } | CloudRequestError
export type CloudPresetDetails = CloudRevision & { compatibility: string[]; blocks: string[]; scenes: string[]; grid?: CloudLane[] } | CloudRequestError
